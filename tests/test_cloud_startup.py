"""Cloud cutover must use the existing database, never silently replace it."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from database import Store
from run_service import validate_database


class CloudStartupTests(unittest.TestCase):
    def test_missing_database_is_rejected_without_creating_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.sqlite3"
            with self.assertRaises(ValueError):
                validate_database(path)
            self.assertFalse(path.exists())

    def test_empty_database_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.sqlite3"
            sqlite3.connect(path).close()
            with self.assertRaises(ValueError):
                validate_database(path)

    def test_existing_database_is_validated_without_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing.sqlite3"
            store = Store(path)
            store.track_user(user_id=123, chat_id=123, full_name="Existing", username=None)
            before = list(store.db.iterdump())
            validate_database(path)
            self.assertEqual(list(store.db.iterdump()), before)
            store.close()


if __name__ == "__main__":
    unittest.main()
