import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot import REPORT, build_application
from config import Settings
from database import Store
from test_bot import FakeTelegram, TEST_TOKEN


class AppMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_role_keeps_only_complementary_commands(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"MINI_APP_URL":"https://example.org/app"}):
            path = Path(folder)/"orders.sqlite"
            store = Store(path)
            self.addCleanup(store.close)
            store.add_role(2,"courier")
            transport = FakeTelegram()
            app = build_application(Settings(TEST_TOKEN,1,path),store,request=transport)
            async with app:
                await app.post_init(app)
                menus = {p.get("scope",{}).get("chat_id"):{c["command"] for c in p["commands"]}
                         for method,p in transport.calls if method=="setMyCommands"}
                for menu in menus.values():
                    self.assertFalse(menu & {"buyurtma","holat","vaqt","buyurtmalar","mening_id","yetkazish"})
                self.assertTrue({"reklama","hisobot","kuryer_qoshish"} <= menus[1])
                self.assertTrue({"hisobot","yuk","marshrut","suhbat"} <= menus[2])
                self.assertTrue({"start","suhbat"} <= menus[None])
                service = app.bot_data["aral"]
                self.assertTrue(service.menu(3).remove_keyboard)
                self.assertEqual(service.menu(2).keyboard[0][0].text,REPORT)
                self.assertIn(("setChatMenuButton", {"menu_button":{"text":"Суў буйыртыў","type":"web_app",
                    "web_app":{"url":"https://example.org/app"}}}),transport.calls)
