"""Offline tests for delivery persistence, isolation and replay protection."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import Store


ADMIN = 111
CUSTOMER = 222
OTHER = 333


class DeliveryStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "deliveries.sqlite3"
        self.clock_patch = patch("delivery_store.time.time", return_value=1000.0)
        self.clock = self.clock_patch.start()
        self.store = Store(self.path)
        for user_id in (ADMIN, CUSTOMER, OTHER):
            self.store.track_user(user_id=user_id, chat_id=user_id,
                                  full_name=f"User {user_id}", username=None)

    def tearDown(self):
        self.store.close()
        self.clock_patch.stop()
        self.directory.cleanup()

    def restart(self):
        self.store.close()
        self.store = Store(self.path)

    def order(self, user_id=CUSTOMER, message_id=1, accepted=True):
        self.store.begin_draft(user_id)
        self.store.set_location(user_id, 42.4601, 59.6176)
        order = self.store.submit(user_id=user_id, chat_id=user_id,
                                  full_name=f"User {user_id}", username=None,
                                  phone="+998901234567", source_message_id=message_id)
        if accepted:
            self.store.accept(order["id"], ADMIN)
        return order["id"]

    def trip(self):
        order_id = self.order()
        self.assertTrue(self.store.assign_delivery(order_id, ADMIN))
        return order_id

    def location(self, order_id, **overrides):
        values = dict(latitude=42.45, longitude=59.60, accuracy=10,
                      updated_at=1001, source_message_id=100,
                      live_until=1900, update_id=10)
        values.update(overrides)
        courier_id = values.pop("courier_id", ADMIN)
        return self.store.record_location(order_id, courier_id, **values)

    def snapshot(self, table):
        return [dict(row) for row in self.store.db.execute(f"SELECT * FROM {table}")]

    def test_assignment_requires_accepted_non_self_order_and_only_one_active_trip(self):
        pending = self.order(accepted=False)
        self.assertFalse(self.store.assign_delivery(pending, ADMIN))
        self.assertFalse(self.store.assign_delivery(9999, ADMIN))
        self_owned = self.order(user_id=ADMIN)
        self.assertFalse(self.store.assign_delivery(self_owned, ADMIN))
        first = self.order(message_id=2)
        second = self.order(user_id=OTHER)
        self.assertTrue(self.store.assign_delivery(first, ADMIN))
        self.assertFalse(self.store.assign_delivery(first, ADMIN))
        self.assertFalse(self.store.assign_delivery(first, OTHER))
        self.assertFalse(self.store.assign_delivery(second, ADMIN))
        self.assertEqual(self.store.active_delivery(ADMIN)["order_id"], first)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.db:
                self.store.db.execute(
                    "INSERT INTO deliveries(order_id,courier_id,assigned_at) VALUES (?,?,?)",
                    (second, ADMIN, 1000),
                )
        self.assertFalse(self.store.mark_arrived(first, OTHER))
        self.assertTrue(self.store.mark_arrived(first, ADMIN))
        self.assertFalse(self.store.mark_arrived(first, ADMIN))
        self.assertTrue(self.store.assign_delivery(second, ADMIN))
        self.assertEqual(self.store.order(first)["status"], "accepted")
        self.assertEqual(len([event for event in self.store.delivery_events_due()
                              if event["order_id"] == first]), 4)

    def test_assignment_and_arrival_events_commit_atomically(self):
        order_id = self.order()
        self.store.db.executescript("""
            CREATE TRIGGER reject_delivery_event BEFORE INSERT ON delivery_events
            BEGIN SELECT RAISE(ABORT, 'test failure'); END;
        """)
        self.assertFalse(self.store.assign_delivery(order_id, ADMIN))
        self.assertIsNone(self.store.delivery(order_id))
        self.assertEqual(self.store.delivery_events_due(), [])

    def test_location_rejects_replays_wrong_courier_old_source_and_invalid_coordinates(self):
        order_id = self.trip()
        self.assertTrue(self.location(order_id))
        for overrides in (
            {"update_id": 10}, {"update_id": 9},
            {"update_id": 11, "courier_id": OTHER},
            {"update_id": 11, "source_message_id": 99},
            {"update_id": 11, "updated_at": 999},
            {"update_id": 11, "latitude": float("nan")},
            {"update_id": 11, "longitude": 181},
            {"update_id": 11, "accuracy": -1},
            {"update_id": 11, "live_until": 1000},
        ):
            with self.subTest(overrides=overrides):
                self.assertFalse(self.location(order_id, **overrides))
        self.restart()
        self.assertEqual(self.store.delivery(order_id)["last_update_id"], 10)
        self.assertTrue(self.location(order_id, update_id=11, updated_at=1002))
        self.assertEqual(self.store.delivery(order_id)["state"], "en_route")
        self.assertTrue(self.store.mark_arrived(order_id, ADMIN))
        self.assertFalse(self.location(order_id, update_id=12, updated_at=1003))

    def test_second_precision_updates_and_new_live_source_after_stop(self):
        self.clock.return_value = 1000.8
        order_id = self.trip()
        self.assertTrue(self.location(order_id, updated_at=1000))
        self.assertTrue(self.store.stop_tracking(order_id, update_id=11))
        self.assertFalse(self.store.stop_tracking(order_id, update_id=10))
        self.assertFalse(self.location(order_id, update_id=12, updated_at=1002))
        self.assertTrue(self.location(order_id, update_id=12, updated_at=1002,
                                      source_message_id=101))
        self.assertEqual(self.store.delivery(order_id)["tracking_stopped"], 0)

    def test_map_sync_state_survives_restart_and_does_not_ack_newer_location(self):
        order_id = self.trip()
        self.assertTrue(self.location(order_id))
        self.assertEqual(len(self.store.pending_location_sync()), 1)
        self.store.set_customer_map(order_id, 500, 1800, 10)
        self.assertEqual(self.store.pending_location_sync(), [])
        self.assertTrue(self.location(order_id, update_id=11, updated_at=1002))
        self.store.mark_location_synced(order_id, 10)
        self.assertEqual(len(self.store.pending_location_sync()), 1)
        self.assertFalse(self.store.mark_location_synced(order_id, 12))
        self.restart()
        self.assertEqual(self.store.delivery(order_id)["customer_map_message_id"], 500)
        self.assertEqual(self.store.delivery(order_id)["synced_update_id"], 10)
        self.store.mark_location_synced(order_id, 11)
        self.assertEqual(self.store.pending_location_sync(), [])
        self.store.mark_arrived(order_id, ADMIN)
        self.assertEqual(len(self.store.pending_location_sync()), 1)
        self.store.clear_customer_map(order_id)
        self.assertEqual(self.store.pending_location_sync(), [])

    def test_expired_source_without_customer_map_is_stopped_by_worker(self):
        order_id = self.trip()
        self.assertTrue(self.location(order_id))
        self.clock.return_value = 2000
        self.assertEqual(len(self.store.pending_location_sync()), 1)
        self.store.stop_tracking(order_id)
        self.assertEqual(self.store.pending_location_sync(), [])

    def test_event_retry_resume_and_dedup_are_persistent_and_recipient_scoped(self):
        order_id = self.trip()
        events = self.store.delivery_events_due()
        customer = next(row for row in events if row["recipient_id"] == CUSTOMER)
        courier = next(row for row in events if row["recipient_id"] == ADMIN)
        self.store.delivery_event_failed(customer["id"], "Forbidden", blocked=True)
        self.store.delivery_event_failed(courier["id"], "NetworkError", delay=60)
        self.assertEqual(self.store.delivery_events_due(), [])
        self.restart()
        self.store.revive_delivery_events(CUSTOMER)
        self.assertEqual([row["id"] for row in self.store.delivery_events_due()], [customer["id"]])
        self.assertEqual(self.store.delivery_events_due()[0]["attempts"], 1)
        self.store.delivery_event_sent(customer["id"])
        self.store.revive_delivery_events(CUSTOMER)
        self.assertEqual(self.store.delivery_events_due(), [])
        self.clock.return_value = 1061
        self.assertEqual([row["id"] for row in self.store.delivery_events_due()], [courier["id"]])
        self.store.mark_arrived(order_id, ADMIN)
        self.store.mark_arrived(order_id, ADMIN)
        self.assertEqual(len(self.snapshot("delivery_events")), 4)

    def test_chat_authorization_grace_expiry_and_restart(self):
        order_id = self.trip()
        self.assertFalse(self.store.start_chat(OTHER, order_id))
        self.assertFalse(self.store.start_chat(CUSTOMER, 9999))
        self.assertTrue(self.store.start_chat(CUSTOMER, order_id))
        self.assertTrue(self.store.start_chat(ADMIN, order_id))
        self.restart()
        self.assertEqual(self.store.chat_order(CUSTOMER)["order_id"], order_id)
        self.store.mark_arrived(order_id, ADMIN)
        self.clock.return_value = 4599
        self.assertIsNotNone(self.store.chat_order(CUSTOMER))
        self.assertTrue(self.store.start_chat(ADMIN, order_id))
        self.clock.return_value = 4601
        self.assertIsNone(self.store.chat_order(CUSTOMER))
        self.assertIsNone(self.store.chat_order(ADMIN))
        self.assertFalse(self.store.start_chat(CUSTOMER, order_id))
        self.assertEqual(self.snapshot("delivery_chats"), [])

    def test_chat_rechecks_participation_and_relay_is_claimed_only_once(self):
        order_id = self.trip()
        self.assertFalse(self.store.claim_relay(CUSTOMER, 50, order_id))
        self.store.start_chat(CUSTOMER, order_id)
        self.assertTrue(self.store.claim_relay(CUSTOMER, 50, order_id))
        self.assertFalse(self.store.claim_relay(CUSTOMER, 50, order_id))
        self.store.finish_relay(CUSTOMER, 50)
        self.store.finish_relay(CUSTOMER, 50, error=True)
        self.assertEqual(self.store.relay(CUSTOMER, 50)["state"], "sent")
        self.restart()
        self.assertFalse(self.store.claim_relay(CUSTOMER, 50, order_id))
        self.assertTrue(self.store.claim_relay(CUSTOMER, 51, order_id))
        self.store.finish_relay(CUSTOMER, 51, error=True)
        self.assertFalse(self.store.claim_relay(CUSTOMER, 51, order_id))
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO delivery_chats(user_id,order_id,started_at) VALUES (?,?,?)",
                (OTHER, order_id, 1000),
            )
        self.assertFalse(self.store.claim_relay(OTHER, 52, order_id))
        self.assertIsNone(self.store.chat_order(OTHER))
        self.store.stop_chat(CUSTOMER)
        self.assertIsNone(self.store.chat_order(CUSTOMER))
        self.assertFalse(self.store.claim_relay(CUSTOMER, 53, order_id))

    def test_admin_and_participant_queries_include_ready_orders_and_hide_arrived_orders(self):
        pending = self.order(accepted=False)
        accepted = self.order(message_id=2)
        other = self.order(user_id=OTHER)
        self.assertEqual(self.store.admin_order_count(), 3)
        self.assertEqual({row["id"] for row in self.store.admin_orders()}, {pending, accepted, other})
        self.assertEqual({row["id"] for row in self.store.ready_delivery_orders()}, {pending, accepted, other})
        self.store.assign_delivery(accepted, ADMIN)
        self.assertEqual([row["id"] for row in self.store.ready_delivery_orders()], [other,pending])
        self.assertEqual(self.store.deliveries_for(OTHER), [])
        self.assertEqual(self.store.deliveries_for(CUSTOMER)[0]["order_id"], accepted)
        self.assertEqual(self.store.deliveries_for(ADMIN, admin=True)[0]["customer_id"], CUSTOMER)
        self.store.mark_arrived(accepted, ADMIN)
        self.assertEqual(self.store.admin_order_count(), 2)
        self.assertEqual({row["id"] for row in self.store.admin_orders()}, {pending, other})
        self.assertEqual(self.store.pending_count(), 1)
        self.assertEqual(self.store.pending_orders()[0]["id"], pending)

    def test_schema_upgrade_is_additive_and_preserves_all_existing_records(self):
        self.order()
        self.store.begin_draft(OTHER)
        tables = ("users", "orders", "drafts", "outbox")
        before = {table: self.snapshot(table) for table in tables}
        with self.store.db:
            for table in ("delivery_relays", "delivery_chats", "delivery_events", "deliveries"):
                self.store.db.execute(f"DROP TABLE {table}")
        self.restart()
        for table in tables:
            self.assertEqual(self.snapshot(table), before[table])
        self.assertEqual(self.store.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.store.db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
