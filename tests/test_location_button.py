"""Native Telegram location requests and delivery-point recovery, without an API call."""

import unittest

import test_bot as harness
from bot import LOCATION, location_keyboard

CUSTOMER = harness.CUSTOMER


class LocationButtonTests(unittest.TestCase):
    def test_native_button_serializes_as_a_location_request(self):
        buttons = [button for row in location_keyboard().to_dict()["keyboard"] for button in row]
        request_buttons = [button for button in buttons if button.get("request_location")]
        self.assertEqual(len(request_buttons), 1)
        self.assertEqual(request_buttons[0]["text"], LOCATION)
        self.assertIs(request_buttons[0]["request_location"], True)
        self.assertNotIn("request_contact", request_buttons[0])
        self.assertNotIn("web_app", request_buttons[0])


class NativeLocationIntegrationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = harness.BotIntegrationTests.asyncSetUp
    open_app = harness.BotIntegrationTests.open_app
    restart = harness.BotIntegrationTests.restart
    asyncTearDown = harness.BotIntegrationTests.asyncTearDown
    message = harness.BotIntegrationTests.message
    make_order = harness.BotIntegrationTests.make_order
    sent_to = harness.BotIntegrationTests.sent_to

    async def test_sent_keyboard_requests_native_location_and_received_point_advances(self):
        await self.message(text="/order")
        markup = self.sent_to(CUSTOMER)[-1]["reply_markup"]
        buttons = [button for row in markup["keyboard"] for button in row]
        self.assertTrue(any(button.get("request_location") is True for button in buttons))
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        draft = self.store.draft(CUSTOMER)
        self.assertEqual(draft["step"], "phone")
        self.assertEqual((draft["latitude"], draft["longitude"]), (42.46, 59.61))
        buttons = [button for row in self.sent_to(CUSTOMER)[-1]["reply_markup"]["keyboard"]
                   for button in row]
        self.assertTrue(any(button.get("request_contact") is True for button in buttons))

    async def test_native_location_without_start_starts_phone_step(self):
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        draft = self.store.draft(CUSTOMER)
        self.assertIsNotNone(draft)
        self.assertEqual(draft["step"], "phone")
        await self.message(text="901234567")
        await self.message(text="19 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        self.assertEqual(self.store.latest(CUSTOMER)["phone"], "+998901234567")

    async def test_native_location_after_cancel_is_not_discarded(self):
        await self.message(text="/order")
        await self.message(text="/cancel")
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        draft = self.store.draft(CUSTOMER)
        self.assertIsNotNone(draft)
        self.assertEqual(draft["step"], "phone")

    async def test_native_location_after_submission_starts_distinct_draft(self):
        order = await self.make_order()
        await self.message(location={"latitude": 42.5, "longitude": 59.7})
        draft = self.store.draft(CUSTOMER)
        self.assertIsNotNone(draft)
        self.assertEqual(draft["step"], "phone")
        self.assertEqual((draft["latitude"], draft["longitude"]), (42.5, 59.7))
        saved = self.store.order(order["id"])
        self.assertEqual((saved["latitude"], saved["longitude"]), (42.4601, 59.6176))
        self.assertEqual(self.store.pending_count(), 1)

    async def test_setup_mode_and_group_locations_cannot_start_order(self):
        await self.message(chat_id=-100, chat_type="group",
                           location={"latitude": 42.46, "longitude": 59.61})
        self.assertIsNone(self.store.draft(CUSTOMER))
        await self.restart(admin_id=0)
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        self.assertIsNone(self.store.draft(CUSTOMER))
        self.assertIsNone(self.store.latest(CUSTOMER))


if __name__ == "__main__":
    unittest.main()
