"""Offline regression coverage for location alternatives and the admin directory."""

import unittest
from urllib.parse import parse_qs, urlsplit

from telegram import Update

import test_bot as harness
from bot import ADMIN_ORDERS, LOCATION, MANUAL_LOCATION, NEW_ORDER, STATUS, USERS

ADMIN = harness.ADMIN
CUSTOMER = harness.CUSTOMER
OTHER = harness.OTHER


class FeatureIntegrationTests(unittest.IsolatedAsyncioTestCase):
    # Reuse the real Update-dispatch harness without rediscovering its test cases.
    asyncSetUp = harness.BotIntegrationTests.asyncSetUp
    open_app = harness.BotIntegrationTests.open_app
    restart = harness.BotIntegrationTests.restart
    asyncTearDown = harness.BotIntegrationTests.asyncTearDown
    message = harness.BotIntegrationTests.message
    callback = harness.BotIntegrationTests.callback
    make_order = harness.BotIntegrationTests.make_order
    sent_to = harness.BotIntegrationTests.sent_to

    async def test_bottle_photos_show_after_liters_and_reuse_telegram_files(self):
        for uid in (CUSTOMER, OTHER):
            await self.message(uid, text="/buyurtma")
            await self.message(uid, text="42,59")
            await self.message(uid, text="901234567")
            await self.message(uid, text="20 litr")
            album = [args for method, args in self.transport.calls if method == "sendMediaGroup"][-1]
            self.assertEqual(album["chat_id"], uid)
            self.assertEqual([p["caption"] for p in album["media"]], ["1 · Тутқалы баклашка", "2 · Тутқасыз баклашка"])
            uploads = self.transport.album_uploads[-1]
            if uid == CUSTOMER:
                from bot import BOTTLE_PHOTOS
                self.assertEqual(len(uploads), 2)
                for item, (path, _) in zip(album["media"], BOTTLE_PHOTOS):
                    self.assertTrue(item["media"].startswith("attach://"))
                    name, payload, mime = uploads[item["media"].removeprefix("attach://")]
                    self.assertEqual((name, payload, mime), (path.name, path.read_bytes(), "image/png"))
            else:
                self.assertFalse(uploads)
                self.assertEqual([p["media"] for p in album["media"]], ["bottle-0", "bottle-1"])
            keyboard = self.sent_to(uid)[-1]["reply_markup"]["inline_keyboard"]
            self.assertEqual([row[0]["text"] for row in keyboard[:2]],
                             ["1-сүўрет · Тутқалы баклашка · 68 000 сум", "2-сүўрет · Тутқасыз баклашка · 48 000 сум"])
            data = keyboard[1][0]["callback_data"]
            await self.callback(data, user_id=uid, chat_id=uid)
            await self.callback(data, user_id=uid, chat_id=uid)
            self.assertEqual(self.store.latest(uid)["water_option"], "🫙 Тутқасыз баклашка менен")

    async def test_inline_bottle_choice_is_bound_to_current_private_order(self):
        for _ in range(2):
            await self.message(text="/buyurtma")
            await self.message(text="42,59")
            await self.message(text="901234567")
            await self.message(text="20 litr")
            buttons = self.sent_to(CUSTOMER)[-1]["reply_markup"]["inline_keyboard"]
            if _ == 0:
                old = buttons[0][0]["callback_data"]
        await self.callback(old, user_id=CUSTOMER, chat_id=CUSTOMER)
        first = buttons[0][0]["callback_data"]
        await self.callback(first, user_id=OTHER, chat_id=OTHER)
        self.assertIsNone(self.store.latest(CUSTOMER))
        await self.restart()
        await self.callback(first, user_id=CUSTOMER, chat_id=CUSTOMER)
        self.assertEqual(self.store.latest(CUSTOMER)["water_option"], "🫙 Тутқалы баклашка менен")

    async def test_liters_allow_decimal_and_invalid_input_does_not_submit(self):
        await self.message(text="/buyurtma")
        await self.message(text="42,59")
        await self.message(text="901234567")
        for invalid in ("0", "-2", "suv", "999999999"):
            await self.message(text=invalid)
            self.assertIsNone(self.store.draft(CUSTOMER)["liters"])
        await self.message(text="20,50 litr")
        await self.restart()
        await self.message(text="🫙 Tutqalı baklashka menen")
        self.assertEqual(self.store.latest(CUSTOMER)["liters"], "20.5")
        self.assertIn("20.5 литр", self.sent_to(ADMIN)[-1]["text"])

    async def test_prompt_for_staff_id_retry_and_cancel(self):
        await self.message(ADMIN, text="/kuryer_qoshish")
        self.assertIn("телефон", self.sent_to(ADMIN)[-1]["text"])
        await self.message(ADMIN, text="abc")
        await self.message(ADMIN, text=str(OTHER))
        self.assertTrue(self.store.has_role(OTHER, "courier"))
        await self.message(ADMIN, text="/admin_qoshish")
        await self.message(ADMIN, text="/bekor")
        await self.message(ADMIN, text=str(OTHER))
        self.assertFalse(self.store.has_role(OTHER, "admin"))
        await self.message(ADMIN, text="/admin_qoshish")
        await self.message(ADMIN, text=str(OTHER))
        self.assertTrue(self.store.has_role(OTHER, "admin"))

    async def test_phone_is_saved_immediately_and_reused_without_an_extra_step(self):
        await self.message(text="/buyurtma")
        await self.message(text="42,59")
        await self.message(contact={"user_id":CUSTOMER,"phone_number":"998901234567","first_name":"Test"})
        self.assertEqual(self.store.user(CUSTOMER)["phone"],"+998901234567")
        await self.message(text="/bekor")
        await self.restart()
        await self.message(text="/buyurtma")
        await self.message(location={"latitude":42.5,"longitude":59.2})
        self.assertIn("Неше литр",self.sent_to(CUSTOMER)[-1]["text"])
        await self.message(text="20 litr")
        await self.message(text="1")
        self.assertEqual(self.store.latest(CUSTOMER)["phone"],"+998901234567")
        await self.message(text="/buyurtma")
        await self.message(text="42,59")
        await self.message(text="+998991112233")
        self.assertEqual(self.store.user(CUSTOMER)["phone"],"+998991112233")
        self.assertEqual(self.store.latest(CUSTOMER)["phone"],"+998901234567")
        await self.message(OTHER,text="/buyurtma")
        await self.message(OTHER,text="42,59")
        self.assertIsNone(self.store.draft(OTHER)["checkout_phone"])

    async def test_cyrillic_checkout_and_previous_telegram_keyboard(self):
        await self.message(text="💧 Jańa buyırtpa")
        self.assertIn("Суўды қай жерге", self.sent_to(CUSTOMER)[-1]["text"])
        await self.message(location={"latitude":42.4,"longitude":59.6})
        await self.message(text="901234567")
        await self.message(text="20,5 литр")
        await self.message(text="🫙 Tutqasız baklashka menen")
        order = self.store.latest(CUSTOMER)
        self.assertEqual(order["liters"], "20.5")
        self.assertIn("Тутқасыз баклашка", self.sent_to(CUSTOMER)[-1]["text"])
        with self.store.db:
            self.store.db.execute("UPDATE orders SET water_option=? WHERE id=?",
                                  ("🫙 Tutqasız baklashka menen",order["id"]))
        await self.message(text="📋 Буйыртпамның жағдайы")
        self.assertIn("Тутқасыз баклашка", self.sent_to(CUSTOMER)[-1]["text"])

    async def test_weekly_reminder_sends_once_even_after_restart(self):
        from types import SimpleNamespace
        for uid in (ADMIN, CUSTOMER, OTHER):
            await self.message(uid, text="/mening_id")
        await self.service.weekly_reminders(SimpleNamespace(bot=self.app.bot))
        self.assertFalse(self.sent_to(CUSTOMER, "Суў керек пе"))
        self.store.track_user(user_id=OTHER,chat_id=OTHER,full_name="Aydana",username=None)
        with self.store.db:
            self.store.db.execute("UPDATE reminder_schedule SET next_week=1")
        await self.service.weekly_reminders(SimpleNamespace(bot=self.app.bot))
        await self.restart()
        await self.service.weekly_reminders(SimpleNamespace(bot=self.app.bot))
        self.assertIn("@client", self.sent_to(CUSTOMER,"Суў керек пе")[0]["text"])
        self.assertIn("Aydana", self.sent_to(OTHER,"Суў керек пе")[0]["text"])
        self.assertFalse(self.sent_to(ADMIN, "Суў керек пе"))
        for uid in (CUSTOMER, OTHER):
            self.assertEqual(len(self.sent_to(uid, "Суў керек пе")), 1)

    async def test_coordinates_complete_order_without_telegram_gps(self):
        await self.message(text="/start")
        await self.message(text="42.4601, 59.6176")
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "phone")
        await self.message(text="901234567")
        await self.message(text="20 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        order = self.store.latest(CUSTOMER)
        self.assertAlmostEqual(order["latitude"], 42.4601)
        self.assertAlmostEqual(order["longitude"], 59.6176)
        card = self.sent_to(ADMIN)[-1]
        map_link = card["reply_markup"]["inline_keyboard"][1][0]["url"]
        self.assertEqual(
            parse_qs(urlsplit(map_link).query)["query"],
            ["42.4601000,59.6176000"],
        )
        await harness.register(self)
        await harness.confirm(self,order["id"])
        self.assertEqual(self.store.order(order["id"])["status"], "accepted")
        self.assertEqual(len(self.sent_to(CUSTOMER, "Буйыртпаңыз қабыл етилди!")), 1)

    async def test_google_and_apple_target_links_advance_to_phone(self):
        links = (
            "https://www.google.com/maps/search/?api=1&query=42.4601%2C59.6176",
            "https://maps.apple.com/?ll=42.4601,59.6176&q=Delivery",
        )
        for link in links:
            with self.subTest(link=link):
                await self.message(text="/order")
                await self.message(text=link)
                draft = self.store.draft(CUSTOMER)
                self.assertEqual(draft["step"], "phone")
                self.assertAlmostEqual(draft["latitude"], 42.4601)
                self.assertAlmostEqual(draft["longitude"], 59.6176)

    async def test_telegram_venue_uses_venue_location(self):
        await self.message(text="/start")
        await self.message(venue={
            "location": {"latitude": 42.4601, "longitude": 59.6176},
            "title": "Delivery point", "address": "Nukus",
        })
        draft = self.store.draft(CUSTOMER)
        self.assertEqual(draft["step"], "phone")
        self.assertAlmostEqual(draft["latitude"], 42.4601)
        await self.message(text="901234567")
        await self.message(text="20 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        self.assertIsNotNone(self.store.latest(CUSTOMER))

    async def test_manual_button_explains_fallback_without_resetting_order(self):
        await self.message(text="/start")
        keyboard = self.sent_to(CUSTOMER)[-1]["reply_markup"]["keyboard"]
        labels = [button["text"] for row in keyboard for button in row]
        self.assertIn(MANUAL_LOCATION, labels)
        for button in (MANUAL_LOCATION, LOCATION):
            await self.message(text=button)
            self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
            self.assertIn("Google Maps", self.sent_to(CUSTOMER)[-1]["text"])
        await self.message(text="42.46,59.61")
        await self.message(text="901234567")
        await self.message(text="20 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        self.assertIsNotNone(self.store.latest(CUSTOMER))

    async def test_invalid_location_text_keeps_location_step(self):
        await self.message(text="/start")
        for text in ("95,59.61", "nan,59", "42,181", "+998901234567", "Nukus"):
            with self.subTest(text=text):
                await self.message(text=text)
                self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
                self.assertIsNone(self.store.latest(CUSTOMER))

    async def test_admin_start_exposes_management_without_customer_order_actions(self):
        await self.message(text="/help")
        await self.message(ADMIN, text="/start")
        response = self.sent_to(ADMIN)[-1]
        labels = [button["text"] for row in response["reply_markup"]["keyboard"] for button in row]
        self.assertIn(USERS, labels)
        self.assertIn(ADMIN_ORDERS, labels)
        self.assertIn("🚚 Жеткериўлер", labels)
        self.assertNotIn(NEW_ORDER, labels)
        self.assertNotIn(STATUS, labels)
        self.assertIn("/foydalanuvchilar", response["text"])
        self.assertIn(str(self.store.user_count()), response["text"])
        await self.message(ADMIN, text=USERS)
        self.assertIn(str(CUSTOMER), self.sent_to(ADMIN)[-1]["text"])

    async def test_promoted_courier_cannot_finish_or_start_checkout_and_has_report_command(self):
        await self.message(text="/order")
        await self.message(text="42,59")
        await self.message(text="901234567")
        await self.message(text="20 litr")
        buttons=self.sent_to(CUSTOMER)[-1]["reply_markup"]["inline_keyboard"]
        await self.message(ADMIN,text=f"/kuryer_qoshish {CUSTOMER}")
        await self.callback(buttons[0][0]["callback_data"],user_id=CUSTOMER,chat_id=CUSTOMER)
        for text in ("/buyurtma", NEW_ORDER, STATUS, "/vaqt", "1"):
            await self.message(text=text)
        await self.message(location={"latitude":42,"longitude":59})
        self.assertIsNone(self.store.draft(CUSTOMER))
        self.assertIsNone(self.store.latest(CUSTOMER))
        buttons=self.sent_to(CUSTOMER)[-1]["reply_markup"]["keyboard"]
        self.assertIn("📊 Есабат",[k["text"] for row in buttons for k in row])
        menus=[args for method,args in self.transport.calls if method=="setMyCommands" and
               args.get("scope",{}).get("chat_id")==CUSTOMER]
        labels={c["command"] for c in menus[-1]["commands"]}
        self.assertIn("hisobot",labels)
        self.assertFalse({"buyurtma","holat","vaqt"} & labels)

    async def test_admin_customer_commands_and_stale_buttons_return_admin_menu(self):
        for text in ("/order", "/status", NEW_ORDER, STATUS):
            with self.subTest(text=text):
                await self.message(ADMIN, text=text)
                self.assertIsNone(self.store.draft(ADMIN))
                self.assertIsNone(self.store.latest(ADMIN))
                labels = [button["text"]
                          for row in self.sent_to(ADMIN)[-1]["reply_markup"]["keyboard"]
                          for button in row]
                self.assertIn(USERS, labels)
                self.assertIn(ADMIN_ORDERS, labels)
                self.assertNotIn(NEW_ORDER, labels)
                self.assertNotIn(STATUS, labels)

    async def test_customer_retains_order_and_status_actions(self):
        await self.message(text="/order")
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
        await self.message(text="/cancel")
        labels = [button["text"]
                  for row in self.sent_to(CUSTOMER)[-1]["reply_markup"]["keyboard"]
                  for button in row]
        self.assertIn(NEW_ORDER, labels)
        self.assertIn(STATUS, labels)
        self.assertNotIn(USERS, labels)
        await self.message(text=NEW_ORDER)
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")
        await self.message(text="/status")
        self.assertIn("еле буйыртпа бермедиңиз", self.sent_to(CUSTOMER)[-1]["text"])

    async def test_admin_and_customer_command_menus_have_separate_scopes(self):
        await self.app.post_init(self.app)
        menus = [params for endpoint, params in self.transport.calls if endpoint == "setMyCommands"]
        public = next(params for params in menus if not params.get("scope"))
        admin = next(params for params in menus if params.get("scope", {}).get("chat_id") == ADMIN)
        public_commands = {item["command"] for item in public["commands"]}
        admin_commands = {item["command"] for item in admin["commands"]}
        self.assertTrue({"buyurtma", "holat", "bekor", "suhbat", "suhbatni_yopish"}.issubset(public_commands))
        self.assertTrue({"start", "foydalanuvchilar", "buyurtmalar", "yetkazish", "kuryer_qoshish", "admin_qoshish", "yordam"}
                        .issubset(admin_commands))
        self.assertFalse({"buyurtma", "holat", "bekor"} & admin_commands)

    async def test_unique_users_include_non_ordering_visitors_and_admin(self):
        await self.message(text="/help")
        await self.message(text="hello")
        await self.message(OTHER, text="/myid")
        await self.make_order()
        await self.make_order()
        await self.message(ADMIN, text="/users")
        self.assertEqual(self.store.user_count(), 3)
        customer = next(row for row in self.store.users_page() if row["user_id"] == CUSTOMER)
        self.assertEqual(customer["order_count"], 2)
        text = self.sent_to(ADMIN)[-1]["text"]
        self.assertIn(str(CUSTOMER), text)
        self.assertIn(str(OTHER), text)
        self.assertIn("+998901234567", text)
        self.assertIn("@client", text)
        self.assertIn("O &lt;test&gt;", text)
        self.assertNotIn("O <test>", text)

    async def test_user_directory_survives_restart(self):
        await self.make_order()
        first_seen = self.store.user(CUSTOMER)["first_seen"]
        await self.restart()
        await self.message(ADMIN, text="/users")
        self.assertEqual(self.store.user_count(), 2)
        self.assertEqual(self.store.user(CUSTOMER)["first_seen"], first_seen)
        self.assertIn("+998901234567", self.sent_to(ADMIN)[-1]["text"])

    async def test_latest_profile_replaces_name_and_removed_username(self):
        await self.message(text="/help")
        await self.message(text="/help", **{"from": {
            "id": CUSTOMER, "is_bot": False, "first_name": "New & Name",
        }})
        await self.message(ADMIN, text="/users")
        text = self.sent_to(ADMIN)[-1]["text"]
        self.assertIn("New &amp; Name", text)
        self.assertIsNone(self.store.user(CUSTOMER)["username"])
        self.assertEqual(self.store.user_count(), 2)

    async def test_non_admin_cannot_read_directory_or_click_pagination(self):
        await self.make_order()
        for command in ("/users", "/users 2", USERS):
            await self.message(OTHER, text=command)
            self.assertNotIn("+998901234567", self.sent_to(OTHER)[-1]["text"])
            self.assertEqual(self.sent_to(OTHER)[-1]["text"], "Бул буйрық тек админ ушын.")
        before_edits = len([p for name, p in self.transport.calls if name == "editMessageText"])
        await self.callback("users:1", user_id=OTHER)
        await self.callback("users:1", user_id=ADMIN, chat_id=OTHER)
        after_edits = len([p for name, p in self.transport.calls if name == "editMessageText"])
        self.assertEqual(after_edits, before_edits)
        answers = [p for name, p in self.transport.calls if name == "answerCallbackQuery"]
        self.assertTrue(answers[-1]["show_alert"])
        self.assertTrue(answers[-2]["show_alert"])

    async def test_private_chat_scope_prevents_user_details_in_groups(self):
        await self.make_order()
        before_count = self.store.user_count()
        await self.message(OTHER, text="/help", chat_id=-100, chat_type="group")
        await self.message(ADMIN, text="/users", chat_id=-100, chat_type="group")
        self.assertEqual(self.store.user_count(), before_count)
        self.assertEqual(self.sent_to(-100), [])

    async def test_edited_messages_and_bots_are_not_registered(self):
        self.counter += 1
        update = Update.de_json({
            "update_id": self.counter,
            "edited_message": {
                "message_id": 99, "date": 1700000000,
                "chat": {"id": OTHER, "type": "private"},
                "from": {"id": OTHER, "is_bot": False, "first_name": "Edited"},
                "text": "old edited message",
            },
        }, self.app.bot)
        await self.app.process_update(update)
        await self.message(OTHER, text="/help", **{"from": {
            "id": OTHER, "is_bot": True, "first_name": "Other bot",
        }})
        self.assertEqual(self.store.user_count(), 0)

    async def test_pagination_reaches_every_user_without_losing_counts(self):
        customer_ids = range(500001, 500019)
        for user_id in customer_ids:
            await self.message(user_id, text="/help", **{"from": {
                "id": user_id, "is_bot": False, "first_name": f"Visitor {user_id}",
            }})
        await self.message(ADMIN, text="/users")
        self.assertEqual(self.store.user_count(), 19)
        first = self.sent_to(ADMIN)[-1]
        self.assertLessEqual(first["text"].count("Visitor "), 8)
        callbacks = [button.get("callback_data")
                     for row in first["reply_markup"]["inline_keyboard"] for button in row]
        self.assertIn("users:2", callbacks)
        await self.callback("users:2")
        await self.callback("users:3")
        edits = [p for name, p in self.transport.calls if name == "editMessageText"]
        texts = [first["text"], edits[-2]["text"], edits[-1]["text"]]
        for user_id in customer_ids:
            self.assertEqual(sum(f"Visitor {user_id}" in text for text in texts), 1)
        await self.message(ADMIN, text="/users 2")
        for row in self.store.users_page(limit=8, offset=8):
            self.assertIn(str(row["user_id"]), self.sent_to(ADMIN)[-1]["text"])


if __name__ == "__main__":
    unittest.main()
