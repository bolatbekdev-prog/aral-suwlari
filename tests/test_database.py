"""User registry persistence and non-destructive migration tests."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import Store


class UserStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "store.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def restart(self):
        self.store.close()
        self.store = Store(self.path)

    def order(self, user_id=10, message_id=1, name="First", username="first",
              phone="+998901234567"):
        self.store.begin_draft(user_id)
        self.store.set_location(user_id, 42.46, 59.61)
        return self.store.submit(
            user_id=user_id, chat_id=user_id, full_name=name,
            username=username, phone=phone, source_message_id=message_id,
        )

    def snapshot(self, table):
        return [dict(row) for row in self.store.db.execute(f"SELECT * FROM {table}")]

    def test_profiles_are_unique_and_refresh_without_losing_phone_or_first_seen(self):
        with patch("database.time.time", return_value=100):
            self.order()
        with patch("database.time.time", return_value=200):
            self.store.track_user(user_id=10, chat_id=10, full_name="New name", username=None)
        self.assertEqual(self.store.user_count(), 1)
        user = self.store.user(10)
        self.assertEqual(user["full_name"], "New name")
        self.assertIsNone(user["username"])
        self.assertEqual(user["phone"], "+998901234567")
        self.assertEqual(user["first_seen"], 100)
        self.assertEqual(user["last_seen"], 200)
        self.restart()
        self.assertEqual(dict(self.store.user(10)), dict(user))

    def test_users_without_orders_are_counted_and_pages_have_order_counts(self):
        with patch("database.time.time", return_value=100):
            for user_id in range(1, 12):
                self.store.track_user(user_id=user_id, chat_id=user_id,
                                      full_name=f"User {user_id}", username=None)
        with patch("database.time.time", return_value=200):
            self.order(user_id=1)
            self.order(user_id=1, message_id=2)
        self.assertEqual(self.store.user_count(), 11)
        first = self.store.users_page()
        second = self.store.users_page(offset=8)
        self.assertEqual(len(first), 8)
        self.assertEqual(len(second), 3)
        self.assertEqual([row["user_id"] for row in first], [1, 11, 10, 9, 8, 7, 6, 5])
        self.assertEqual([row["user_id"] for row in second], [4, 3, 2])
        self.assertEqual(first[0]["order_count"], 2)
        self.assertEqual(first[1]["order_count"], 0)
        self.assertEqual(self.store.users_page(offset=100), [])

    def test_historical_orders_and_drafts_backfill_without_changing_data(self):
        with patch("database.time.time", return_value=100):
            first = self.order()
        self.store.accept(first["id"], 999)
        with patch("database.time.time", return_value=200):
            self.order(message_id=2, name="Latest name", username=None, phone="+998911234567")
        with patch("database.time.time", return_value=300):
            self.store.begin_draft(10)
            self.store.begin_draft(20)
        before = {name: self.snapshot(name) for name in ("orders", "drafts", "outbox")}
        with self.store.db:
            self.store.db.execute("DROP TABLE users")  # An existing, pre-registry database.
        self.restart()
        self.assertEqual(self.store.user_count(), 2)
        known = self.store.user(10)
        self.assertEqual(known["full_name"], "Latest name")
        self.assertIsNone(known["username"])
        self.assertEqual(known["phone"], "+998911234567")
        self.assertEqual(known["first_seen"], 100)
        self.assertEqual(known["last_seen"], 300)
        unknown = self.store.user(20)
        self.assertEqual(unknown["full_name"], "")
        self.assertIsNone(unknown["phone"])
        self.assertEqual(unknown["chat_id"], 20)
        self.assertEqual(unknown["first_seen"], 300)
        for name, rows in before.items():
            self.assertEqual(self.snapshot(name), rows)
        self.restart()
        self.assertEqual(self.store.user_count(), 2)
        self.assertEqual(dict(self.store.user(10)), dict(known))

    def test_only_successful_new_orders_update_phone(self):
        with patch("database.time.time", return_value=100):
            order = self.order()
        self.assertIsNone(self.store.submit(
            user_id=10, chat_id=10, full_name="Bad", username=None,
            phone="+998921234567", source_message_id=2,
        ))
        self.order(message_id=1, name="Replay", phone="+998931234567")
        self.assertEqual(self.store.user(10)["phone"], "+998901234567")
        self.assertEqual(self.store.user(10)["full_name"], "First")
        self.assertEqual(self.store.pending_count(), 1)
        self.assertEqual(self.store.latest(10)["id"], order["id"])
        self.order(message_id=2, name="New", phone="+998941234567")
        self.assertEqual(self.store.user(10)["phone"], "+998941234567")

    def test_registry_failure_rolls_back_entire_submission(self):
        self.store.begin_draft(10)
        self.store.set_location(10, 42.46, 59.61)
        self.store.db.executescript("""
            CREATE TRIGGER reject_user BEFORE INSERT ON users
            BEGIN SELECT RAISE(ABORT, 'test registry failure'); END;
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.submit(user_id=10, chat_id=10, full_name="First", username=None,
                              phone="+998901234567", source_message_id=1)
        self.assertEqual(self.store.pending_count(), 0)
        self.assertEqual(self.store.user_count(), 0)
        self.assertEqual(self.store.draft(10)["step"], "phone")
        self.assertEqual(self.snapshot("outbox"), [])


if __name__ == "__main__":
    unittest.main()
