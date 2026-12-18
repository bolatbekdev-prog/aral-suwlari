"""Offline delivery/live-location/chat integration tests through PTB dispatch."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from telegram import Update

import test_bot as harness
from delivery import distance_meters

ADMIN, CUSTOMER, OTHER = harness.ADMIN, harness.CUSTOMER, harness.OTHER


class DeliveryTelegram(harness.FakeTelegram):
    def __init__(self):
        super().__init__()
        self.endpoint_failures = []

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        if endpoint not in ("sendLocation", "editMessageLiveLocation", "stopMessageLiveLocation", "copyMessage"):
            return await super().do_request(url, method, request_data=request_data, **kwargs)
        params = request_data.parameters if request_data else {}
        self.calls.append((endpoint, params))
        if self.endpoint_failures and self.endpoint_failures[0][0] == endpoint:
            _, code, description = self.endpoint_failures.pop(0)
            return code, json.dumps({"ok": False, "error_code": code, "description": description}).encode()
        self.next_message_id += 1
        if endpoint == "copyMessage":
            result = {"message_id": self.next_message_id}
        else:
            result = {
                "message_id": params.get("message_id", self.next_message_id),
                "date": int(time.time()), "chat": {"id": params["chat_id"], "type": "private"},
                "location": {
                    "latitude": params.get("latitude", 42.45), "longitude": params.get("longitude", 59.6),
                    **({"live_period": params.get("live_period", 900)} if endpoint != "stopMessageLiveLocation" else {}),
                },
            }
        return 200, json.dumps({"ok": True, "result": result}).encode()


class DeliveryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    open_app = harness.BotIntegrationTests.open_app
    restart = harness.BotIntegrationTests.restart
    asyncTearDown = harness.BotIntegrationTests.asyncTearDown
    message = harness.BotIntegrationTests.message
    callback = harness.BotIntegrationTests.callback
    make_order = harness.BotIntegrationTests.make_order
    sent_to = harness.BotIntegrationTests.sent_to

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "orders.sqlite3"
        self.transport = DeliveryTelegram()
        self.counter, self.errors = 0, []
        await self.open_app()

    async def trip(self, user_id=CUSTOMER):
        await harness.register(self,ADMIN)
        order = await self.make_order(user_id)
        await harness.confirm(self,order["id"],ADMIN)
        return self.store.delivery(order["id"])

    async def live(self, *, user_id=ADMIN, message_id=800, latitude=42.45, longitude=59.60,
                   period=900, accuracy=15, edited=False, sent_at=None, edited_at=None,
                   update_id=None, **fields):
        self.counter += 1
        now = int(time.time())
        location = {"latitude": latitude, "longitude": longitude}
        if period is not None:
            location["live_period"] = period
        if accuracy is not None:
            location["horizontal_accuracy"] = accuracy
        message = {
            "message_id": message_id, "date": now if sent_at is None else sent_at,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Courier"},
            "location": location, **fields,
        }
        if edited:
            message["edit_date"] = now if edited_at is None else edited_at
        update = Update.de_json({
            "update_id": self.counter if update_id is None else update_id,
            "edited_message" if edited else "message": message,
        }, self.app.bot)
        await self.app.process_update(update)

    def calls(self, method):
        return [params for endpoint, params in self.transport.calls if endpoint == method]

    async def test_phone_pin_after_dispatch_starts_checkout_without_relaying_it(self):
        trip = await self.trip()
        order_id = trip["order_id"]
        self.assertIsNotNone(self.store.chat_order(CUSTOMER))
        before = self.store.delivery(order_id)["target_latitude"]
        await self.message(location={"latitude":42.50, "longitude":59.70})
        draft = self.store.draft(CUSTOMER)
        self.assertEqual((draft["step"], draft["latitude"], draft["longitude"]), ("phone",42.5,59.7))
        self.assertEqual(self.store.delivery(order_id)["target_latitude"], before)

    async def test_loaded_route_shares_one_stream_and_waits_for_customer(self):
        courier=778899
        self.store.add_role(courier,"courier")
        await self.message(courier,text="/yuk 650")
        await self.live(user_id=courier)
        first=await self.make_order()
        await harness.confirm(self,first["id"],courier)
        await self.message(OTHER,text="/buyurtma")
        await self.message(OTHER,text="42.46,59.61")
        await self.message(OTHER,text="901234567")
        await self.message(OTHER,text="20 litr · 8 000 so‘m")
        await self.message(OTHER,text="/vaqt")
        kb=self.sent_to(OTHER)[-1]["reply_markup"]["inline_keyboard"]
        await self.callback(kb[-1][0]["callback_data"],user_id=OTHER,chat_id=OTHER)
        await self.message(OTHER,text="2")
        second=self.store.latest(OTHER)
        await self.callback(f"accept:{second['id']}")
        self.assertIsNone(self.store.delivery(second['id']))
        await self.live(user_id=OTHER,latitude=42.46,longitude=59.61)
        await harness.confirm(self,second["id"],courier)
        self.assertEqual(self.store.delivery(second['id'])['courier_id'],courier)
        self.assertEqual({p['chat_id'] for p in self.calls('sendLocation')},{CUSTOMER,OTHER})
        await self.live(user_id=courier,edited=True,latitude=42.46,longitude=59.61)
        self.assertEqual(self.store.delivery(second['id'])['state'],'arrived')
        self.assertNotEqual(self.store.delivery(first['id'])['state'],'arrived')
        for uid in (CUSTOMER,courier,courier):
            await self.callback(f"hand:{second['id']}",user_id=uid,chat_id=uid)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM handoffs").fetchone()[0],1)

    async def test_water_choices_survive_restart_and_reach_courier(self):
        from bot import WATER_OPTIONS
        await self.message(ADMIN, text="/myid")
        self.store.add_role(ADMIN, "courier")
        for option in WATER_OPTIONS:
            await self.message(text="/order")
            await self.message(text="42.46,59.61")
            count = self.store.pending_count()
            await self.message(text="901234567")
            self.assertEqual(self.store.pending_count(), count)
            await self.restart()
            await self.message(text="20 litr")
            await self.message(text=option)
            order = self.store.latest(CUSTOMER)
            self.assertEqual(order["water_option"], option)
            self.assertIn(option, self.sent_to(ADMIN)[-1]["text"])
            await harness.confirm(self,order["id"],ADMIN)
            self.assertIn(option, self.sent_to(ADMIN)[-1]["text"])
            await self.callback(f"dconfirm:{order['id']}")

    async def test_removed_roles_and_active_trip(self):
        self.store.seed_admin(OTHER)
        await self.message(CUSTOMER, text=f"/deladmin {OTHER}")
        self.assertTrue(self.service.is_admin(OTHER))
        await self.message(ADMIN, text=f"/deladmin {OTHER}")
        await self.restart()
        self.store.seed_admin(OTHER)
        self.assertFalse(self.service.is_admin(OTHER))
        trip = await self.trip()
        await self.message(ADMIN, text=f"/delcourier {ADMIN}")
        self.assertFalse(self.store.has_role(ADMIN, "courier"))
        await self.callback(f"dconfirm:{trip['order_id']}")
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "arrived")
        second = await self.make_order()
        await self.callback(f"accept:{second['id']}")
        self.assertIsNone(self.store.delivery(second["id"]))

    async def test_live_map_button_points_to_customer_map_and_recovers_deleted_map(self):
        trip = await self.trip()
        await self.live()
        oid = trip["order_id"]
        mid = self.store.delivery(oid)["customer_map_message_id"]
        await self.callback(f"live:{oid}", user_id=CUSTOMER, chat_id=CUSTOMER)
        self.assertEqual(self.sent_to(CUSTOMER)[-1]["reply_parameters"]["message_id"], mid)
        self.transport.endpoint_failures.append(("editMessageLiveLocation", 400, "Bad Request: message to edit not found"))
        await self.live(edited=True, latitude=42.455)
        self.assertNotEqual(self.store.delivery(oid)["customer_map_message_id"], mid)
        self.assertEqual(self.calls("sendLocation")[-1]["chat_id"], CUSTOMER)

    async def test_second_admin_card_tracks_status_silently(self):
        self.store.add_role(OTHER, "admin")
        order = await self.make_order()
        initial = len(self.sent_to(OTHER))
        await self.callback(f"accept:{order['id']}")
        self.assertEqual(self.store.order(order['id'])['status'],'pending')
        await harness.register(self,ADMIN)
        await harness.confirm(self,order['id'],ADMIN)
        edits = [call for call in self.calls("editMessageText") if call["chat_id"] == OTHER]
        self.assertIn("Жеткериў басланды", edits[-1]["text"])
        self.assertEqual(len(self.sent_to(OTHER)), initial + 1)
        self.assertIn(f"#{order['id']}", self.sent_to(OTHER)[-1]["text"])

    async def test_native_destination_map_is_private(self):
        order = await self.make_order()
        number = order["id"]
        await self.callback(f"point:{number}", user_id=OTHER, chat_id=OTHER)
        self.assertFalse(self.calls("sendLocation"))
        await self.callback(f"point:{number}", user_id=CUSTOMER, chat_id=CUSTOMER)
        sent = self.calls("sendLocation")[-1]
        self.assertEqual((sent["latitude"], sent["longitude"]), (order["latitude"], order["longitude"]))
        self.assertNotIn("live_period", sent)

    async def test_customer_can_see_live_map_in_last_minute(self):
        await self.trip()
        await self.live(period=60)
        self.assertEqual(self.calls("sendLocation")[-1]["live_period"], 60)
        await self.live(edited=True, period=60, latitude=42.455)
        self.assertEqual(self.calls("editMessageLiveLocation")[-1]["latitude"], 42.455)

    async def test_accepted_orders_get_free_registered_courier_with_chat_and_live_map(self):
        dispatcher, courier = OTHER, 778899
        await self.message(dispatcher, text="/myid")
        await self.message(courier, text="/myid")
        await self.message(courier, text=f"/addadmin {courier}")
        self.assertFalse(self.store.has_role(courier, "admin"))
        await self.message(ADMIN, text=f"/addadmin {dispatcher}")
        await self.message(dispatcher, text=f"/addcourier {courier}")
        await self.restart()
        order = await self.make_order()
        number = order["id"]
        self.assertTrue(self.sent_to(dispatcher, f"#{number}"))
        await self.callback(f"accept:{number}", user_id=dispatcher, chat_id=dispatcher)
        self.assertIsNone(self.store.delivery(number))
        await harness.confirm(self,number,courier)
        self.assertEqual(self.store.delivery(number)["courier_id"], courier)
        self.assertTrue(self.sent_to(courier, "Share live location"))
        await self.message(courier, text="I am on my way")
        self.assertTrue(self.sent_to(CUSTOMER, "I am on my way"))
        await self.message(text="Second entrance")
        self.assertTrue(self.sent_to(courier, "Second entrance"))
        await self.live(user_id=courier)
        self.assertEqual(self.calls("sendLocation")[-1]["chat_id"], CUSTOMER)
        await self.live(user_id=courier, edited=True, latitude=42.451)
        self.assertEqual(self.calls("editMessageLiveLocation")[-1]["chat_id"], CUSTOMER)
        second = await self.make_order()
        await self.callback(f"accept:{second['id']}")
        await self.callback(f"assign:{second['id']}:{courier}")
        self.assertIsNone(self.store.delivery(second["id"]))
        await self.callback(f"dconfirm:{number}", user_id=dispatcher, chat_id=dispatcher)
        self.assertNotEqual(self.store.delivery(number)["state"], "arrived")
        await self.callback(f"dconfirm:{number}", user_id=courier, chat_id=courier)
        self.assertTrue(self.sent_to(CUSTOMER, "орнына жетип келди"))
        await harness.confirm(self,second["id"],courier)
        self.assertEqual(self.store.active_delivery(courier)["order_id"], second["id"])

    async def test_admin_added_after_order_receives_open_order_card(self):
        order = await self.make_order()
        late_admin = 889900
        self.store.track_user(user_id=late_admin,chat_id=late_admin,full_name="Late admin",username=None)
        self.store.add_role(late_admin,"admin")
        await self.service.deliver(self.app.bot)
        self.assertTrue(self.sent_to(late_admin,f"#{order['id']}"))

    async def test_admin_starts_once_and_customer_receives_trip_and_chat(self):
        trip = await self.trip()
        self.assertEqual(trip["courier_id"], ADMIN)
        self.assertEqual(trip["state"], "assigned")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жеткериў басланды")), 1)
        self.assertIn("Share live location", self.sent_to(ADMIN)[-1]["text"])
        customer_buttons = self.sent_to(CUSTOMER)[-1]["reply_markup"]["inline_keyboard"]
        self.assertEqual(customer_buttons[0][0]["callback_data"], f"chat:{trip['order_id']}")
        await self.callback(f"dstart:{trip['order_id']}")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жеткериў басланды")), 1)

    async def test_start_requires_admin_accepted_order_and_one_active_trip(self):
        order = await self.make_order()
        await self.callback(f"dstart:{order['id']}")
        self.assertIsNone(self.store.delivery(order["id"]))
        await self.callback(f"accept:{order['id']}")
        await self.callback(f"dstart:{order['id']}", user_id=OTHER, chat_id=OTHER)
        await self.callback(f"dstart:{order['id']}", user_id=ADMIN, chat_id=OTHER)
        self.assertIsNone(self.store.delivery(order["id"]))
        self.store.add_role(ADMIN, "courier")
        await self.service.delivery.flush(self.app.bot)
        second = await self.make_order(OTHER)
        await self.callback(f"accept:{second['id']}")
        await self.callback(f"dstart:{second['id']}")
        self.assertIsNone(self.store.delivery(second["id"]))

    async def test_live_map_moves_with_edits_and_survives_restart(self):
        trip = await self.trip()
        await self.live()
        initial = self.calls("sendLocation")
        self.assertEqual(len(initial), 1)
        self.assertEqual(initial[0]["chat_id"], CUSTOMER)
        self.assertGreaterEqual(initial[0]["live_period"], 60)
        map_id = self.store.delivery(trip["order_id"])["customer_map_message_id"]
        await self.restart()
        await self.live(edited=True, latitude=42.455, longitude=59.605)
        edits = self.calls("editMessageLiveLocation")
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["message_id"], map_id)
        self.assertEqual(edits[0]["chat_id"], CUSTOMER)
        self.assertAlmostEqual(edits[0]["latitude"], 42.455)
        self.assertEqual(len(self.calls("sendLocation")), 1)

    async def test_static_forwarded_stale_and_unrelated_live_points_do_not_track(self):
        trip = await self.trip()
        await self.live(period=None)
        await self.live(sent_at=int(time.time()) - 300, period=900)
        await self.live(forward_origin={
            "type": "user", "date": int(time.time()),
            "sender_user": {"id": OTHER, "is_bot": False, "first_name": "Other"},
        })
        await self.live(user_id=OTHER)
        await self.live(edited=True, message_id=799)
        self.assertEqual(self.calls("sendLocation"), [])
        self.assertIsNone(self.store.delivery(trip["order_id"])["source_message_id"])

    async def test_wrong_source_and_out_of_order_edits_cannot_move_map(self):
        trip = await self.trip()
        await self.live()
        recorded = self.store.delivery(trip["order_id"])
        await self.live(edited=True, message_id=799, latitude=41.0)
        await self.live(edited=True, update_id=recorded["last_update_id"] - 1, latitude=41.0)
        self.assertEqual(self.calls("editMessageLiveLocation"), [])
        self.assertAlmostEqual(self.store.delivery(trip["order_id"])["latitude"], 42.45)

    async def test_stopping_live_map_requires_new_source_to_resume(self):
        trip = await self.trip()
        await self.live()
        await self.live(edited=True, period=None)
        self.assertEqual(len(self.calls("stopMessageLiveLocation")), 1)
        self.assertTrue(self.store.delivery(trip["order_id"])["tracking_stopped"])
        await self.live(edited=True)
        self.assertEqual(len(self.calls("sendLocation")), 1)
        await self.live(message_id=801)
        self.assertEqual(len(self.calls("sendLocation")), 2)
        self.assertFalse(self.store.delivery(trip["order_id"])["tracking_stopped"])

    async def test_source_expiry_stops_map_without_movement_update(self):
        trip = await self.trip()
        await self.live()
        with self.store.db:
            self.store.db.execute("UPDATE deliveries SET live_until=? WHERE order_id=?", (time.time() - 1, trip["order_id"]))
        await self.service.delivery.flush(self.app.bot)
        self.assertEqual(len(self.calls("stopMessageLiveLocation")), 1)
        self.assertIsNone(self.store.delivery(trip["order_id"])["customer_map_message_id"])
        self.assertIn("тоқтаған", self.service.delivery.status_text(trip["order_id"]))

    async def test_auto_arrival_is_once_and_stops_map(self):
        trip = await self.trip()
        await self.live()
        await self.live(edited=True, latitude=42.4601, longitude=59.6176, accuracy=15)
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "arrived")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жетип келди!")), 1)
        self.assertEqual(len(self.calls("stopMessageLiveLocation")), 1)
        await self.live(edited=True, latitude=42.4601, longitude=59.6176, accuracy=15)
        await self.callback(f"dconfirm:{trip['order_id']}")
        await self.service.delivery.flush(self.app.bot)
        self.assertEqual(len(self.sent_to(CUSTOMER, "жетип келди!")), 1)

    async def test_unknown_or_poor_accuracy_does_not_auto_arrive(self):
        trip = await self.trip()
        await self.live(latitude=42.4601, longitude=59.6176, accuracy=None)
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "en_route")
        await self.live(edited=True, latitude=42.4601, longitude=59.6176, accuracy=400)
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "en_route")
        await self.live(edited=True, latitude=42.4601, longitude=59.6176, edited_at=int(time.time()) - 180)
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "en_route")

    async def test_manual_arrival_needs_confirm_and_authorized_order(self):
        trip = await self.trip()
        await self.callback(f"darrive:{trip['order_id']}")
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "assigned")
        buttons = self.sent_to(ADMIN)[-1]["reply_markup"]["inline_keyboard"]
        self.assertEqual(buttons[0][0]["callback_data"], f"dconfirm:{trip['order_id']}")
        await self.callback(f"dconfirm:{trip['order_id']}", user_id=CUSTOMER, chat_id=CUSTOMER)
        await self.callback(f"dconfirm:{trip['order_id']}", user_id=ADMIN, chat_id=OTHER)
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "assigned")
        await self.callback(f"dcancel:{trip['order_id']}")
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "assigned")
        await self.callback(f"dconfirm:{trip['order_id']}")
        self.assertEqual(self.store.delivery(trip["order_id"])["state"], "arrived")

    async def test_arrival_notice_survives_failure_and_restart(self):
        trip = await self.trip()
        self.transport.fail_once(CUSTOMER, 500, "Internal Server Error")
        await self.callback(f"dconfirm:{trip['order_id']}")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жетип келди!")), 0)
        await self.restart()
        await self.message(text="/status")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жетип келди!")), 1)

    async def test_map_transport_failure_is_retried_from_stored_point(self):
        trip = await self.trip()
        self.transport.endpoint_failures.append(("sendLocation", 500, "Internal Server Error"))
        await self.live()
        self.assertIsNone(self.store.delivery(trip["order_id"])["customer_map_message_id"])
        await self.restart()
        await self.service.delivery.flush(self.app.bot)
        self.assertIsNotNone(self.store.delivery(trip["order_id"])["customer_map_message_id"])
        self.assertEqual(len(self.calls("sendLocation")), 2)

    async def test_old_trip_live_edits_do_not_track_the_next_customer(self):
        trip = await self.trip()
        await self.live()
        await self.callback(f"dconfirm:{trip['order_id']}")
        second = await self.trip(OTHER)
        await self.live(edited=True, latitude=41.0)
        self.assertIsNone(self.store.delivery(second["order_id"])["source_message_id"])
        await self.live(message_id=900, latitude=41.0)
        self.assertEqual(self.calls("sendLocation")[-1]["chat_id"], OTHER)

    async def test_chat_is_private_selected_and_two_way_without_auto_switch(self):
        trip = await self.trip()
        order_id = trip["order_id"]
        await self.message(CUSTOMER, text="/endchat")
        await self.message(ADMIN, text="/endchat")
        await self.callback(f"chat:{order_id}", user_id=OTHER, chat_id=OTHER)
        self.assertIsNone(self.store.chat_order(OTHER))
        await self.callback(f"chat:{order_id}", user_id=CUSTOMER, chat_id=OTHER)
        self.assertIsNone(self.store.chat_order(CUSTOMER))
        await self.callback(f"chat:{order_id}", user_id=CUSTOMER, chat_id=CUSTOMER)
        await self.message(text="Entrance is on the left")
        self.assertIn(f"#{order_id}", self.sent_to(ADMIN, "Entrance is on the left")[-1]["text"])
        self.assertIsNone(self.store.chat_order(ADMIN))
        await self.message(ADMIN, text=f"/chat {order_id}")
        await self.message(ADMIN, text="I see the gate")
        self.assertIn("Дүкан ийеси", self.sent_to(CUSTOMER, "I see the gate")[-1]["text"])
        await self.message(text="/endchat")
        await self.message(text="No longer relayed")
        self.assertEqual(self.sent_to(ADMIN, "No longer relayed"), [])

    async def test_chat_media_and_duplicate_updates_and_restart(self):
        trip = await self.trip()
        await self.message(text=f"/chat {trip['order_id']}")
        await self.restart()
        await self.message(text="Only once", message_id=700)
        await self.message(text="Only once", message_id=700)
        self.assertEqual(len(self.sent_to(ADMIN, "Only once")), 1)
        await self.message(photo=[{"file_id": "photo", "file_unique_id": "unique", "width": 50, "height": 50}])
        self.assertEqual(len(self.calls("copyMessage")), 1)
        self.assertEqual(self.calls("copyMessage")[0]["chat_id"], ADMIN)

    async def test_chat_does_not_relay_order_data_commands_or_contacts(self):
        trip = await self.trip()
        await self.message(text=f"/chat {trip['order_id']}")
        await self.message(text="/help")
        self.assertEqual(self.sent_to(ADMIN, "/help"), [])
        await self.message(contact={"phone_number": "998991111111", "first_name": "Private", "user_id": CUSTOMER})
        self.assertEqual(self.sent_to(ADMIN, "998991111111"), [])
        await self.message(text="/order")
        self.assertIsNone(self.store.chat_order(CUSTOMER))
        await self.message(text="42.45,59.60")
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "phone")
        self.assertEqual(self.sent_to(ADMIN, "42.45,59.60"), [])
        await self.message(text=f"/chat {trip['order_id']}")
        self.assertIsNone(self.store.chat_order(CUSTOMER))

    async def test_chat_grace_expires_and_cannot_be_reopened(self):
        trip = await self.trip()
        await self.callback(f"dconfirm:{trip['order_id']}")
        await self.message(text=f"/chat {trip['order_id']}")
        self.assertIsNotNone(self.store.chat_order(CUSTOMER))
        with self.store.db:
            self.store.db.execute("UPDATE deliveries SET arrived_at=? WHERE order_id=?", (time.time() - 3601, trip["order_id"]))
        await self.message(text="Expired secret")
        self.assertEqual(self.sent_to(ADMIN, "Expired secret"), [])
        await self.message(text=f"/chat {trip['order_id']}")
        self.assertIsNone(self.store.chat_order(CUSTOMER))

    async def test_delivery_list_is_scoped_and_ready_orders_can_start(self):
        order = await self.make_order()
        await self.callback(f"accept:{order['id']}")
        await self.message(ADMIN, text="/deliveries")
        self.assertIn("Бос жеткериўши күтилмекте", self.sent_to(ADMIN)[-1]["text"])
        self.store.add_role(ADMIN, "courier")
        await self.service.delivery.flush(self.app.bot)
        await harness.confirm(self,order["id"],ADMIN)
        await self.message(OTHER, text="/deliveries")
        self.assertNotIn(f"#{order['id']}", self.sent_to(OTHER)[-1]["text"])
        await self.message(text="/deliveries")
        self.assertIn(f"#{order['id']}", self.sent_to(CUSTOMER)[-1]["text"])


class DistanceTests(unittest.TestCase):
    def test_known_distances(self):
        self.assertEqual(distance_meters(42, 59, 42, 59), 0)
        self.assertAlmostEqual(distance_meters(0, 0, 0, 1), 111195, delta=1)
        self.assertGreater(distance_meters(0, 0, 0, 180), 20000000)


if __name__ == "__main__":
    unittest.main()
