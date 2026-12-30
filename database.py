"""Durable users, orders, draft conversations and a small notification outbox."""

import sqlite3
import re
import time
from pathlib import Path

from payments import order_price
from routing import WATER_OPTIONS, water_label
from delivery_store import DeliveryStore


class Store(DeliveryStore):
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS reminder_schedule (
                id INTEGER PRIMARY KEY CHECK(id=1), next_week INTEGER NOT NULL,
                resume_at REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS reminder_queue (
                chat_id INTEGER PRIMARY KEY, week INTEGER NOT NULL, attempted INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS user_languages (user_id INTEGER PRIMARY KEY, language TEXT NOT NULL CHECK(language IN ('ru','kaa')));
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                full_name TEXT NOT NULL DEFAULT '',
                username TEXT,
                phone TEXT,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS users_seen ON users (last_seen DESC, user_id DESC);
            CREATE TABLE IF NOT EXISTS drafts (
                user_id INTEGER PRIMARY KEY,
                step TEXT NOT NULL CHECK (step IN ('location', 'phone')),
                latitude REAL,
                longitude REAL,
                delivery_address TEXT,
                awaiting_address INTEGER NOT NULL DEFAULT 0 CHECK (awaiting_address IN (0, 1)),
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                username TEXT,
                phone TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                delivery_address TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'accepted')),
                created_at REAL NOT NULL,
                accepted_at REAL,
                accepted_by INTEGER,
                source_message_id INTEGER NOT NULL,
                UNIQUE (chat_id, source_message_id)
            );
            CREATE INDEX IF NOT EXISTS orders_user ON orders (user_id, id);
            CREATE INDEX IF NOT EXISTS orders_status ON orders (status, id);
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES orders (id),
                kind TEXT NOT NULL CHECK (
                    kind IN ('admin_order', 'customer_receipt', 'customer_accepted')
                ),
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'sent', 'blocked')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt REAL NOT NULL DEFAULT 0,
                last_error TEXT,
                UNIQUE (order_id, kind)
            );
        """)
        try:
            self._upgrade_address_schema()
        except Exception:
            self.db.close()
            raise
        # Older versions only stored profiles on submitted orders. Restore every
        # identifiable user without changing orders, drafts or existing profiles.
        with self.db:
            self.db.execute("""
                INSERT OR IGNORE INTO users
                    (user_id, chat_id, full_name, username, phone, first_seen, last_seen)
                SELECT o.user_id, o.chat_id, o.full_name, o.username, o.phone,
                       MIN(history.first_seen, COALESCE(d.updated_at, history.first_seen)),
                       MAX(history.last_seen, COALESCE(d.updated_at, history.last_seen))
                FROM orders AS o
                JOIN (
                    SELECT user_id, MAX(id) AS latest_id,
                           MIN(created_at) AS first_seen, MAX(created_at) AS last_seen
                    FROM orders GROUP BY user_id
                ) AS history ON history.latest_id = o.id
                LEFT JOIN drafts AS d ON d.user_id = o.user_id
            """)
            self.db.execute("""
                INSERT OR IGNORE INTO users (user_id, chat_id, first_seen, last_seen)
                SELECT user_id, user_id, updated_at, updated_at FROM drafts
            """)
            self.db.execute("""
                UPDATE users SET phone=(SELECT phone FROM orders WHERE user_id=users.user_id
                    AND phone<>'' ORDER BY id DESC LIMIT 1)
                WHERE NULLIF(phone,'') IS NULL AND EXISTS
                    (SELECT 1 FROM orders WHERE user_id=users.user_id AND phone<>'')
            """)
        with self.db:
            for table, additions in (("drafts", (("payment_method", "TEXT"), ("slot", "TEXT"), ("checkout_phone", "TEXT"), ("phone_message_id", "INTEGER"), ("liters", "TEXT"))),
                                     ("orders", (("payment_method", "TEXT"), ("payment_verified_by", "INTEGER"), ("slot", "TEXT"), ("water_option", "TEXT"), ("liters", "TEXT")))):
                columns = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
                for name, kind in additions:
                    if name not in columns:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self._init_deliveries()
        self.db.executescript("""
            CREATE TRIGGER IF NOT EXISTS block_closed_handoff BEFORE INSERT ON handoffs
                WHEN EXISTS(SELECT 1 FROM order_cancellations WHERE order_id=NEW.order_id)
                BEGIN SELECT RAISE(IGNORE); END;
            CREATE TRIGGER IF NOT EXISTS award_pumps AFTER INSERT ON handoffs BEGIN
                INSERT OR IGNORE INTO pump_awards
                SELECT NEW.order_id, SUM(p.bottle_count)/5 -
                    COALESCE((SELECT SUM(a.quantity) FROM pump_awards a JOIN orders past ON past.id=a.order_id
                    WHERE past.user_id=current.user_id),0)
                FROM orders current JOIN orders o ON o.user_id=current.user_id
                JOIN handoffs h ON o.id=h.order_id JOIN order_prices p ON p.order_id=o.id
                WHERE current.id=NEW.order_id GROUP BY current.user_id;
            END;
        """)

    def _upgrade_address_schema(self):
        """Keep legacy order IDs/children while allowing an address without GPS.

        SQLite's create/copy/drop/rename migration runs in one transaction.
        Foreign keys are restored even on failure and checked before commit.
        The original CREATE SQL preserves any additional columns/constraints.
        """
        order_columns = {row["name"]: row for row in self.db.execute("PRAGMA table_info(orders)")}
        draft_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(drafts)")}
        if ("delivery_address" in order_columns
                and not order_columns["latitude"]["notnull"]
                and not order_columns["longitude"]["notnull"]
                and {"delivery_address", "awaiting_address"} <= draft_columns):
            return
        foreign_keys = self.db.execute("PRAGMA foreign_keys").fetchone()[0]
        legacy_alter = self.db.execute("PRAGMA legacy_alter_table").fetchone()[0]
        self.db.execute("PRAGMA foreign_keys=OFF")
        # Existing views keep referring to orders during the temporary replacement.
        self.db.execute("PRAGMA legacy_alter_table=ON")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            order_columns = {row["name"]: row for row in self.db.execute("PRAGMA table_info(orders)")}
            draft_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(drafts)")}
            if "delivery_address" not in draft_columns:
                self.db.execute("ALTER TABLE drafts ADD COLUMN delivery_address TEXT")
            if "awaiting_address" not in draft_columns:
                self.db.execute("""
                    ALTER TABLE drafts ADD COLUMN awaiting_address INTEGER NOT NULL DEFAULT 0
                    CHECK (awaiting_address IN (0, 1))
                """)
            if "delivery_address" not in order_columns:
                self.db.execute("ALTER TABLE orders ADD COLUMN delivery_address TEXT")
            if order_columns["latitude"]["notnull"] or order_columns["longitude"]["notnull"]:
                self._rebuild_orders_with_optional_coordinates()
            if self.db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Address migration would leave invalid foreign keys")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        finally:
            self.db.execute(f"PRAGMA legacy_alter_table={legacy_alter}")
            self.db.execute(f"PRAGMA foreign_keys={foreign_keys}")

    def _rebuild_orders_with_optional_coordinates(self):
        schema = self.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'"
        ).fetchone()[0]
        schema, replaced = re.subn(
            r'\ACREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:"orders"|`orders`|\[orders\]|orders)(?=\s*\()',
            "CREATE TABLE orders_address_upgrade", schema, count=1, flags=re.IGNORECASE,
        )
        if replaced != 1:
            raise sqlite3.DatabaseError("Unsupported orders schema; address migration aborted")
        columns = list(self.db.execute("PRAGMA table_info(orders)"))
        for column in columns:
            name = column["name"]
            if name in ("latitude", "longitude") and column["notnull"]:
                pattern = rf'((?:"{name}"|`{name}`|\[{name}\]|\b{name}\b)\s+REAL)\s+NOT\s+NULL\b'
                schema, replaced = re.subn(pattern, r"\1", schema, count=1, flags=re.IGNORECASE)
                if replaced != 1:
                    raise sqlite3.DatabaseError("Unsupported coordinate schema; address migration aborted")
        objects = self.db.execute("""
            SELECT sql FROM sqlite_master WHERE tbl_name='orders'
                AND type IN ('index', 'trigger') AND sql IS NOT NULL ORDER BY type, name
        """).fetchall()
        sequence = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='orders'").fetchone()
        self.db.execute(schema)
        names = ", ".join('"' + column["name"].replace('"', '""') + '"' for column in columns)
        self.db.execute(f"INSERT INTO orders_address_upgrade ({names}) SELECT {names} FROM orders")
        self.db.execute("DROP TABLE orders")
        self.db.execute("ALTER TABLE orders_address_upgrade RENAME TO orders")
        for obj in objects:
            self.db.execute(obj["sql"])
        if sequence is not None:
            # Copying rows alone would lose the high-water mark of deleted IDs.
            current = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='orders'").fetchone()
            high_water = max(sequence["seq"], current["seq"] if current is not None else 0)
            if current is None:
                self.db.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('orders', ?)", (high_water,))
            else:
                self.db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='orders'", (high_water,))

    def close(self):
        self.db.close()

    def _upsert_user(self, *, user_id: int, chat_id: int, full_name: str,
                     username: str | None, now: float, phone: str | None = None):
        if phone:
            parsed = self.normalize_phone_tail(phone)
            if parsed:
                row = self.db.execute("SELECT 1 FROM pending_couriers WHERE phone_tail=?", (parsed[0],)).fetchone()
                if row:
                    self.db.execute("DELETE FROM pending_couriers WHERE phone_tail=?", (parsed[0],))
                    self.db.execute("INSERT OR IGNORE INTO staff_roles(user_id, role) VALUES(?, 'courier')", (user_id,))
        self.db.execute("""
            INSERT INTO users
                (user_id, chat_id, full_name, username, phone, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id) DO UPDATE SET
                chat_id=excluded.chat_id, full_name=excluded.full_name,
                username=excluded.username, phone=COALESCE(excluded.phone, users.phone),
                last_seen=excluded.last_seen
        """, (user_id, chat_id, full_name, username, phone, now, now))

    def track_user(self, *, user_id: int, chat_id: int, full_name: str,
                   username: str | None):
        with self.db:
            self._upsert_user(user_id=user_id, chat_id=chat_id, full_name=full_name,
                              username=username, now=time.time())

    def user(self, user_id: int):
        return self.db.execute("SELECT users.*, user_languages.language FROM users LEFT JOIN user_languages USING(user_id) WHERE users.user_id=?", (user_id,)).fetchone()

    def user_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def users_page(self, limit: int = 8, offset: int = 0):
        return self.db.execute("""
            SELECT users.*,
                   (SELECT COUNT(*) FROM orders WHERE orders.user_id=users.user_id) AS order_count
            FROM users ORDER BY last_seen DESC, user_id DESC LIMIT ? OFFSET ?
        """, (limit, offset)).fetchall()

    def begin_draft(self, user_id: int):
        with self.db:
            self.db.execute("""
                INSERT INTO drafts (user_id, step, updated_at) VALUES (?, 'location', ?)
                ON CONFLICT (user_id) DO UPDATE SET
                    step='location', latitude=NULL, longitude=NULL,
                    delivery_address=NULL, awaiting_address=0, checkout_phone=NULL, phone_message_id=NULL, liters=NULL, slot=NULL, payment_method=NULL,
                    updated_at=excluded.updated_at
            """, (user_id, time.time()))

    def draft(self, user_id: int):
        return self.db.execute("SELECT * FROM drafts WHERE user_id=?", (user_id,)).fetchone()

    def set_location(self, user_id: int, latitude: float, longitude: float, *, saved_phone=None, message_id=None) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE drafts SET step='phone', latitude=?, longitude=?, updated_at=?,
                    delivery_address=NULL, awaiting_address=0, checkout_phone=?, phone_message_id=?, liters=NULL
                WHERE user_id=? AND NOT EXISTS (SELECT 1 FROM orders WHERE chat_id=? AND source_message_id=?)
            """, (latitude, longitude, time.time(), saved_phone, message_id if saved_phone else None,
                  user_id, user_id, message_id))
            return cursor.rowcount == 1

    def request_address(self, user_id: int) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE drafts SET awaiting_address=1, updated_at=?
                WHERE user_id=? AND step='location'
            """, (time.time(), user_id))
            return cursor.rowcount == 1

    def set_address(self, user_id: int, address: str) -> bool:
        address = address.strip()
        if not address or len(address) > 1000:
            return False
        with self.db:
            cursor = self.db.execute("""
                UPDATE drafts SET step='phone', latitude=NULL, longitude=NULL,
                    delivery_address=?, awaiting_address=0, updated_at=?
                WHERE user_id=? AND step='location' AND awaiting_address=1
            """, (address, time.time(), user_id))
            return cursor.rowcount == 1

    def save_checkout_phone(self, user_id, phone, message_id):
        with self.db:
            saved = self.db.execute("""
                UPDATE drafts SET checkout_phone=?, phone_message_id=? WHERE user_id=? AND step='phone'
                AND NOT EXISTS (SELECT 1 FROM orders WHERE chat_id=? AND source_message_id=?)
            """, (phone, message_id, user_id, user_id, message_id)).rowcount == 1

            if saved:
                self.db.execute("UPDATE users SET phone=? WHERE user_id=?", (phone,user_id))
                parsed = self.normalize_phone_tail(phone)
                if parsed and self.db.execute("SELECT 1 FROM pending_couriers WHERE phone_tail=?", (parsed[0],)).fetchone():
                    self.db.execute("DELETE FROM pending_couriers WHERE phone_tail=?", (parsed[0],))
                    self.db.execute("INSERT OR IGNORE INTO staff_roles(user_id, role) VALUES(?, 'courier')", (user_id,))
            return saved

    def set_liters(self, user_id, liters):
        with self.db:
            self.db.execute("UPDATE drafts SET liters=? WHERE user_id=? AND checkout_phone IS NOT NULL",
                            (liters, user_id))

    def weekly_recipients(self, now, next_week):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO reminder_schedule(id,next_week) VALUES(1,?)", (next_week,))
            schedule = self.db.execute("SELECT * FROM reminder_schedule WHERE id=1").fetchone()
            if schedule["next_week"] <= now:
                # Catch up only the current campaign after downtime.
                self.db.execute("DELETE FROM reminder_queue")
                self.db.execute("""INSERT INTO reminder_queue(chat_id,week)
                    SELECT DISTINCT chat_id, ? FROM users WHERE chat_id>0""", (next_week - 7*86400,))
                self.db.execute("UPDATE reminder_schedule SET next_week=? WHERE id=1", (next_week,))
            if schedule["resume_at"] > now:
                return []
            return self.db.execute("SELECT q.chat_id,q.week,u.username,u.full_name FROM reminder_queue q JOIN users u ON u.user_id=q.chat_id WHERE q.attempted=0 ORDER BY q.chat_id LIMIT 20").fetchall()

    def claim_reminder(self, row):
        with self.db:
            return self.db.execute("""UPDATE reminder_queue SET attempted=1
                WHERE chat_id=? AND week=? AND attempted=0""", (row["chat_id"], row["week"])).rowcount == 1

    def retry_reminder(self, row, retry_at):
        with self.db:
            self.db.execute("UPDATE reminder_queue SET attempted=0 WHERE chat_id=? AND week=?",
                            (row["chat_id"], row["week"]))
            self.db.execute("UPDATE reminder_schedule SET resume_at=? WHERE id=1", (retry_at,))

    def cancel_draft(self, user_id: int):
        with self.db:
            self.db.execute("DELETE FROM drafts WHERE user_id=?", (user_id,))

    def submit(self, *, user_id: int, chat_id: int, full_name: str,
               username: str | None, phone: str, source_message_id: int, water_option=None):
        # All changes commit together; no network calls occur in this transaction.
        with self.db:
            previous = self.db.execute(
                "SELECT * FROM orders WHERE chat_id=? AND source_message_id=?",
                (chat_id, source_message_id),
            ).fetchone()
            if previous:
                return previous
            draft = self.draft(user_id)
            if not draft or draft["step"] != "phone":
                return None
            if not draft["delivery_address"] and (
                draft["latitude"] is None or draft["longitude"] is None
            ):
                return None
            now = time.time()
            cursor = self.db.execute("""
                INSERT INTO orders
                    (user_id, chat_id, full_name, username, phone, latitude,
                     longitude, delivery_address, created_at, source_message_id, water_option, liters)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (user_id, chat_id, full_name, username, phone, draft["latitude"],
                  draft["longitude"], draft["delivery_address"], now, source_message_id, water_option, draft["liters"]))
            order_id = cursor.lastrowid
            if draft["liters"] and water_label(water_option) in WATER_OPTIONS:
                self.save_price(order_id,draft["liters"],WATER_OPTIONS.index(water_label(water_option)))
            self.db.execute("UPDATE orders SET slot=?,payment_method=? WHERE id=?", (draft["slot"],draft["payment_method"] or "cash",order_id))
            self.db.execute("""INSERT INTO staff_notices(order_id,user_id)
                SELECT ?,user_id FROM staff_roles WHERE role='admin'""", (order_id,))
            self._upsert_user(user_id=user_id, chat_id=chat_id, full_name=full_name,
                              username=username, phone=phone, now=now)
            self.db.executemany(
                "INSERT INTO outbox (order_id, kind) VALUES (?, ?)",
                [(order_id, "admin_order"), (order_id, "customer_receipt")],
            )
            self.db.execute("DELETE FROM drafts WHERE user_id=?", (user_id,))
        return self.order(order_id)

    def save_price(self, order_id, liters, bottle, count=None):
        amounts = order_price(liters,bottle,count)
        self.db.execute("INSERT INTO order_prices VALUES(?,?,?,?)",(order_id,*amounts))

    def bottle_progress(self, uid):
        return self.db.execute("""SELECT COALESCE(SUM(p.bottle_count),0) FROM order_prices p
            JOIN orders o ON o.id=p.order_id JOIN handoffs h ON h.order_id=o.id
            WHERE o.user_id=?""",(uid,)).fetchone()[0]

    def cancelled(self, oid):
        return self.db.execute("SELECT * FROM order_cancellations WHERE order_id=?",(oid,)).fetchone()

    def cancel_order(self, oid, uid, admin, reason):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            trip = self.delivery(oid)
            nominee = self.db.execute("SELECT courier FROM order_nominees WHERE order_id=?",(oid,)).fetchone()
            owner = self.db.execute("SELECT 1 FROM orders WHERE id=? AND user_id=?", (oid,uid)).fetchone()
            if not admin and not owner and not (self.has_role(uid,"courier") and
                    ((trip and trip["courier_id"]==uid) or (not trip and nominee and nominee[0]==uid))):
                return False
            if self.cancelled(oid) or self.db.execute("SELECT 1 FROM handoffs WHERE order_id=?",(oid,)).fetchone():
                return False
            self.db.execute("INSERT INTO order_cancellations(order_id,actor,reason,created) VALUES(?,?,?,?)",
                            (oid,uid,reason,time.time()))
            for table in ("courier_offers","staff_notices","delivery_chats","presence"):
                self.db.execute(f"DELETE FROM {table} WHERE order_id=?",(oid,))
            self.db.execute("UPDATE delivery_events SET status='sent' WHERE order_id=?",(oid,))
            self.db.execute("UPDATE outbox SET status='sent' WHERE order_id=?",(oid,))
            if trip:
                self.db.execute("UPDATE deliveries SET tracking_stopped=1 WHERE order_id=?",(oid,))
                reserved=self.db.execute("SELECT ml FROM water_reservations WHERE order_id=?",(oid,)).fetchone()
                if reserved:
                    self.db.execute("UPDATE loads SET available_ml=available_ml+? WHERE uid=?",(reserved[0],trip["courier_id"]))
            from alerts import notify_order_cancelled
            staff = [
                getattr(self, "admin_id", 0),
                *self.staff_ids("admin"),
                *self.staff_ids("courier"),
            ]
            notify_order_cancelled(oid, reason, recipients=staff)
            return True

    def order(self, order_id: int):
        return self.db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()

    def latest(self, user_id: int):
        return self.db.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 1", (user_id,)
        ).fetchone()

    def pending_orders(self):
        return self.db.execute(
            "SELECT * FROM active_orders WHERE status='pending' ORDER BY id LIMIT 10"
        ).fetchall()

    def pending_count(self) -> int:
        return self.db.execute(
            "SELECT COUNT(*) FROM active_orders WHERE status='pending'"
        ).fetchone()[0]

    def accept(self, order_id: int, admin_id: int) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE orders SET status='accepted', accepted_at=?, accepted_by=?
                WHERE id=? AND status='pending'
            """, (time.time(), admin_id, order_id))
            if cursor.rowcount != 1:
                return False
            self.db.execute(
                "INSERT OR IGNORE INTO outbox (order_id, kind) VALUES (?, 'customer_accepted')",
                (order_id,),
            )
        return True

    def due_notifications(self):
        return self.db.execute("""
            SELECT * FROM outbox WHERE status='pending' AND next_attempt<=?
            ORDER BY id LIMIT 30
        """, (time.time(),)).fetchall()

    def notification_sent(self, notification_id: int):
        with self.db:
            self.db.execute(
                "UPDATE outbox SET status='sent', last_error=NULL WHERE id=?",
                (notification_id,),
            )

    def notification_failed(self, notification_id: int, error: str, *,
                            delay: float = 30, blocked: bool = False):
        with self.db:
            self.db.execute("""
                UPDATE outbox SET status=?, attempts=attempts+1,
                    next_attempt=?, last_error=? WHERE id=?
            """, ("blocked" if blocked else "pending", time.time() + delay,
                  error, notification_id))

    def notification_status(self, order_id: int, kind: str):
        row = self.db.execute(
            "SELECT status FROM outbox WHERE order_id=? AND kind=?", (order_id, kind)
        ).fetchone()
        return row["status"] if row else None

    def revive_notifications(self, user_id: int, admin_id: int):
        with self.db:
            if user_id == admin_id:
                self.db.execute("""
                    UPDATE outbox SET status='pending', next_attempt=0
                    WHERE kind='admin_order' AND status!='sent'
                """)
            self.db.execute("""
                UPDATE outbox SET status='pending', next_attempt=0
                WHERE kind!='admin_order' AND status!='sent' AND order_id IN (
                    SELECT id FROM orders WHERE user_id=?
                )
            """, (user_id,))
