"""Exercise the chat-only ordering flow through Telegram update dispatch."""

import unittest

import test_bot as harness
from bot import ADDRESS, NEW_ORDER, STATUS

ADMIN, CUSTOMER = harness.ADMIN, harness.CUSTOMER


class ChatAddressTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = harness.BotIntegrationTests.asyncSetUp
    asyncTearDown = harness.BotIntegrationTests.asyncTearDown
    open_app = harness.BotIntegrationTests.open_app
    restart = harness.BotIntegrationTests.restart
    message = harness.BotIntegrationTests.message
    callback = harness.BotIntegrationTests.callback
    sent_to = harness.BotIntegrationTests.sent_to

    async def test_text_addresses_cannot_replace_pins_even_from_an_old_keyboard(self):
        await self.message(text="/order")
        keys = [key for row in self.sent_to(CUSTOMER)[-1]["reply_markup"]["keyboard"] for key in row]
        self.assertTrue(any(key.get("request_location") for key in keys))
        self.assertNotIn({"text": ADDRESS}, keys)
        await self.message(text=ADDRESS)
        # Simulate an unfinished address prompt from before the update.
        self.store.request_address(CUSTOMER)
        await self.restart()
        await self.message(text="Nókis, A. Dosnazarov kóshesi 12")
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
        self.assertIsNone(self.store.draft(CUSTOMER)["delivery_address"])

    async def test_invalid_address_keeps_prompt_and_native_pin_still_works(self):
        await self.message(text=ADDRESS)
        for invalid in ("X", "A" * 301, "+998901234567", "https://example.org/test"):
            await self.message(text=invalid)
            self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
        await self.message(location={"latitude": 0, "longitude": 0})
        await self.message(text="901234567")
        await self.message(text="19 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        order = self.store.latest(CUSTOMER)
        self.assertEqual((order["latitude"], order["longitude"]), (0, 0))
        self.assertIsNone(order["delivery_address"])

    async def test_stale_web_app_payload_does_not_replace_an_order_destination(self):
        stale = {"button_text": "🗺 Kartadan orındı tańlaw", "data": "{}"}
        await self.message(web_app_data=stale)
        self.assertIsNone(self.store.draft(CUSTOMER))
        await self.message(text="/order")
        await self.message(web_app_data=stale)
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
        await self.message(text=ADDRESS)
        await self.message(location={"latitude":42.46,"longitude":59.61})
        await self.message(web_app_data=stale)
        self.assertEqual(self.store.draft(CUSTOMER)["longitude"], 59.61)
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "phone")

    async def test_address_flow_respects_roles_and_setup_mode(self):
        await self.message(ADMIN, text=ADDRESS)
        self.assertIsNone(self.store.draft(ADMIN))
        labels = [key["text"] for row in self.sent_to(ADMIN)[-1]["reply_markup"]["keyboard"] for key in row]
        self.assertTrue({ADDRESS, NEW_ORDER, STATUS}.isdisjoint(labels))
        await self.message(text=ADDRESS)
        await self.restart(admin_id=0)
        await self.message(text="Nókis, A. Dosnazarov 12")
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
        self.assertIsNone(self.store.draft(CUSTOMER)["delivery_address"])

    async def test_cancel_discards_only_the_unsubmitted_address(self):
        await self.message(text=ADDRESS)
        await self.message(text="Nókis, 23-mektep")
        await self.message(text="/cancel")
        self.assertIsNone(self.store.draft(CUSTOMER))
        self.assertIsNone(self.store.latest(CUSTOMER))

