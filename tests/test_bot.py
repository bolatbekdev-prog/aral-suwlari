"""Offline integration tests using real PTB Update dispatch and a fake HTTP API."""

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from telegram import Update
from telegram.request import BaseRequest

from bot import build_application, normalize_phone
from config import Settings
from database import Store

ADMIN = 111111
CUSTOMER = 222222
OTHER = 333333
TEST_TOKEN = "123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


class FakeTelegram(BaseRequest):
    """A deterministic transport. No real Telegram requests are made."""

    def __init__(self):
        self.calls = []
        self.sent = []
        self.failures = []
        self.album_uploads = []
        self.next_message_id = 1000

    @property
    def read_timeout(self):
        return 5.0

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    def fail_once(self, chat_id, error_code, description, parameters=None):
        self.failures.append({
            "chat_id": chat_id, "error_code": error_code,
            "description": description, "parameters": parameters or {},
        })

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        params = request_data.parameters if request_data else {}
        self.calls.append((endpoint, params))
        if endpoint == "sendMessage":
            for index, failure in enumerate(self.failures):
                if params["chat_id"] == failure["chat_id"]:
                    self.failures.pop(index)
                    body = {"ok": False, **failure}
                    return failure["error_code"], json.dumps(body).encode()
        if endpoint == "getMe":
            result = {
                "id": 123456789, "is_bot": True, "first_name": "Aral suwları",
                "username": "AralSuwlariTestBot",
            }
        elif endpoint == "copyMessage":
            result = {"message_id": 1}
        elif endpoint == "sendDocument":
            self.last_document = next(iter(request_data.multipart_data.values()))[1]
            result = {"message_id": 1,"date":1700000000,"chat":{"id":params["chat_id"],"type":"private"}}
        elif endpoint == "sendMediaGroup":
            self.album_uploads.append(request_data.multipart_data)
            result = []
            for i, photo in enumerate(params["media"]):
                self.next_message_id += 1
                result.append({"message_id": self.next_message_id, "date": 1700000000,
                               "chat": {"id": params["chat_id"], "type": "private"},
                               "caption": photo["caption"], "photo": [{"width": 300, "height": 500,
                               "file_id": f"bottle-{i}", "file_unique_id": f"unique-{i}"}]})
        elif endpoint in ("sendMessage", "editMessageText"):
            self.next_message_id += 1
            result = {
                "message_id": params.get("message_id", self.next_message_id),
                "date": 1700000000,
                "chat": {"id": params["chat_id"], "type": "private"},
                "text": params.get("text", ""),
            }
            if endpoint == "sendMessage":
                self.sent.append(params)
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


async def courier_button(case, order_id, uid):
    await case.service.delivery.flush(case.app.bot)
    offer=case.store.db.execute("SELECT id FROM courier_offers WHERE order_id=? AND uid=?", (order_id,uid)).fetchone()
    case.assertIsNotNone(offer)
    return f"offer:take:{offer[0]}"


async def confirm(case, order_id, uid=OTHER):
    await case.callback(await courier_button(case,order_id,uid),user_id=uid,chat_id=uid)


async def register(case,uid=OTHER):
    case.store.add_role(uid,"courier")
    await case.message(uid,text="/mening_id")


class PhoneTests(unittest.TestCase):
    def test_uzbek_and_international_formats(self):
        for raw in ("90 123 45 67", "998901234567", "+998 (90) 123-45-67"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone(raw), "+998901234567")
        self.assertEqual(normalize_phone("+821012345678"), "+821012345678")

    def test_malformed_or_ambiguous_numbers(self):
        for raw in ("", "hello", "123", "+99890123456", "+9989012345678",
                    "90abc1234567", "++998901234567", "+00000000000", "1" * 50):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_phone(raw))


class BotIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "orders.sqlite3"
        self.transport = FakeTelegram()
        self.counter = 0
        self.errors = []
        await self.open_app()

    async def open_app(self, admin_id=ADMIN):
        self.store = Store(self.path)
        self.settings = Settings(TEST_TOKEN, admin_id, self.path)
        self.app = build_application(self.settings, self.store, request=self.transport)
        self.service = self.app.bot_data["aral"]

        async def record_error(update, context):
            self.errors.append(context.error)

        self.app.add_error_handler(record_error)
        await self.app.initialize()

    async def restart(self, admin_id=ADMIN):
        await self.app.shutdown()
        self.store.close()
        await self.open_app(admin_id)

    async def asyncTearDown(self):
        await self.app.shutdown()
        self.store.close()
        self.directory.cleanup()
        self.assertEqual(self.errors, [], "Unexpected handler exception")

    async def message(self, user_id=CUSTOMER, *, text=None, chat_id=None,
                      chat_type="private", message_id=None, **fields):
        self.counter += 1
        message = {
            "message_id": message_id or self.counter, "date": 1700000000,
            "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
            "from": {"id": user_id, "is_bot": False, "first_name": "O <test>", "username": "client"},
            **fields,
        }
        if text is not None:
            message["text"] = text
            if text.startswith("/"):
                message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        update = Update.de_json({"update_id": self.counter, "message": message}, self.app.bot)
        await self.app.process_update(update)

    async def callback(self, data, user_id=ADMIN, chat_id=ADMIN):
        self.counter += 1
        update = Update.de_json({
            "update_id": self.counter,
            "callback_query": {
                "id": f"query-{self.counter}", "chat_instance": "test-instance", "data": data,
                "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
                "message": {
                    "message_id": 1000, "date": 1700000000,
                    "chat": {"id": chat_id, "type": "private"}, "text": "Order card",
                },
            },
        }, self.app.bot)
        await self.app.process_update(update)

    async def make_order(self, user_id=CUSTOMER, phone_message_id=None):
        await self.message(user_id, text="/start" if user_id != ADMIN else "/order")
        await self.message(user_id, location={"latitude": 42.4601, "longitude": 59.6176})
        await self.message(user_id, text="+998 90 123 45 67", message_id=phone_message_id)
        await self.message(user_id, text="20 litr")
        await self.message(user_id, text="💧 Óz ıdısıma quyıp beriń")
        return self.store.latest(user_id)

    def sent_to(self, chat_id, contains=""):
        return [item for item in self.transport.sent
                if item["chat_id"] == chat_id and contains in item.get("text", "")]

    async def test_skip_and_timeout_rotate_offers_and_reject_stale_clicks(self):
        for uid in (700,800):
            await register(self,uid)
        order=await self.make_order()
        first=await courier_button(self,order["id"],700)
        await self.callback(first,user_id=800,chat_id=800)
        self.assertEqual(self.store.order(order["id"])["status"],"pending")
        await self.callback(first.replace(":take:",":skip:"),user_id=700,chat_id=700)
        second=await courier_button(self,order["id"],800)
        self.assertNotEqual(first,second)
        with self.store.db:
            self.store.db.execute("UPDATE courier_offers SET expires=0")
            self.store.db.execute("UPDATE offer_cooldowns SET until=0")
        await self.restart()
        latest=await courier_button(self,order["id"],700)
        await self.callback(first,user_id=700,chat_id=700)
        self.assertIsNone(self.store.delivery(order["id"]))
        await self.callback(latest,user_id=700,chat_id=700)
        self.assertEqual(self.store.delivery(order["id"])["courier_id"],700)

    async def test_language_selection_opens_app_and_survives_restart(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"MINI_APP_URL":"https://example.org/app"}):
            await self.restart()
            await self.message(text="/start")
            choices=self.sent_to(CUSTOMER)[-1]["reply_markup"]["inline_keyboard"][0]
            self.assertEqual([c["text"] for c in choices],["Қарақалпақша","Русский"])
            await self.callback("lang:ru",CUSTOMER,CUSTOMER)
            _,edited=next(c for c in reversed(self.transport.calls) if c[0]=="editMessageText")
            self.assertEqual(edited["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],"https://example.org/app?lang=ru")
            await self.message(text="/buyurtma")
            launch=self.sent_to(CUSTOMER)[-1]
            self.assertEqual(launch["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],"https://example.org/app?lang=ru")
            await self.restart()
            await self.message(text="/start")
            self.assertIn("Откройте",self.sent_to(CUSTOMER)[-1]["text"])
            await self.message(text="/til")
            await self.callback("lang:kaa",CUSTOMER,CUSTOMER)
            self.assertEqual(self.store.user(CUSTOMER)["language"],"kaa")
            for language,description in (("ru","Язык"),("kaa","Тил")):
                await self.callback("lang:"+language,CUSTOMER,CUSTOMER)
                menu=next(p for method,p in reversed(self.transport.calls) if method=="setChatMenuButton")
                self.assertTrue(menu["menu_button"]["web_app"]["url"].endswith("lang="+language))
                scope=next(p for method,p in reversed(self.transport.calls) if method=="setMyCommands")
                self.assertEqual(next(c["description"] for c in scope["commands"] if c["command"]=="til"),description)
                await self.message(text="/til")
                self.assertEqual(self.sent_to(CUSTOMER)[-1]["text"],"Выберите язык" if language=="ru" else "Тилди таңлаң")

    async def test_card_checkout_verification_and_report(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from payments import CARD_DETAILS
        await self.message(text="/start")
        await self.message(location={"latitude":42,"longitude":59})
        await self.message(text="+998901234567")
        await self.message(text="20.5")
        mid=self.store.draft(CUSTOMER)["phone_message_id"]
        await self.callback(f"method:{CUSTOMER}:{mid}:card", CUSTOMER,CUSTOMER)
        await self.callback(f"bottle:{CUSTOMER}:{mid}:1", CUSTOMER,CUSTOMER)
        order=self.store.latest(CUSTOMER)
        self.assertEqual(order["payment_method"],"card")
        self.assertTrue(any(CARD_DETAILS in m["text"] for m in self.sent_to(CUSTOMER)))
        await register(self)
        self.store.add_role(778899,"courier")
        self.store.track_user(user_id=778899,chat_id=778899,full_name="Second courier",username=None)
        await confirm(self,order["id"])
        await self.service.delivery.flush(self.app.bot)
        self.assertTrue(any(f"#{order['id']}" in m["text"] and ("принял заказ" in m["text"] or "алды" in m["text"]) for m in self.sent_to(ADMIN)), self.sent_to(ADMIN))
        self.assertTrue(any(f"#{order['id']}" in m["text"] and ("алды" in m["text"] or "принял заказ" in m["text"]) for m in self.sent_to(778899)), self.sent_to(778899))
        await self.message(message_id=902,caption=f"#{order['id']}",photo=[{"file_id":"photo","file_unique_id":"unique","width":20,"height":20}])
        receipt=next(p for m,p in reversed(self.transport.calls) if m=="copyMessage")
        self.assertEqual(receipt["chat_id"],ADMIN)
        courier_receipt=next(p for m,p in reversed(self.transport.calls) if m=="copyMessage" and p["chat_id"]==OTHER)
        verify=courier_receipt["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        await self.callback(verify,CUSTOMER,CUSTOMER)
        self.assertIsNone(self.store.order(order["id"])["payment_verified_by"])
        await self.callback(verify,778899,778899)
        self.assertIsNone(self.store.order(order["id"])["payment_verified_by"])
        await self.callback(verify)
        self.assertEqual(self.store.order(order["id"])["payment_verified_by"],ADMIN)
        await self.message(ADMIN,text="/hisobot kun")
        book=load_workbook(BytesIO(self.transport.last_document))
        pending=book["Тастыйықлаў күтилип атыр"]
        self.assertEqual((pending["F2"].value,pending["G2"].value),("Пластик карта","Тастыйықланды"))

    async def test_assigned_courier_can_verify_card_receipt_and_admin_is_notified(self):
        await register(self)
        from time import time
        now=time()
        self.store.track_user(user_id=CUSTOMER,chat_id=CUSTOMER,full_name="Customer",username=None)
        with self.store.db:
            cur=self.store.db.execute("""INSERT INTO orders(user_id,chat_id,full_name,phone,created_at,source_message_id,
                water_option,liters,payment_method,slot,status,accepted_at,accepted_by)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",(CUSTOMER,CUSTOMER,"Customer","+998901234567",now,765432,
                "💧 Өз ыдысыма қуйып бериң","20","card","now","accepted",now,ADMIN))
            oid=cur.lastrowid
            self.store.assign_delivery(oid,OTHER,connect_chat=True)
            self.store.save_price(oid,20,0)
            self.store.db.execute("INSERT INTO payment_receipts VALUES(?,?)",(oid,903))
        callback=f"bank:{oid}:903"
        await self.callback(callback,user_id=OTHER,chat_id=OTHER)
        self.assertEqual(self.store.order(oid)["payment_verified_by"],OTHER)
        self.assertTrue(any(f"#{oid}" in m["text"] and ("подтвердил оплату" in m["text"] or "тастыйықлады" in m["text"]) for m in self.sent_to(ADMIN)))

    async def test_ad_requires_admin_preview_and_confirmation(self):
        from types import SimpleNamespace
        await self.message(text="/reklama")
        self.assertFalse(self.app.user_data[CUSTOMER].get("ad"))
        await self.message(ADMIN,text="/reklama")
        await self.callback("ad:users")
        await self.message(ADMIN,text="Реклама")
        buttons=self.sent_to(ADMIN)[-1]["reply_markup"]["inline_keyboard"]
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM ads").fetchone()[0],0)
        await self.callback(buttons[0][0]["callback_data"])
        await self.service.ads.send_due(SimpleNamespace(bot=self.app.bot))
        await self.service.ads.send_due(SimpleNamespace(bot=self.app.bot))
        self.assertEqual([p["chat_id"] for m,p in self.transport.calls if m=="copyMessage"],[CUSTOMER])

    async def test_ad_group_member_and_channel_post_permission(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from telegram.ext import ExtBot
        await self.message(ADMIN,text="/reklama")
        await self.callback("ad:chats")
        group=SimpleNamespace(id=-1001,type="supergroup")
        channel=SimpleNamespace(id=-1002,type="channel")
        with patch.object(ExtBot,"get_chat",new=AsyncMock(side_effect=[channel,group,channel])), patch.object(
                ExtBot,"get_chat_member",new=AsyncMock(side_effect=[
                    SimpleNamespace(status="administrator",can_post_messages=False),
                    SimpleNamespace(status="member"),SimpleNamespace(status="administrator",can_post_messages=True)])):
            await self.message(ADMIN,text="-1002")
            self.assertEqual(self.app.user_data[ADMIN]["ad"]["step"],"targets")
            await self.message(ADMIN,text="-1001 -1002")
        self.assertEqual(self.app.user_data[ADMIN]["ad"]["targets"],[-1002,-1001])

    async def test_report_picker_produces_excel_for_each_period(self):
        from io import BytesIO
        from openpyxl import load_workbook
        await register(self)
        await self.message(OTHER,text="/hisobot")
        keyboard=self.sent_to(OTHER)[-1]["reply_markup"]["inline_keyboard"]
        for row in keyboard:
            for button in row:
                await self.callback(button["callback_data"],user_id=OTHER,chat_id=OTHER)
                book=load_workbook(BytesIO(self.transport.last_document),read_only=True)
                self.assertIn("Улыўма",book.sheetnames)
        documents=[params for method,params in self.transport.calls if method=="sendDocument"]
        self.assertEqual(len(documents),6)
        self.assertTrue(all(p["chat_id"]==OTHER for p in documents))
        await self.callback("report:oy:current",user_id=CUSTOMER,chat_id=CUSTOMER)
        self.assertEqual(sum(m=="sendDocument" for m,_ in self.transport.calls),6)

    async def test_complete_order_maps_phone_and_acceptance(self):
        order = await self.make_order()
        self.assertEqual(order["status"], "pending")
        self.assertIsNone(self.store.draft(CUSTOMER))
        card = self.sent_to(ADMIN)[0]
        self.assertIn("+998901234567", card["text"])
        self.assertIn("O &lt;test&gt;", card["text"])
        rows = card["reply_markup"]["inline_keyboard"]
        params = parse_qs(urlsplit(rows[1][0]["url"]).query)
        self.assertEqual(params, {"api": ["1"], "query": ["42.4601000,59.6176000"]})
        self.assertFalse(any(b.get("callback_data","").startswith("accept:") for row in rows for b in row))
        self.assertEqual(len(self.sent_to(CUSTOMER, "сақланды")), 2)  # location + order
        await self.callback(f"accept:{order['id']}")
        self.assertEqual(self.store.order(order["id"])["status"],"pending")
        await register(self)
        await confirm(self,order["id"])
        self.assertEqual(self.store.order(order["id"])["accepted_by"], OTHER)
        self.assertEqual(len(self.sent_to(CUSTOMER,"Буйыртпаңыз қабыл етилди!")),1)

    async def test_duplicate_click_and_duplicate_phone_do_not_duplicate_order_or_notice(self):
        order = await self.make_order(phone_message_id=80)
        await self.message(text="+998901234567", message_id=80)
        self.assertEqual(self.store.pending_count(), 1)
        await register(self)
        button=await courier_button(self,order["id"],OTHER)
        for _ in range(2):
            await self.callback(button,user_id=OTHER,chat_id=OTHER)
        self.assertEqual(len(self.sent_to(CUSTOMER, "Буйыртпаңыз қабыл етилди!")), 1)

    async def test_admin_authorization_and_chat_scope(self):
        order = await self.make_order()
        await self.callback(f"accept:{order['id']}", user_id=OTHER)
        await self.callback(f"accept:{order['id']}", user_id=ADMIN, chat_id=OTHER)
        await self.message(OTHER, text=f"/orders {order['id']}")
        self.assertEqual(self.store.order(order["id"])["status"], "pending")
        self.assertEqual(self.sent_to(OTHER)[-1]["text"], "Бул буйрық тек админ ушын.")
        self.assertEqual(len(self.sent_to(CUSTOMER, "Буйыртпаңыз қабыл етилди!")), 0)

    async def test_location_is_required_before_phone(self):
        await self.message(text="/start")
        await self.message(text="+998901234567")
        self.assertEqual(self.store.pending_count(), 0)
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")

    async def test_foreign_contact_rejected_own_contact_accepted(self):
        await self.message(text="/start")
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        await self.message(contact={"phone_number": "998901234567", "first_name": "Other", "user_id": OTHER})
        self.assertEqual(self.store.pending_count(), 0)
        await self.message(contact={"phone_number": "998901234567", "first_name": "O", "user_id": CUSTOMER})
        await self.message(text="20 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        self.assertEqual(self.store.latest(CUSTOMER)["phone"], "+998901234567")

    async def test_invalid_input_preserves_phone_step(self):
        await self.message(text="/start")
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        await self.message(text="not-a-number")
        self.assertIsNone(self.store.latest(CUSTOMER))
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "phone")
        await self.message(text="901234567")
        await self.message(text="20 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        self.assertEqual(self.store.latest(CUSTOMER)["phone"], "+998901234567")

    async def test_invalid_location_is_not_saved(self):
        await self.message(text="/start")
        await self.message(location={"latitude": 95.0, "longitude": 59.61})
        self.assertEqual(self.store.draft(CUSTOMER)["step"], "location")

    async def test_restart_during_draft_and_before_acceptance(self):
        await self.message(text="/start")
        await self.message(location={"latitude": 42.46, "longitude": 59.61})
        await self.restart()
        await self.message(text="901234567")
        await self.message(text="20 litr")
        await self.message(text="💧 Óz ıdısıma quyıp beriń")
        order_id = self.store.latest(CUSTOMER)["id"]
        await self.restart()
        await register(self)
        await confirm(self,order_id)
        self.assertEqual(self.store.order(order_id)["status"], "accepted")
        self.assertEqual(len(self.sent_to(CUSTOMER, "Буйыртпаңыз қабыл етилди!")), 1)

    async def test_acceptance_survives_outage_and_is_retried(self):
        order = await self.make_order()
        await register(self)
        self.transport.fail_once(CUSTOMER, 500, "Internal Server Error")
        await confirm(self,order["id"])
        self.assertEqual(self.store.order(order["id"])["status"], "accepted")
        self.assertEqual(self.store.notification_status(order["id"], "customer_accepted"), "pending")
        self.assertEqual(len(self.sent_to(CUSTOMER, "Буйыртпаңыз қабыл етилди!")), 0)
        await self.restart()
        await self.message(text="/status")  # Makes this user's failed delivery eligible again.
        await self.service.deliver(self.app.bot)
        self.assertEqual(self.store.notification_status(order["id"], "customer_accepted"), "sent")
        self.assertEqual(len(self.sent_to(CUSTOMER, "Рахмет!")), 1)

    async def test_blocked_customer_and_resume(self):
        order = await self.make_order()
        await register(self)
        self.transport.fail_once(CUSTOMER, 403, "Forbidden: bot was blocked by the user")
        await confirm(self,order["id"])
        self.assertEqual(self.store.notification_status(order["id"], "customer_accepted"), "blocked")
        self.assertIn("Телефон арқалы байланысың",self.service.admin_order_text(self.store.order(order["id"])))
        await self.message(text="/status")
        await self.service.deliver(self.app.bot)
        self.assertEqual(self.store.notification_status(order["id"], "customer_accepted"), "sent")

    async def test_admin_delivery_failure_recovers_on_admin_start(self):
        self.transport.fail_once(ADMIN, 403, "Forbidden: bot was blocked by the user")
        order = await self.make_order()
        self.assertEqual(order["status"], "pending")
        self.assertEqual(self.store.notification_status(order["id"], "admin_order"), "blocked")
        self.assertEqual(len(self.sent_to(CUSTOMER, "Бот жеткериўшини таңлайды")), 1)
        await self.message(ADMIN, text="/start")
        self.assertEqual(self.store.notification_status(order["id"], "admin_order"), "sent")

    async def test_rate_limit_defers_notification_without_losing_order(self):
        self.transport.fail_once(ADMIN, 429, "Too Many Requests", {"retry_after": 20})
        order = await self.make_order()
        self.assertIsNotNone(order)
        self.assertEqual(self.store.notification_status(order["id"], "admin_order"), "pending")
        row = self.store.db.execute("SELECT attempts, next_attempt FROM outbox WHERE kind='admin_order'").fetchone()
        self.assertEqual(row["attempts"], 1)
        self.assertGreater(row["next_attempt"], order["created_at"] + 20)

    async def test_cancel_only_clears_unsubmitted_draft(self):
        order = await self.make_order()
        await self.message(text="/order")
        await self.message(text="/cancel")
        self.assertIsNone(self.store.draft(CUSTOMER))
        self.assertEqual(self.store.order(order["id"])["status"], "pending")

    async def test_admin_list_view_and_lookup(self):
        order = await self.make_order()
        await self.message(ADMIN, text="/orders")
        last = self.sent_to(ADMIN)[-1]
        self.assertEqual(last["reply_markup"]["inline_keyboard"][0][0]["callback_data"], f"view:{order['id']}")
        await self.callback(f"view:{order['id']}")
        await self.message(ADMIN, text=f"/orders {order['id']}")
        self.assertIn("+998901234567", self.sent_to(ADMIN)[-1]["text"])

    async def test_groups_are_ignored_and_status_is_private_to_owner(self):
        await self.message(text="/start", chat_id=-100, chat_type="group")
        self.assertIsNone(self.store.draft(CUSTOMER))
        await self.make_order()
        await self.message(OTHER, text="/status")
        self.assertIn("еле буйыртпа бермедиңиз", self.sent_to(OTHER)[-1]["text"])

    async def test_unknown_and_stale_callbacks(self):
        await self.callback("accept:999")
        await self.callback("accept:bad")
        self.assertEqual(self.store.pending_count(), 0)

    async def test_setup_mode_exposes_own_id_without_accepting_orders(self):
        await self.restart(admin_id=0)
        await self.message(text="/start")
        self.assertIsNone(self.store.draft(CUSTOMER))
        await self.message(text="/myid")
        self.assertIn(str(CUSTOMER), self.sent_to(CUSTOMER)[-1]["text"])

    async def test_replayed_submission_cannot_create_another_order_after_new_draft(self):
        order = await self.make_order(phone_message_id=80)
        await self.message(text="/order")
        await self.message(location={"latitude": 41.0, "longitude": 60.0})
        await self.message(text="901234567", message_id=80)
        self.assertEqual(self.store.pending_count(), 1)
        self.assertEqual(self.store.latest(CUSTOMER)["id"], order["id"])


if __name__ == "__main__":
    unittest.main()
