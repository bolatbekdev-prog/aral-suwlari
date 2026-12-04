"""Address-only deliveries retain real NULL targets and manual arrival."""

import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import test_delivery as harness

ADMIN, CUSTOMER = harness.ADMIN, harness.CUSTOMER
ADDRESS = "Nókis, Berdaq kóshesi 12, 3-úy; dúkan aldında"


class AddressDeliveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = harness.DeliveryIntegrationTests.asyncSetUp
    open_app = harness.DeliveryIntegrationTests.open_app
    restart = harness.DeliveryIntegrationTests.restart
    asyncTearDown = harness.DeliveryIntegrationTests.asyncTearDown
    message = harness.DeliveryIntegrationTests.message
    callback = harness.DeliveryIntegrationTests.callback
    sent_to = harness.DeliveryIntegrationTests.sent_to
    calls = harness.DeliveryIntegrationTests.calls
    live = harness.DeliveryIntegrationTests.live

    def make_order(self, *, address=ADDRESS, coordinates=None):
        self.store.begin_draft(CUSTOMER)
        if coordinates is None:
            self.assertTrue(self.store.request_address(CUSTOMER))
            self.assertTrue(self.store.set_address(CUSTOMER, address))
        else:
            self.assertTrue(self.store.set_location(CUSTOMER, *coordinates))
        order = self.store.submit(
            user_id=CUSTOMER, chat_id=CUSTOMER, full_name="Customer", username="customer",
            phone="+998901234567", source_message_id=70,
        )
        self.assertTrue(self.store.accept(order["id"], ADMIN))
        return self.store.order(order["id"])

    async def start_trip(self, **kwargs):
        order = self.make_order(**kwargs)
        await self.message(ADMIN, text="/myid")
        self.store.add_role(ADMIN, "courier")
        await self.service.delivery.flush(self.app.bot)
        await harness.harness.confirm(self,order["id"],ADMIN)
        return self.store.delivery(order["id"])

    async def test_address_is_projected_without_placeholder_coordinates(self):
        delivery = await self.start_trip()
        self.assertEqual(delivery["delivery_address"], ADDRESS)
        self.assertIsNone(delivery["target_latitude"])
        self.assertIsNone(delivery["target_longitude"])
        self.assertEqual(delivery["state"], "assigned")
        listed = self.store.deliveries_for(CUSTOMER)[0]
        self.assertEqual(listed["delivery_address"], ADDRESS)
        self.assertIsNone(listed["target_latitude"])

    async def test_courier_receives_address_search_and_manual_arrival_instructions(self):
        delivery = await self.start_trip()
        notice = self.sent_to(ADMIN)[-1]
        self.assertIn(ADDRESS, notice["text"])
        self.assertIn("автомат белгиленбейди", notice["text"])
        self.assertIn("Жетип келдим", notice["text"])
        self.assertNotIn("100 м", notice["text"])
        buttons = [button for row in notice["reply_markup"]["inline_keyboard"] for button in row]
        search = next(button for button in buttons if button.get("url"))
        self.assertEqual(search["text"], "Google Maps")
        self.assertEqual(notice["reply_markup"]["inline_keyboard"][0][1]["text"], "Yandex Maps")
        self.assertEqual(parse_qs(urlsplit(search["url"]).query), {"api": ["1"], "query": [ADDRESS]})
        self.assertIn(f"darrive:{delivery['order_id']}", [button.get("callback_data") for button in buttons])

    async def test_address_live_tracking_never_calculates_arrival_distance(self):
        delivery = await self.start_trip()
        with patch("delivery.distance_meters", side_effect=AssertionError("Address has no GPS target")):
            await self.live(latitude=0, longitude=0, accuracy=1)
            await self.live(edited=True, latitude=42.4601, longitude=59.6176, accuracy=1)
        current = self.store.delivery(delivery["order_id"])
        self.assertEqual(current["state"], "en_route")
        self.assertIsNone(current["arrived_at"])
        self.assertIsNone(current["target_latitude"])
        self.assertEqual(self.calls("sendLocation")[0]["chat_id"], CUSTOMER)
        self.assertEqual(self.calls("sendLocation")[0]["latitude"], 0)
        self.assertAlmostEqual(self.calls("editMessageLiveLocation")[-1]["latitude"], 42.4601)
        self.assertEqual(self.sent_to(CUSTOMER, "жетип келди!"), [])

    async def test_manual_arrival_for_address_stops_map_and_notifies_once(self):
        delivery = await self.start_trip()
        order_id = delivery["order_id"]
        await self.live()
        await self.callback(f"darrive:{order_id}")
        self.assertEqual(self.store.delivery(order_id)["state"], "en_route")
        await self.callback(f"dconfirm:{order_id}")
        await self.callback(f"dconfirm:{order_id}")
        self.assertEqual(self.store.delivery(order_id)["state"], "arrived")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жетип келди!")), 1)
        self.assertEqual(len(self.calls("stopMessageLiveLocation")), 1)

    async def test_address_and_live_map_survive_restart(self):
        delivery = await self.start_trip()
        await self.live()
        map_id = self.store.delivery(delivery["order_id"])["customer_map_message_id"]
        await self.restart()
        await self.live(edited=True, latitude=42.46, longitude=59.61)
        current = self.store.delivery(delivery["order_id"])
        self.assertEqual(current["delivery_address"], ADDRESS)
        self.assertIsNone(current["target_latitude"])
        self.assertEqual(current["customer_map_message_id"], map_id)
        self.assertEqual(current["state"], "en_route")

    async def test_address_delivery_retains_private_two_way_chat(self):
        delivery = await self.start_trip()
        order_id = delivery["order_id"]
        await self.message(text=f"/chat {order_id}")
        await self.message(text="The blue gate is open")
        self.assertEqual(len(self.sent_to(ADMIN, "The blue gate is open")), 1)
        await self.message(ADMIN, text=f"/chat {order_id}")
        await self.message(ADMIN, text="I see the blue gate")
        self.assertEqual(len(self.sent_to(CUSTOMER, "I see the blue gate")), 1)

    async def test_coordinate_delivery_preserves_precise_map_and_auto_arrival(self):
        delivery = await self.start_trip(coordinates=(42.4601, 59.6176))
        self.assertIsNone(delivery["delivery_address"])
        notice = self.sent_to(ADMIN)[-1]
        self.assertIn("100 м", notice["text"])
        self.assertNotIn("автомат белгиленбейди", notice["text"])
        map_url = notice["reply_markup"]["inline_keyboard"][1][0]["url"]
        self.assertEqual(parse_qs(urlsplit(map_url).query)["query"], ["42.4601000,59.6176000"])
        await self.live(latitude=42.4601, longitude=59.6176, accuracy=10)
        self.assertEqual(self.store.delivery(delivery["order_id"])["state"], "arrived")
        self.assertEqual(len(self.sent_to(CUSTOMER, "жетип келди!")), 1)


if __name__ == "__main__":
    unittest.main()
