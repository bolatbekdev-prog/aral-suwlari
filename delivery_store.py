"""Additive, durable storage for delivery tracking and participant chats."""

import math
import sqlite3
import time


CHAT_GRACE_SECONDS = 3600

_DELIVERY_SELECT = """
    SELECT d.*, o.user_id AS customer_id, o.chat_id AS customer_chat_id,
           o.full_name AS customer_name, o.username AS customer_username,
           o.phone AS customer_phone, o.latitude AS target_latitude,
           o.longitude AS target_longitude, o.delivery_address AS delivery_address,
           o.status AS order_status, o.water_option, o.liters, o.payment_method, o.payment_verified_by,
           u.full_name AS courier_name, u.username AS courier_username,
           u.phone AS courier_phone
    FROM deliveries AS d JOIN orders AS o ON o.id=d.order_id
    LEFT JOIN users AS u ON u.user_id=d.courier_id
"""


from routing import RouteStore
from payments import init_payment_cards
import re


class DeliveryStore(RouteStore):
    """Mixin for Store; all writes use its existing SQLite connection."""

    def _init_deliveries(self):
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS payment_receipts (order_id INTEGER PRIMARY KEY REFERENCES orders(id), message_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS order_prices (
                order_id INTEGER PRIMARY KEY REFERENCES orders(id), bottle_count INTEGER NOT NULL,
                water_cost INTEGER NOT NULL, bottle_cost INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS order_cancellations (
                order_id INTEGER PRIMARY KEY REFERENCES orders(id), actor INTEGER NOT NULL, reason TEXT NOT NULL,
                created REAL NOT NULL, notified INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS order_nominees (
                order_id INTEGER PRIMARY KEY REFERENCES orders(id), courier INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS pump_awards (
                order_id INTEGER PRIMARY KEY REFERENCES orders(id), quantity INTEGER NOT NULL);
            CREATE VIEW IF NOT EXISTS active_orders AS SELECT * FROM orders WHERE id NOT IN
                (SELECT order_id FROM order_cancellations);
            CREATE TABLE IF NOT EXISTS admin_cards (
                order_id INTEGER NOT NULL REFERENCES orders(id), admin_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                retry_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(admin_id,message_id)
            );
            CREATE TABLE IF NOT EXISTS pending_couriers (
                phone_tail TEXT PRIMARY KEY,
                phone TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS courier_invites (
                token TEXT PRIMARY KEY,
                phone TEXT NOT NULL DEFAULT '',
                phone_tail TEXT NOT NULL DEFAULT '',
                created_by INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS removed_admins (user_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS staff_roles (
                user_id INTEGER NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','courier')),
                PRIMARY KEY(user_id,role)
            );
            CREATE TABLE IF NOT EXISTS courier_bulletins(
                order_id INTEGER NOT NULL, recipient_id INTEGER NOT NULL, kind TEXT NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0, retry REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(order_id,recipient_id,kind));
            CREATE TABLE IF NOT EXISTS staff_notices (
                order_id INTEGER NOT NULL REFERENCES orders(id), user_id INTEGER NOT NULL,
                retry_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(order_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS deliveries (
                order_id INTEGER PRIMARY KEY REFERENCES orders(id),
                courier_id INTEGER NOT NULL,
                state TEXT NOT NULL DEFAULT 'assigned'
                    CHECK (state IN ('assigned', 'en_route', 'arrived')),
                assigned_at REAL NOT NULL,
                arrived_at REAL,
                latitude REAL,
                longitude REAL,
                accuracy REAL,
                updated_at REAL,
                source_message_id INTEGER,
                live_until REAL,
                last_update_id INTEGER NOT NULL DEFAULT -1,
                customer_map_message_id INTEGER,
                map_expires_at REAL,
                synced_update_id INTEGER NOT NULL DEFAULT -1,
                tracking_stopped INTEGER NOT NULL DEFAULT 0 CHECK (tracking_stopped IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS delivery_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES deliveries(order_id),
                kind TEXT NOT NULL CHECK (kind IN (
                    'assigned_customer', 'assigned_courier',
                    'arrived_customer', 'arrived_courier'
                )),
                recipient_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'sent', 'blocked')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt REAL NOT NULL DEFAULT 0,
                last_error TEXT,
                UNIQUE(order_id, kind)
            );
            CREATE INDEX IF NOT EXISTS delivery_events_due
                ON delivery_events(status, next_attempt, id);
            CREATE TABLE IF NOT EXISTS delivery_chats (
                user_id INTEGER PRIMARY KEY,
                order_id INTEGER NOT NULL REFERENCES deliveries(order_id),
                started_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS delivery_relays (
                sender_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                order_id INTEGER NOT NULL REFERENCES deliveries(order_id),
                state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sent', 'error')),
                created_at REAL NOT NULL,
                PRIMARY KEY(sender_id, source_message_id)
            );
        """)

        self.init_routes()
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(courier_invites)")}
        for col in ("phone", "phone_tail"):
            if col not in cols:
                self.db.execute(f"ALTER TABLE courier_invites ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        init_payment_cards(self.db)
        self.recover_stuck_couriers()

    def normalize_phone_tail(self, raw_phone: str) -> tuple[str, str] | None:
        digits = re.sub(r"\D", "", raw_phone or "")
        if not 7 <= len(digits) <= 15:
            return None
        formatted = "+" + digits if not (raw_phone or "").strip().startswith("+") and len(digits) >= 10 else ("+" + digits if (raw_phone or "").strip().startswith("+") else "+998" + digits if len(digits) == 9 else digits)
        return digits[-9:], formatted

    def add_pending_courier(self, raw_phone: str, admin_id: int) -> str | None:
        parsed = self.normalize_phone_tail(raw_phone)
        if not parsed:
            return None
        tail, formatted = parsed
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO pending_couriers(phone_tail, phone, added_by, created_at) VALUES(?,?,?,?)",
                (tail, formatted, admin_id, time.time()),
            )
        return formatted

    def remove_pending_courier(self, raw_phone: str) -> bool:
        parsed = self.normalize_phone_tail(raw_phone)
        if not parsed:
            return False
        with self.db:
            return bool(self.db.execute("DELETE FROM pending_couriers WHERE phone_tail=?", (parsed[0],)).rowcount)

    def has_pending_couriers(self) -> bool:
        return self.db.execute("SELECT 1 FROM pending_couriers LIMIT 1").fetchone() is not None

    def activate_pending_courier(self, user_id: int, raw_phone: str) -> bool:
        parsed = self.normalize_phone_tail(raw_phone)
        if not parsed:
            return False
        row = self.db.execute("SELECT * FROM pending_couriers WHERE phone_tail=?", (parsed[0],)).fetchone()
        if not row:
            return False
        with self.db:
            self.db.execute("DELETE FROM pending_couriers WHERE phone_tail=?", (parsed[0],))
            self.db.execute("INSERT OR IGNORE INTO staff_roles(user_id, role) VALUES(?, 'courier')", (user_id,))
        return True

    def find_user_by_phone(self, raw_phone: str):
        parsed = self.normalize_phone_tail(raw_phone)
        if not parsed:
            return None
        tail = parsed[0]
        return self.db.execute(
            """SELECT * FROM users
               WHERE REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(phone,''),' ',''),'-',''),'(',''),')',''),'+','') LIKE ?
               ORDER BY last_seen DESC LIMIT 1""",
            (f"%{tail}",),
        ).fetchone()

    def recover_stuck_couriers(self) -> dict:
        now = time.time()
        with self.db:
            offers = self.db.execute(
                """DELETE FROM courier_offers
                   WHERE order_id IN (SELECT order_id FROM order_cancellations)
                      OR order_id IN (SELECT order_id FROM deliveries)
                      OR NOT EXISTS (SELECT 1 FROM staff_roles WHERE user_id=uid AND role='courier')"""
            ).rowcount
            cooldowns = self.db.execute(
                "DELETE FROM offer_cooldowns WHERE until<=?", (now,)
            ).rowcount
            chats = self.db.execute(
                """DELETE FROM delivery_chats
                   WHERE order_id IN (SELECT order_id FROM order_cancellations)"""
            ).rowcount
        return {"cleared_offers": offers, "cleared_cooldowns": cooldowns, "cleared_chats": chats}

    def reactivate_courier(self, courier_id: int) -> dict:
        if not self.has_role(courier_id, "courier"):
            return {"ok": False, "error": "Курьер табылмады."}
        cleaned = self.recover_stuck_couriers()
        with self.db:
            c_offers = self.db.execute("DELETE FROM courier_offers WHERE uid=?", (courier_id,)).rowcount
            c_cool = self.db.execute("DELETE FROM offer_cooldowns WHERE uid=?", (courier_id,)).rowcount
            # Clear stale chat only if its order is cancelled or arrived more than grace window ago
            self.db.execute(
                """DELETE FROM delivery_chats WHERE user_id=? AND order_id IN (
                    SELECT d.order_id FROM deliveries d WHERE d.state='arrived' AND d.arrived_at<?
                    UNION SELECT order_id FROM order_cancellations
                )""",
                (courier_id, time.time() - CHAT_GRACE_SECONDS),
            )
            self.db.execute(
                "UPDATE courier_bulletins SET retry=0 WHERE recipient_id=? AND sent=0",
                (courier_id,),
            )
        active = self.active_delivery(courier_id)
        return {
            "ok": True,
            "courier_id": courier_id,
            "status": "busy" if active else "free",
            "active_order_id": active["order_id"] if active else None,
            "cleared_offers": cleaned["cleared_offers"] + c_offers,
            "cleared_cooldowns": cleaned["cleared_cooldowns"] + c_cool,
        }

    def save_admin_card(self, order_id, admin_id, message_id):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO admin_cards(order_id,admin_id,message_id) VALUES(?,?,?)",
                            (order_id, admin_id, message_id))

    def changed_admin_cards(self):
        return self.db.execute("""
            SELECT * FROM (SELECT c.*, CASE WHEN d.state='arrived' THEN 'arrived'
                WHEN d.order_id IS NOT NULL THEN 'assigned' ELSE o.status END AS current_state
                FROM admin_cards c JOIN orders o ON o.id=c.order_id
                LEFT JOIN deliveries d ON d.order_id=c.order_id
                WHERE o.accepted_by!=c.admin_id AND c.retry_at<=?)
            WHERE current_state!=state LIMIT 50
        """, (time.time(),)).fetchall()

    def defer_admin_card(self, card, delay):
        with self.db:
            self.db.execute("UPDATE admin_cards SET retry_at=? WHERE admin_id=? AND message_id=?",
                            (time.time()+delay, card["admin_id"], card["message_id"]))

    def mark_admin_card(self, card, state):
        with self.db:
            self.db.execute("UPDATE admin_cards SET state=? WHERE admin_id=? AND message_id=?",
                            (state, card["admin_id"], card["message_id"]))

    def has_role(self, user_id, role):
        return self.db.execute("SELECT 1 FROM staff_roles WHERE user_id=? AND role=?",
                               (user_id, role)).fetchone() is not None

    def seed_admin(self, user_id):
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO staff_roles(user_id,role)
                SELECT ?, 'admin' WHERE NOT EXISTS (SELECT 1 FROM removed_admins WHERE user_id=?)""",
                (user_id, user_id))

    def remove_role(self, user_id, role):
        with self.db:
            removed = self.db.execute("DELETE FROM staff_roles WHERE user_id=? AND role=?", (user_id, role)).rowcount
            if removed and role == "admin":
                self.db.execute("INSERT OR IGNORE INTO removed_admins VALUES (?)", (user_id,))
                self.db.execute("DELETE FROM admin_cards WHERE admin_id=?", (user_id,))
                self.db.execute("DELETE FROM staff_notices WHERE user_id=?", (user_id,))
            return bool(removed)

    def add_role(self, user_id, role):
        with self.db:
            if role == "admin":
                self.db.execute("DELETE FROM removed_admins WHERE user_id=?", (user_id,))
            self.db.execute("INSERT OR IGNORE INTO staff_roles VALUES (?,?)", (user_id, role))

    def staff_ids(self, role):
        return [row[0] for row in self.db.execute(
            "SELECT user_id FROM staff_roles WHERE role=? ORDER BY user_id", (role,))]

    def delivery(self, order_id: int):
        return self.db.execute(_DELIVERY_SELECT + " WHERE d.order_id=?", (order_id,)).fetchone()

    def active_delivery(self, courier_id: int):
        return self.db.execute(
            _DELIVERY_SELECT + " WHERE d.courier_id=? AND d.state!='arrived' AND d.order_id NOT IN (SELECT order_id FROM order_cancellations)",
            (courier_id,),
        ).fetchone()

    def deliveries_for(self, user_id: int, admin: bool = False):
        condition = " WHERE d.order_id NOT IN (SELECT order_id FROM order_cancellations)"
        if not admin:
            condition += " AND (d.courier_id=? OR o.user_id=?)"
        params = () if admin else (user_id, user_id)
        return self.db.execute(
            _DELIVERY_SELECT + condition
            + " ORDER BY (d.state='arrived'), d.assigned_at DESC, d.order_id DESC LIMIT 20",
            params,
        ).fetchall()

    def admin_orders(self, limit: int = 20):
        return self.db.execute("""
            SELECT o.* FROM active_orders AS o LEFT JOIN deliveries AS d ON d.order_id=o.id
            WHERE d.order_id IS NULL OR d.state!='arrived'
            ORDER BY (o.status='accepted'), o.id LIMIT ?
        """, (limit,)).fetchall()

    def admin_order_count(self) -> int:
        return self.db.execute("""
            SELECT COUNT(*) FROM active_orders AS o LEFT JOIN deliveries AS d ON d.order_id=o.id
            WHERE d.order_id IS NULL OR d.state!='arrived'
        """).fetchone()[0]

    def ready_delivery_orders(self, limit: int = 10):
        return self.db.execute("""
            SELECT o.* FROM active_orders AS o LEFT JOIN deliveries AS d ON d.order_id=o.id
            WHERE d.order_id IS NULL
            ORDER BY o.id DESC LIMIT ?
        """, (limit,)).fetchall()

    def dispatch_waiting(self):
        self.dispatch_routes()

    def create_courier_invite(self, admin_id: int, raw_phone: str = "") -> tuple[str, str] | None:
        import secrets
        formatted, tail = "", ""
        if raw_phone:
            parsed = self.normalize_phone_tail(raw_phone)
            if not parsed:
                return None
            tail, formatted = parsed
        token = secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:12]
        with self.db:
            self.db.execute(
                "INSERT INTO courier_invites(token, phone, phone_tail, created_by, created_at) VALUES(?,?,?,?,?)",
                (token, formatted, tail, admin_id, time.time()),
            )
            if tail:
                self.db.execute(
                    "INSERT OR REPLACE INTO pending_couriers(phone_tail, phone, added_by, created_at) VALUES(?,?,?,?)",
                    (tail, formatted, admin_id, time.time()),
                )
        return token, formatted

    def accept_courier_invite(self, user_id: int, token: str) -> dict | None:
        row = self.db.execute("SELECT * FROM courier_invites WHERE token=?", (token,)).fetchone()
        if not row:
            return None
        with self.db:
            self.db.execute("DELETE FROM courier_invites WHERE token=?", (token,))
            if row["phone_tail"]:
                self.db.execute("DELETE FROM pending_couriers WHERE phone_tail=?", (row["phone_tail"],))
            if row["phone"]:
                self.db.execute(
                    "UPDATE users SET phone=? WHERE user_id=? AND NULLIF(phone,'') IS NULL",
                    (row["phone"], user_id),
                )
            self.db.execute("INSERT OR IGNORE INTO staff_roles(user_id, role) VALUES(?, 'courier')", (user_id,))
        return {"phone": row["phone"], "created_by": row["created_by"]}

    def pending_couriers(self):
        return self.db.execute("SELECT * FROM pending_couriers ORDER BY created_at DESC").fetchall()

    def claim_order(self, order_id, courier_id):
        """Accept any unassigned non-cancelled order at any time without time/load blocks."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if not self.has_role(courier_id,'courier') or self.delivery(order_id):
                return False
            order=self.order(order_id)
            nominee=self.db.execute("SELECT courier FROM order_nominees WHERE order_id=?",(order_id,)).fetchone()
            if self.cancelled(order_id) or (nominee and nominee[0]!=courier_id) or not order or order['user_id']==courier_id:
                return False
            self.db.execute('DELETE FROM courier_offers WHERE order_id=? OR uid=?', (order_id, courier_id))
            self.db.execute('INSERT INTO courier_offers(order_id,uid,expires) VALUES(?,?,?)',
                            (order_id,courier_id,time.time()+3153600000))
            offer=self.db.execute('SELECT id FROM courier_offers WHERE order_id=? AND uid=?',(order_id,courier_id)).fetchone()
            if not offer:
                return False
            offer_id = offer['id']
        return self.assign_delivery(order_id, courier_id, connect_chat=True, offer_id=offer_id)

    def admin_assign_order(self, order_id: int, courier_id: int, admin_id: int) -> bool:
        order = self.order(order_id)
        if not order or self.cancelled(order_id) or self.delivery(order_id):
            return False
        if not self.has_role(courier_id, "courier") or order["user_id"] == courier_id:
            return False
        now = time.time()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.delivery(order_id) or self.cancelled(order_id):
                return False
            self.db.execute("INSERT OR REPLACE INTO order_nominees VALUES(?,?)", (order_id, courier_id))
            self.db.execute("DELETE FROM courier_offers WHERE order_id=? OR uid=?", (order_id, courier_id))
            self.db.execute("INSERT INTO courier_offers(order_id,uid,expires) VALUES(?,?,?)",
                            (order_id, courier_id, now + 3153600000))
            offer_id = self.db.execute(
                "SELECT id FROM courier_offers WHERE order_id=? AND uid=?",
                (order_id, courier_id),
            ).fetchone()["id"]
            if order["status"] == "pending":
                self.db.execute(
                    "UPDATE orders SET status='accepted', accepted_at=?, accepted_by=? WHERE id=? AND status='pending'",
                    (now, admin_id, order_id),
                )
                self.db.execute("INSERT OR IGNORE INTO outbox(order_id,kind) VALUES(?,'customer_accepted')", (order_id,))
        ok = self.assign_delivery(order_id, courier_id, connect_chat=True, offer_id=offer_id)
        if not ok:
            with self.db:
                self.db.execute("DELETE FROM courier_offers WHERE id=?", (offer_id,))
                self.db.execute("DELETE FROM order_nominees WHERE order_id=? AND courier=?", (order_id, courier_id))
        return ok

    def assign_delivery(self, order_id: int, courier_id: int, *, connect_chat=False, route_ml=None, offer_id=None) -> bool:
        """Start an accepted order; caller must authorize the configured admin."""
        try:
            with self.db:
                if offer_id is not None:
                    claimed=self.db.execute("""DELETE FROM courier_offers WHERE id=? AND order_id=? AND uid=?
                        AND expires>? AND EXISTS(SELECT 1 FROM staff_roles WHERE user_id=? AND role='courier')""",
                        (offer_id,order_id,courier_id,time.time(),courier_id))
                    if not claimed.rowcount:
                        return False
                    changed=self.db.execute("""UPDATE orders SET status='accepted',accepted_at=?,accepted_by=?
                        WHERE id=? AND status='pending'""",(time.time(),courier_id,order_id))
                    if changed.rowcount:
                        self.db.execute("INSERT OR IGNORE INTO outbox(order_id,kind) VALUES(?,'customer_accepted')",(order_id,))
                cursor = self.db.execute("""
                    INSERT INTO deliveries(order_id, courier_id, assigned_at)
                    SELECT id, ?, ? FROM active_orders
                    WHERE NOT EXISTS(SELECT 1 FROM order_nominees n WHERE n.order_id=active_orders.id AND n.courier!=?) AND id=? AND status='accepted' AND user_id!=?
                      AND NOT EXISTS (SELECT 1 FROM deliveries WHERE order_id=?)
                """, (courier_id, time.time(), courier_id, order_id, courier_id, order_id))
                if cursor.rowcount != 1:
                    raise sqlite3.IntegrityError("Unavailable delivery")
                if route_ml is not None and self.db.execute("SELECT 1 FROM loads WHERE uid=?", (courier_id,)).fetchone():
                    if not self.db.execute("UPDATE loads SET available_ml=available_ml-? WHERE uid=? AND available_ml>=?",
                                           (route_ml,courier_id,route_ml)).rowcount:
                        raise sqlite3.IntegrityError("Insufficient water")
                    self.db.execute("INSERT INTO water_reservations VALUES(?,?)",(order_id,route_ml))
                    self.db.execute("""UPDATE deliveries SET (latitude,longitude,accuracy,updated_at,live_until,
                        source_message_id,last_update_id,state)=(SELECT lat,lon,accuracy,observed,expiry,source,seq,
                        'en_route' FROM loads WHERE uid=?) WHERE order_id=? AND EXISTS (SELECT 1 FROM loads
                        WHERE uid=? AND expiry>? AND observed>=?)""",(courier_id,order_id,courier_id,time.time(),time.time()-120))
                if connect_chat:
                    self.db.execute("""
                        INSERT INTO delivery_chats(user_id,order_id,started_at)
                        SELECT ?, id, ? FROM orders WHERE id=?
                        UNION ALL SELECT user_id,id,? FROM orders WHERE id=?
                        ON CONFLICT(user_id) DO UPDATE SET order_id=excluded.order_id,
                            started_at=excluded.started_at
                        WHERE NOT EXISTS (SELECT 1 FROM deliveries WHERE
                            order_id=delivery_chats.order_id AND state!='arrived')
                    """, (courier_id,time.time(),order_id,time.time(),order_id))
                self._enqueue_delivery_events(order_id, "assigned")
                return True
        except sqlite3.IntegrityError:
            # A conflicting assignment or an incomplete reservation rolls back together.
            return False

    def _enqueue_delivery_events(self, order_id: int, action: str):
        if action == 'assigned':
            assigned=self.db.execute("SELECT courier_id FROM deliveries WHERE order_id=?",(order_id,)).fetchone()
            if assigned:
                courier_id=assigned[0]
                self.db.execute("""INSERT OR IGNORE INTO courier_bulletins(order_id,recipient_id,kind)
                    SELECT ?,user_id,'claimed' FROM staff_roles WHERE role IN ('courier','admin') AND user_id!=?""",
                    (order_id,courier_id))
                admin_id=getattr(self,'admin_id',None)
                if admin_id and admin_id!=courier_id:
                    self.db.execute("INSERT OR IGNORE INTO courier_bulletins(order_id,recipient_id,kind) VALUES(?,?,'claimed')",
                                    (order_id,admin_id))

        self.db.execute("""
            INSERT OR IGNORE INTO delivery_events(order_id, kind, recipient_id)
            SELECT d.order_id, ?, o.chat_id FROM deliveries AS d
            JOIN orders AS o ON o.id=d.order_id WHERE d.order_id=?
        """, (action + "_customer", order_id))
        self.db.execute("""
            INSERT OR IGNORE INTO delivery_events(order_id, kind, recipient_id)
            SELECT order_id, ?, courier_id FROM deliveries WHERE order_id=?
        """, (action + "_courier", order_id))

    def record_location(self, order_id: int, courier_id: int, *, latitude: float,
                        longitude: float, accuracy: float | None, updated_at: float,
                        source_message_id: int, live_until: float, update_id: int) -> bool:
        if not (math.isfinite(latitude) and math.isfinite(longitude)
                and -90 <= latitude <= 90 and -180 <= longitude <= 180
                and math.isfinite(updated_at) and math.isfinite(live_until)
                and live_until > updated_at
                and (accuracy is None or (math.isfinite(accuracy) and accuracy >= 0))):
            return False
        with self.db:
            cursor = self.db.execute("""
                UPDATE deliveries SET state='en_route', latitude=?, longitude=?, accuracy=?,
                    updated_at=?, source_message_id=?, live_until=?, last_update_id=?,
                    tracking_stopped=0
                WHERE order_id=? AND courier_id=? AND state!='arrived' AND order_id NOT IN (SELECT order_id FROM order_cancellations)
                  AND last_update_id<? AND CAST(assigned_at AS INTEGER)<=?
                  AND (updated_at IS NULL OR updated_at<=?)
                  AND (source_message_id IS NULL OR source_message_id<=?)
                  AND (tracking_stopped=0 OR source_message_id IS NULL OR source_message_id<?)
            """, (latitude, longitude, accuracy, updated_at, source_message_id, live_until,
                  update_id, order_id, courier_id, update_id, updated_at, updated_at,
                  source_message_id, source_message_id))
            return cursor.rowcount == 1

    def mark_arrived(self, order_id: int, courier_id: int) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE deliveries SET state='arrived', arrived_at=?, tracking_stopped=1
                WHERE order_id=? AND courier_id=? AND state!='arrived' AND order_id NOT IN (SELECT order_id FROM order_cancellations)
            """, (time.time(), order_id, courier_id))
            if cursor.rowcount != 1:
                return False
            self._enqueue_delivery_events(order_id, "arrived")
            return True

    def stop_tracking(self, order_id: int, update_id: int | None = None) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE deliveries SET tracking_stopped=1,
                    last_update_id=MAX(last_update_id, COALESCE(?, last_update_id))
                WHERE order_id=? AND (? IS NULL OR last_update_id<?)
            """, (update_id, order_id, update_id, update_id))
            return cursor.rowcount == 1

    def set_customer_map(self, order_id: int, message_id: int,
                         expires_at: float, update_id: int) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE deliveries SET customer_map_message_id=?, map_expires_at=?,
                    synced_update_id=MAX(synced_update_id, MIN(last_update_id, ?))
                WHERE order_id=?
            """, (message_id, expires_at, update_id, order_id))
            return cursor.rowcount == 1

    def clear_customer_map(self, order_id: int) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE deliveries SET customer_map_message_id=NULL, map_expires_at=NULL
                WHERE order_id=?
            """, (order_id,))
            return cursor.rowcount == 1

    def mark_location_synced(self, order_id: int, update_id: int) -> bool:
        with self.db:
            cursor = self.db.execute("""
                UPDATE deliveries SET synced_update_id=MAX(synced_update_id, ?)
                WHERE order_id=? AND last_update_id>=?
            """, (update_id, order_id, update_id))
            return cursor.rowcount == 1

    def pending_location_sync(self):
        now = time.time()
        return self.db.execute(_DELIVERY_SELECT + """
            WHERE (d.customer_map_message_id IS NOT NULL AND (
                d.state='arrived' OR d.tracking_stopped=1 OR d.live_until<=?
                OR d.map_expires_at<=? OR d.last_update_id>d.synced_update_id
            )) OR (d.customer_map_message_id IS NULL AND d.latitude IS NOT NULL
                AND d.state!='arrived' AND d.tracking_stopped=0)
            ORDER BY d.assigned_at, d.order_id LIMIT 30
        """, (now, now)).fetchall()

    def delivery_events_due(self):
        return self.db.execute("""
            SELECT * FROM delivery_events WHERE status='pending' AND next_attempt<=?
            ORDER BY id LIMIT 30
        """, (time.time(),)).fetchall()

    def delivery_event_sent(self, event_id: int):
        with self.db:
            self.db.execute("""
                UPDATE delivery_events SET status='sent', last_error=NULL WHERE id=?
            """, (event_id,))

    def delivery_event_failed(self, event_id: int, error: str, *,
                              delay: float = 30, blocked: bool = False):
        with self.db:
            self.db.execute("""
                UPDATE delivery_events SET status=?, attempts=attempts+1,
                    next_attempt=?, last_error=? WHERE id=?
            """, ("blocked" if blocked else "pending", time.time() + delay, error, event_id))

    def revive_delivery_events(self, user_id: int):
        with self.db:
            self.db.execute("""
                UPDATE delivery_events SET status='pending', next_attempt=0
                WHERE recipient_id=? AND status!='sent'
            """, (user_id,))

    def start_chat(self, user_id: int, order_id: int) -> bool:
        now = time.time()
        with self.db:
            cursor = self.db.execute("""
                INSERT INTO delivery_chats(user_id, order_id, started_at)
                SELECT ?, d.order_id, ? FROM deliveries AS d
                JOIN orders AS o ON o.id=d.order_id
                WHERE d.order_id NOT IN (SELECT order_id FROM order_cancellations) AND d.order_id=? AND (?=d.courier_id OR ?=o.user_id)
                  AND (d.state!='arrived' OR d.arrived_at>=?)
                ON CONFLICT(user_id) DO UPDATE SET
                    order_id=excluded.order_id, started_at=excluded.started_at
            """, (user_id, now, order_id, user_id, user_id, now - CHAT_GRACE_SECONDS))
            return cursor.rowcount == 1

    def stop_chat(self, user_id: int):
        with self.db:
            self.db.execute("DELETE FROM delivery_chats WHERE user_id=?", (user_id,))

    def chat_order(self, user_id: int):
        row = self.db.execute(_DELIVERY_SELECT + """
            JOIN delivery_chats AS c ON c.order_id=d.order_id
            WHERE c.user_id=? AND (d.courier_id=? OR o.user_id=?)
              AND (d.state!='arrived' OR d.arrived_at>=?)
        """, (user_id, user_id, user_id, time.time() - CHAT_GRACE_SECONDS)).fetchone()
        if row is None:
            self.stop_chat(user_id)
        return row

    def claim_relay(self, sender_id: int, source_message_id: int, order_id: int) -> bool:
        now = time.time()
        with self.db:
            cursor = self.db.execute("""
                INSERT OR IGNORE INTO delivery_relays
                    (sender_id, source_message_id, order_id, created_at)
                SELECT ?, ?, d.order_id, ? FROM deliveries AS d
                JOIN orders AS o ON o.id=d.order_id
                JOIN delivery_chats AS c ON c.order_id=d.order_id AND c.user_id=?
                WHERE d.order_id NOT IN (SELECT order_id FROM order_cancellations) AND d.order_id=? AND (?=d.courier_id OR ?=o.user_id)
                  AND (d.state!='arrived' OR d.arrived_at>=?)
            """, (sender_id, source_message_id, now, sender_id, order_id,
                  sender_id, sender_id, now - CHAT_GRACE_SECONDS))
            return cursor.rowcount == 1

    def finish_relay(self, sender_id: int, source_message_id: int, *, error: bool = False):
        with self.db:
            self.db.execute("""
                UPDATE delivery_relays SET state=?
                WHERE sender_id=? AND source_message_id=? AND state='pending'
            """, ("error" if error else "sent", sender_id, source_message_id))

    def relay(self, sender_id: int, source_message_id: int):
        return self.db.execute("""
            SELECT * FROM delivery_relays WHERE sender_id=? AND source_message_id=?
        """, (sender_id, source_message_id)).fetchone()
