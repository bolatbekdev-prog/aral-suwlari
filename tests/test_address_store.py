"""Address-only orders and atomic upgrades of existing SQLite databases."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from database import Store
from delivery_store import DeliveryStore


class AddressStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "address.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def restart(self):
        self.store.close()
        self.store = Store(self.path)

    def submit(self, message_id=1):
        return self.store.submit(user_id=222, chat_id=222, full_name="Customer",
                                  username=None, phone="+998901234567",
                                  source_message_id=message_id)

    def test_address_requires_explicit_mode_and_survives_restart_with_null_coordinates(self):
        self.assertFalse(self.store.request_address(222))
        self.assertFalse(self.store.set_address(222, "Nukus, Dostlıq 15"))
        self.store.begin_draft(222)
        self.assertFalse(self.store.set_address(222, "Nukus, Dostlıq 15"))
        self.assertTrue(self.store.request_address(222))
        self.restart()
        self.assertEqual(self.store.draft(222)["awaiting_address"], 1)
        self.assertTrue(self.store.set_address(222, "  Nukus, Dostlıq 15\n2-qabat  "))
        draft = self.store.draft(222)
        self.assertEqual(draft["step"], "phone")
        self.assertEqual(draft["awaiting_address"], 0)
        self.assertEqual(draft["delivery_address"], "Nukus, Dostlıq 15\n2-qabat")
        self.assertIsNone(draft["latitude"])
        self.assertIsNone(draft["longitude"])
        self.assertFalse(self.store.request_address(222))
        self.assertFalse(self.store.set_address(222, "Changed unexpectedly"))
        self.restart()
        order = self.submit()
        self.assertEqual(order["delivery_address"], "Nukus, Dostlıq 15\n2-qabat")
        self.assertIsNone(order["latitude"])
        self.assertIsNone(order["longitude"])
        self.assertIsNone(self.store.draft(222))
        self.assertEqual(self.store.user(222)["phone"], "+998901234567")
        self.assertEqual(len(self.store.due_notifications()), 2)
        self.restart()
        self.assertEqual(dict(self.store.order(order["id"])), dict(order))
        self.assertEqual(self.submit()["id"], order["id"])
        self.assertEqual(self.store.pending_count(), 1)

    def test_empty_or_oversize_address_keeps_awaiting_address(self):
        self.store.begin_draft(222)
        self.store.request_address(222)
        for value in ("", " \n\t ", "x" * 1001):
            with self.subTest(length=len(value)):
                self.assertFalse(self.store.set_address(222, value))
                self.assertEqual(self.store.draft(222)["awaiting_address"], 1)
                self.assertEqual(self.store.draft(222)["step"], "location")
        self.assertIsNone(self.submit())

    def test_real_location_clears_address_and_new_order_resets_all_fallback_state(self):
        self.store.begin_draft(222)
        self.store.request_address(222)
        self.store.set_address(222, "Nukus, Dostlıq 15")
        self.assertTrue(self.store.set_location(222, 42.46, 59.61))
        order = self.submit()
        self.assertIsNone(order["delivery_address"])
        self.assertEqual((order["latitude"], order["longitude"]), (42.46, 59.61))
        self.store.begin_draft(222)
        self.store.request_address(222)
        self.store.set_address(222, "Another house")
        self.store.begin_draft(222)
        draft = self.store.draft(222)
        self.assertEqual(draft["step"], "location")
        self.assertEqual(draft["awaiting_address"], 0)
        self.assertIsNone(draft["delivery_address"])
        self.assertIsNone(draft["latitude"])
        self.assertIsNone(draft["longitude"])
        self.store.request_address(222)
        self.store.cancel_draft(222)
        self.assertIsNone(self.store.draft(222))
        self.assertIsNotNone(self.store.order(order["id"]))

    def test_corrupt_phone_step_without_address_or_coordinates_cannot_submit(self):
        self.store.begin_draft(222)
        with self.store.db:
            self.store.db.execute("UPDATE drafts SET step='phone' WHERE user_id=222")
        self.assertIsNone(self.submit())
        self.assertEqual(self.store.pending_count(), 0)
        self.assertIsNotNone(self.store.draft(222))


class AddressMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "legacy.sqlite3"
        self.store = None
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE users (
                user_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL,
                full_name TEXT NOT NULL DEFAULT '', username TEXT, phone TEXT,
                first_seen REAL NOT NULL, last_seen REAL NOT NULL
            );
            CREATE TABLE drafts (
                user_id INTEGER PRIMARY KEY,
                step TEXT NOT NULL CHECK(step IN ('location','phone')),
                latitude REAL, longitude REAL, updated_at REAL NOT NULL
            );
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                full_name TEXT NOT NULL, username TEXT, phone TEXT NOT NULL,
                latitude REAL NOT NULL, longitude REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','accepted')),
                created_at REAL NOT NULL, accepted_at REAL, accepted_by INTEGER,
                source_message_id INTEGER NOT NULL, legacy_note TEXT DEFAULT 'retained',
                UNIQUE(chat_id,source_message_id)
            );
            CREATE INDEX orders_user ON orders(user_id,id);
            CREATE INDEX orders_status ON orders(status,id);
            CREATE INDEX orders_custom_phone ON orders(phone);
            CREATE TABLE outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL REFERENCES orders(id),
                kind TEXT NOT NULL CHECK(kind IN ('admin_order','customer_receipt','customer_accepted')),
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sent','blocked')),
                attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                last_error TEXT, UNIQUE(order_id,kind)
            );
            CREATE TABLE order_audit(order_id INTEGER, status TEXT);
            CREATE TRIGGER orders_custom_audit AFTER UPDATE OF status ON orders
            BEGIN INSERT INTO order_audit(order_id,status) VALUES (NEW.id,NEW.status); END;
            CREATE VIEW order_summary AS SELECT id,status,legacy_note FROM orders;
            INSERT INTO users VALUES (111,111,'Admin',NULL,NULL,90,100);
            INSERT INTO users VALUES (222,222,'Customer','known','+998901234567',90,100);
            INSERT INTO users VALUES (333,333,'Draft owner',NULL,NULL,90,100);
            INSERT INTO drafts VALUES (333,'phone',41.1,60.2,99);
            INSERT INTO orders(id,user_id,chat_id,full_name,username,phone,latitude,longitude,
                status,created_at,accepted_at,accepted_by,source_message_id,legacy_note)
            VALUES (7,222,222,'Customer','known','+998901234567',42.46,59.61,
                'accepted',90,95,111,20,'old accepted');
            INSERT INTO orders(id,user_id,chat_id,full_name,phone,latitude,longitude,
                status,created_at,source_message_id,legacy_note)
            VALUES (11,222,222,'Customer','+998901234567',43.1,60.2,'pending',99,21,'old pending');
            INSERT INTO orders(id,user_id,chat_id,full_name,phone,latitude,longitude,
                created_at,source_message_id) VALUES (100,222,222,'Deleted','+998901234567',42,59,99,22);
            DELETE FROM orders WHERE id=100;
            INSERT INTO outbox VALUES (3,7,'admin_order','sent',2,105,NULL);
            INSERT INTO outbox VALUES (4,11,'admin_order','blocked',3,110,'Forbidden');
        """)
        legacy = DeliveryStore()
        legacy.db = db
        legacy._init_deliveries()
        self.assertTrue(legacy.assign_delivery(7, 111))
        self.assertTrue(legacy.start_chat(222, 7))
        self.assertTrue(legacy.claim_relay(222, 500, 7))
        legacy.finish_relay(222, 500)
        with db:
            db.execute("""
                UPDATE deliveries SET state='en_route', latitude=42.4, longitude=59.6,
                    accuracy=10, updated_at=100, source_message_id=90, live_until=1000,
                    last_update_id=123, customer_map_message_id=600, map_expires_at=900,
                    synced_update_id=123 WHERE order_id=7
            """)
        self.tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        self.before = {name: self.snapshot(db, name) for name in self.tables}
        self.sequence_before = self.snapshot(db, "sqlite_sequence")
        # These tables may gain columns during migration; every other table keeps its SQL.
        self.children_before = {name: self.schema(db, name) for name in self.tables
                                if name not in ("orders", "drafts", "users")}
        db.close()

    def tearDown(self):
        if self.store is not None:
            self.store.close()
        self.directory.cleanup()

    @staticmethod
    def snapshot(db, table):
        return [dict(row) for row in db.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]

    @staticmethod
    def schema(db, table):
        return db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]

    def test_upgrade_preserves_data_child_foreign_keys_indexes_triggers_views_and_sequence(self):
        self.store = Store(self.path)
        db = self.store.db
        for table, rows in self.before.items():
            after = self.snapshot(db, table)
            self.assertEqual(len(after), len(rows), table)
            for previous, current in zip(rows, after):
                self.assertEqual({key: current[key] for key in previous}, previous, table)
        self.assertEqual({row["name"]: row["seq"] for row in self.snapshot(db, "sqlite_sequence")},
                         {row["name"]: row["seq"] for row in self.sequence_before})
        for table, schema in self.children_before.items():
            self.assertEqual(self.schema(db, table), schema, table)
        self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("PRAGMA foreign_key_list(outbox)").fetchone()["table"], "orders")
        self.assertEqual(db.execute("PRAGMA foreign_key_list(deliveries)").fetchone()["table"], "orders")
        columns = {row["name"]: row for row in db.execute("PRAGMA table_info(orders)")}
        self.assertEqual(columns["latitude"]["notnull"], 0)
        self.assertEqual(columns["longitude"]["notnull"], 0)
        self.assertIn("delivery_address", columns)
        self.assertIn("language", {row["name"] for row in db.execute("PRAGMA table_info(users)")})
        self.assertEqual(self.store.draft(333)["awaiting_address"], 0)
        self.assertIsNone(self.store.order(7)["delivery_address"])
        self.assertEqual([row["id"] for row in db.execute("SELECT * FROM order_summary ORDER BY id")], [7, 11])
        objects = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        self.assertIn("orders_custom_phone", objects)
        self.assertIn("orders_custom_audit", objects)
        self.assertNotIn("orders_address_upgrade", objects)
        self.assertTrue(self.store.accept(11, 111))
        self.assertEqual(self.snapshot(db, "order_audit"), [{"order_id": 11, "status": "accepted"}])
        with self.assertRaises(sqlite3.IntegrityError):
            with db:
                db.execute("INSERT INTO outbox(order_id,kind) VALUES (999,'admin_order')")
        self.store.begin_draft(222)
        self.store.request_address(222)
        self.store.set_address(222, "Nukus, GPS joq, Dostlıq 15")
        order = self.store.submit(user_id=222, chat_id=222, full_name="Customer", username=None,
                                  phone="+998901234567", source_message_id=23)
        self.assertEqual(order["id"], 101)
        self.assertEqual(order["legacy_note"], "retained")
        self.assertIsNone(order["latitude"])
        self.assertEqual(order["delivery_address"], "Nukus, GPS joq, Dostlıq 15")
        with self.assertRaises(sqlite3.IntegrityError):
            with db:
                db.execute("""
                    INSERT INTO orders(user_id,chat_id,full_name,phone,created_at,source_message_id)
                    VALUES (222,222,'Duplicate','+998901234567',100,23)
                """)

    def test_reopening_migrated_database_is_idempotent(self):
        self.store = Store(self.path)
        snapshot = {name: self.snapshot(self.store.db, name) for name in self.tables}
        schema = list(self.store.db.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
        self.store.close()
        self.store = Store(self.path)
        for table, rows in snapshot.items():
            self.assertEqual(self.snapshot(self.store.db, table), rows)
        self.assertEqual([tuple(row) for row in self.store.db.execute("SELECT name,sql FROM sqlite_master ORDER BY name")],
                         [tuple(row) for row in schema])

    def test_failed_integrity_check_rolls_back_entire_schema_and_data_upgrade(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        with db:
            db.execute("INSERT INTO outbox(order_id,kind) VALUES (999,'admin_order')")
        original_orders = self.schema(db, "orders")
        original_drafts = self.schema(db, "drafts")
        original_data = {name: self.snapshot(db, name) for name in self.tables}
        db.close()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "foreign keys"):
            Store(self.path)
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            self.assertEqual(self.schema(db, "orders"), original_orders)
            self.assertEqual(self.schema(db, "drafts"), original_drafts)
            for table, rows in original_data.items():
                self.assertEqual(self.snapshot(db, table), rows)
            self.assertIsNone(db.execute(
                "SELECT name FROM sqlite_master WHERE name='orders_address_upgrade'"
            ).fetchone())
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
