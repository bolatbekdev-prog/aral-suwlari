"""Delivery tracking and explicitly selected, private order conversations."""

import asyncio
import logging
import math
import re
import time
from datetime import timedelta
from urllib.parse import urlencode

from config import mini_app_url
from payments import payment_text, verification_buttons
from routing import water_label, distance_meters, WINDOWS, in_window
from locations import yandex_url

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

LOG = logging.getLogger("aral_suwlari.delivery")
ARRIVAL_RADIUS_METERS = 100
LOCATION_FRESH_SECONDS = 120
MAX_ARRIVAL_ACCURACY = 100
CHAT_GRACE_SECONDS = 3600
LIVE_HELP = (
    "📍 Телефонда Telegram: 📎 → Location → Share live location / "
    "Транслировать геопозицию. Ўақытты таңлап, усы ботқа жибериң.\n"
    "Әпиўайы «Локациямды жибериў» түймеси тек бир орынды жибереди; "
    "жүрисиңизди көрсетиў ушын жанлы локация керек."
)


def _seconds(value):
    return value.total_seconds() if isinstance(value, timedelta) else float(value or 0)


def _private(update):
    user, chat = update.effective_user, update.effective_chat
    return bool(user and not user.is_bot and chat and chat.type == "private" and chat.id == user.id)


def _chat_open(delivery):
    return delivery["state"] != "arrived" or delivery["arrived_at"] >= time.time() - CHAT_GRACE_SECONDS


def _has_target_coordinates(delivery):
    return delivery["target_latitude"] is not None and delivery["target_longitude"] is not None


class DeliveryService:
    def __init__(self, settings, store, send_courier_card):
        self.app_url = mini_app_url()
        self.settings = settings
        self.store = store
        self.send_courier_card = send_courier_card
        self.flush_lock = asyncio.Lock()
        self.map_retry_at = {}

    def is_admin(self, user_id):
        return bool(self.settings.admin_id and
                    (user_id == self.settings.admin_id or self.store.has_role(user_id, "admin")))

    def courier_choices(self, dispatcher=None):
        ids = self.store.staff_ids("courier")
        choices = []
        for uid in ids:
            user = self.store.user(uid)
            name = user["full_name"][:50] if user else str(uid)
            state = "🔴 Бәнт" if self.store.active_delivery(uid) else "🟢 Бос"
            if not user:
                state = "⚪ Ботқа кирмеген"
            choices.append((uid, f"{state} · {name} ({uid})"))
        return choices

    @staticmethod
    def chat_keyboard(order_id):
        return InlineKeyboardMarkup([[InlineKeyboardButton(
            f"💬 Буйыртпа #{order_id} бойынша жазыў", callback_data=f"chat:{order_id}"
        )]])

    def trip_keyboard(self, delivery):
        order_id = delivery["order_id"]
        rows = []
        if _has_target_coordinates(delivery):
            query = f"{delivery['target_latitude']:.7f},{delivery['target_longitude']:.7f}"
        else:
            query = delivery["delivery_address"]
        maps = []
        if not self.app_url and _has_target_coordinates(delivery):
            rows.append([InlineKeyboardButton("📍 Telegram картасы", callback_data=f"point:{order_id}")])
        if query:
            url = "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": query})
            if len(url) <= 2048:
                maps.append(InlineKeyboardButton("Google Maps", url=url))
        yandex = yandex_url(delivery["target_latitude"], delivery["target_longitude"], delivery["delivery_address"])
        if yandex:
            maps.append(InlineKeyboardButton("Yandex Maps", url=yandex))
        if maps:
            rows.append(maps)
        if _chat_open(delivery):
            rows.append([InlineKeyboardButton("📞 Nomer", callback_data=f"nomer:{order_id}")])
        if not self.app_url and delivery["state"] != "arrived":
            rows.append([InlineKeyboardButton("✅ Жетип келдим", callback_data=f"darrive:{order_id}")])
        rows.extend(verification_buttons(delivery,order_id))
        return InlineKeyboardMarkup(rows)

    def order_buttons(self, order, viewer):
        if self.store.cancelled(order["id"]):
            return []
        delivery = self.store.delivery(order["id"])
        if delivery is None:
            if self.is_admin(viewer) and self.store.staff_ids("courier"):
                return [[InlineKeyboardButton("🚚 Жеткериўши бириктириў", callback_data=f"couriers:{order['id']}")]]
            return []
        if viewer != delivery["courier_id"]:
            return []
        rows = []
        if _chat_open(delivery):
            rows.append([InlineKeyboardButton("📞 Nomer", callback_data=f"nomer:{order['id']}")])
        if not self.app_url and delivery["state"] != "arrived":
            rows.append([InlineKeyboardButton("✅ Жетип келдим", callback_data=f"darrive:{order['id']}")])
        return rows

    def status_text(self, order_id):
        if self.store.cancelled(order_id):
            return "Буйыртпа бийкар етилди."
        delivery = self.store.delivery(order_id)
        if delivery is None:
            return ""
        if delivery["state"] == "arrived":
            return "✅ Жеткериў жетип келди."
        if delivery["tracking_stopped"] or (delivery["live_until"] and delivery["live_until"] <= time.time()):
            return "🚚 Жеткериў даўам етпекте. ⚠️ Жанлы локация тоқтаған; жаңа жанлы локация күтилмекте."
        if delivery["updated_at"] is None:
            return "🚚 Жеткериў басланды. Жеткериўшиниң жанлы локациясы күтилмекте."
        if time.time() - delivery["updated_at"] > LOCATION_FRESH_SECONDS:
            return "🚚 Жеткериў даўам етпекте. ⚠️ Локация 2 минуттан бери жаңаланбаған."
        return "🚚 Жеткериў жолда. 📍 Жанлы локация жаңаланып тур."

    async def load(self,update,context):
        uid=update.effective_user.id
        if not self.store.has_role(uid,"courier"):
            return
        value = context.args[0] if len(context.args)==1 else ""
        if not re.fullmatch(r"[1-9][0-9]{0,2}",value) or int(value)>700:
            await update.message.reply_text("Машинаңызда неше литр бар? Мысалы: /yuk 650 (1–700 литр).")
            return
        if not self.store.refill(uid,int(value)*1000):
            await update.message.reply_text("Бул муғдар бириктирилген буйыртпаларға жетпейди.")
            return
        await update.message.reply_text(f"🚚 {value} литр. Маршруттағы клиентлер жүрисиңизди көреди. "
                                        "Маршрутты баслаў ушын жанлы локация жибериң.\n"+LIVE_HELP)
        await self.flush(context.bot)

    def route_text(self,uid):
        rows = self.store.route(uid)
        if not rows:
            return "🚚 Ҳәзир маршрут бос."
        lines=["🚚 Маршрут · жақын мәнзилден баслаң"]
        for i,r in enumerate(rows,1):
            lines.append(f"{i}. #{r['id']} · {r['full_name'][:32]} · {r['liters'] or '?'} литр")
        return "\n".join(lines)

    async def route_command(self, update, context):
        uid = update.effective_user.id
        if self.store.has_role(uid, "courier"):
            await update.effective_message.reply_text(self.route_text(uid)[:4000])

    async def deliveries(self, update, context):
        if not _private(update):
            return
        user_id = update.effective_user.id
        self.store.revive_delivery_events(user_id)
        if self.store.has_role(user_id,"courier") and self.store.route(user_id):
            route = self.store.route(user_id)
            await update.effective_message.reply_text(self.route_text(user_id)[:4000],
                    reply_markup=self.trip_keyboard(self.store.delivery(route[0]["id"])))
        rows = self.store.deliveries_for(user_id, admin=self.is_admin(user_id))
        ready = self.store.ready_delivery_orders() if self.is_admin(user_id) else []
        ready = [order for order in ready if order["user_id"] != user_id]
        if not rows and not ready:
            await update.effective_message.reply_text("🚚 Ҳәзир жеткериўлер жоқ.")
        else:
            lines = ["🚚 Жеткериўлер (соңғы 20):"]
            buttons = []
            for delivery in rows:
                order_id = delivery["order_id"]
                lines.append(f"\n#{order_id} · {self.status_text(order_id)}")
                if user_id in (delivery["courier_id"], delivery["customer_id"]) and _chat_open(delivery):
                    buttons.append([InlineKeyboardButton(f"💬 #{order_id} — жазыў", callback_data=f"chat:{order_id}")])
                if (user_id == delivery["courier_id"] and delivery["state"]=="arrived" and
                        not self.store.db.execute("SELECT 1 FROM handoffs WHERE order_id=?",(order_id,)).fetchone()):
                    buttons.append([InlineKeyboardButton(f"✅ #{order_id} — суўды тапсырдым",callback_data=f"hand:{order_id}")])
                if user_id == delivery["courier_id"] and delivery["state"] != "arrived":
                    buttons.append([InlineKeyboardButton(f"✅ #{order_id} — жетип келдим", callback_data=f"darrive:{order_id}")])
            for order in ready:
                lines.append(f"\n#{order['id']} · Бос жеткериўши күтилмекте.")

            await update.effective_message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons) if buttons else None)
        await self.flush(context.bot)

    async def _start_chat(self, update, order_id):
        user_id = update.effective_user.id
        trip = self.store.delivery(order_id)
        if self.store.draft(user_id) and (not trip or trip["courier_id"] != user_id):
            await update.effective_message.reply_text(
                "Алдын жаңа буйыртпаны тамамлаң ямаса /bekor жибериң. "
                "Кейин сәўбет ушын /suhbat БУЙИРТПА_НОМЕРИ жибериң."
            )
            return
        if not self.store.start_chat(user_id, order_id):
            await update.effective_message.reply_text("Бул буйыртпа бойынша сәўбет ашылмады ямаса ўақыты питкен.")
            return
        await update.effective_message.reply_text(
            f"💬 Буйыртпа #{order_id} бойынша сәўбет ашылды.\n"
            "Енди жазған хабарларыңыз екинши тәрепке бот арқалы жибериледи. "
            "Текст, сүўрет, видео, даўыс ҳәм файл жибериўге болады.\n"
            "Шығыў: /suhbatni_yopish. Жеткериўден кейин сәўбет 1 саат ашық болады.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                "🚪 Сәўбеттен шығыў", callback_data=f"endchat:{order_id}"
            )]]),
        )

    async def chat(self, update, context):
        if not _private(update):
            return
        args = context.args or []
        if args:
            if len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,11}", args[0]):
                await update.effective_message.reply_text("Мысалы: /suhbat 15")
                return
            await self._start_chat(update, int(args[0]))
            return
        rows = [d for d in self.store.deliveries_for(update.effective_user.id) if _chat_open(d)]
        if len(rows) == 1:
            await self._start_chat(update, rows[0]["order_id"])
        elif rows:
            self.store.stop_chat(update.effective_user.id)
            await update.effective_message.reply_text(
                "Қайсы буйыртпа бойынша жазбақшысыз?",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                    f"💬 Буйыртпа #{d['order_id']}", callback_data=f"chat:{d['order_id']}"
                )] for d in rows]),
            )
        else:
            await update.effective_message.reply_text("Сәўбет ушын ашық жеткериў жоқ. /deliveries")

    async def endchat(self, update, context):
        if not _private(update):
            return
        self.store.stop_chat(update.effective_user.id)
        await update.effective_message.reply_text("🚪 Сәўбет жабылды. Хабарлар екинши тәрепке жиберилмейди.")

    def _cancelled_text(self, oid):
        cancelled = self.store.cancelled(oid)
        if not cancelled:
            return None
        reason = (cancelled["reason"] or "").strip()
        return f"❌ Буйыртпа #{oid} бийкар етилген." + (f"\nСебеби: {reason}" if reason else "")

    async def callback(self, update, context):
        query = update.callback_query
        data = query.data or ""
        if data.startswith('nomer:'):
            raw = data[6:]
            uid = query.from_user.id
            if not (_private(update) and raw.isdigit() and self.store.has_role(uid, "courier")):
                await query.answer("Бул түйме сизге тийисли емес.", show_alert=True)
                return True
            from telephony import get_proxy_call_info
            info = get_proxy_call_info(int(raw), uid)
            if info["configured"]:
                await query.answer(f"📞 Анонимный номер:\n{info['proxy_number']}", show_alert=True)
            else:
                await query.answer("Виртуал телефон провайдери қосылмаған. Админнен сораң.", show_alert=True)
            return True
        if data.startswith('claim:'):
            raw=data[6:]
            if raw.isdigit():
                notice = self._cancelled_text(int(raw))
                if notice:
                    await query.answer(notice[:200], show_alert=True)
                    try:
                        await query.edit_message_text(notice)
                    except TelegramError:
                        pass
                    return True
            ok=bool(_private(update) and raw.isdigit() and self.store.claim_order(int(raw),query.from_user.id))
            await query.answer('Буйыртпа қабыл етилди.' if ok else 'Буйыртпа алынған ямаса сиз ҳәзир бәнтсиз.',show_alert=True)
            if ok:
                await self.flush(context.bot)
                await self.courier_bulletins(context.bot)
            return True
        if data.startswith('skip:'):
            raw = data[5:]
            uid = query.from_user.id
            if not (_private(update) and raw.isdigit() and self.store.has_role(uid, "courier")):
                await query.answer("Бул түйме сизге тийисли емес.", show_alert=True)
                return True
            oid = int(raw)
            notice = self._cancelled_text(oid)
            if notice:
                await query.answer(notice[:200], show_alert=True)
                try:
                    await query.edit_message_text(notice)
                except TelegramError:
                    pass
                return True
            with self.store.db:
                self.store.db.execute("DELETE FROM courier_offers WHERE order_id=? AND uid=?", (oid, uid))
                self.store.db.execute("INSERT OR REPLACE INTO offer_cooldowns VALUES(?,?,?)", (oid, uid, time.time() + 300))
            await query.answer("Буйыртпа өткизип жиберилди.")
            try:
                await query.edit_message_text(f"#{oid} · Өткизип жиберилди.")
            except TelegramError:
                pass
            return True
        if data.startswith("offer:"):
            match=re.fullmatch(r"offer:(take|skip):([1-9][0-9]{0,17})",data)
            uid=query.from_user.id
            offer=self.store.db.execute("SELECT * FROM courier_offers WHERE id=? AND uid=? AND expires>?",
                        (int(match[2]),uid,time.time())).fetchone() if match and _private(update) else None
            if not offer or not self.store.has_role(uid,"courier"):
                await query.answer("Усыныс ескирген ямаса сизге тийисли емес.",show_alert=True)
                return True
            notice = self._cancelled_text(offer["order_id"])
            if notice:
                self.store.dismiss_offer(offer)
                await query.answer(notice[:200], show_alert=True)
                try:
                    await query.edit_message_text(notice)
                except TelegramError:
                    pass
                return True
            taken=match[1]=="take" and self.store.confirm_offer(offer)
            if not taken:
                self.store.dismiss_offer(offer)
            label="✅ Қабыл етилди." if taken else "Усыныс жабылды."
            await query.answer(label)
            try:
                await query.edit_message_text(f"#{offer['order_id']} · {label}")
            except TelegramError:
                pass
            return True
        if data.startswith("hand:"):
            number=data[5:]
            trip=self.store.delivery(int(number)) if re.fullmatch(r"[1-9][0-9]{0,11}",number) else None
            if not (_private(update) and trip and not self.store.cancelled(trip["order_id"]) and trip["courier_id"]==query.from_user.id and trip["state"]=="arrived"):
                await query.answer("Бул буйыртпа сизге тийисли емес.",show_alert=True)
                return True
            if trip["payment_method"]=="card" and not trip["payment_verified_by"]:
                await query.answer("Төлемди админ тастыйықлаўы керек.",show_alert=True)
                return True
            with self.store.db:
                self.store.db.execute("INSERT OR IGNORE INTO handoffs VALUES(?,?)",(trip["order_id"],time.time()))
            await query.answer("Тапсырылғаны сақланды.")
            await query.edit_message_reply_markup(reply_markup=self.chat_keyboard(trip["order_id"]))
            return True
        if data.startswith("couriers:"):
            raw = data[9:]
            uid = query.from_user.id
            if not (_private(update) and self.is_admin(uid) and re.fullmatch(r"[1-9][0-9]{0,11}", raw)):
                await query.answer("Бул түйме тек админ ушын.", show_alert=True)
                return True
            oid = int(raw)
            notice = self._cancelled_text(oid)
            if notice:
                await query.answer(notice[:200], show_alert=True)
                try:
                    await query.edit_message_text(notice)
                except TelegramError:
                    pass
                return True
            order = self.store.order(oid)
            if not order or self.store.delivery(oid):
                await query.answer("Буйыртпа алынған ямаса бийкар етилген.", show_alert=True)
                return True
            couriers = [cid for cid in self.store.staff_ids("courier") if cid != order["user_id"]]
            if not couriers:
                await query.answer("Жеткериўшилер жоқ.", show_alert=True)
                return True
            rows = []
            for cid in couriers:
                user = self.store.user(cid)
                label = (user["full_name"] if user and user["full_name"] else str(cid))[:40]
                rows.append([InlineKeyboardButton(f"🚚 {label}", callback_data=f"assign:{oid}:{cid}")])
            await query.answer()
            await query.message.reply_text(f"#{oid} · Жеткериўшини таңлаң:", reply_markup=InlineKeyboardMarkup(rows))
            return True
        if data.startswith("assign:"):
            match = re.fullmatch(r"assign:([1-9][0-9]{0,11}):([1-9][0-9]{0,17})", data)
            uid = query.from_user.id
            if not (_private(update) and self.is_admin(uid) and match):
                await query.answer("Бул түйме тек админ ушын.", show_alert=True)
                return True
            oid, cid = int(match[1]), int(match[2])
            notice = self._cancelled_text(oid)
            if notice:
                await query.answer(notice[:200], show_alert=True)
                try:
                    await query.edit_message_text(notice)
                except TelegramError:
                    pass
                return True
            ok = self.store.admin_assign_order(oid, cid, uid)
            if not ok:
                await query.answer("Жеткериўши ҳәзир бәнт ямаса буйыртпа бириктирилген.", show_alert=True)
                return True
            courier = self.store.user(cid)
            cname = courier["full_name"] if courier and courier["full_name"] else str(cid)
            await query.answer(f"#{oid} · {cname} бириктирилди.")
            await self.flush(context.bot)
            await self.courier_bulletins(context.bot)
            return True
        if data.startswith("dstart:"):
            await query.answer("Бос жеткериўшини бот өзи белгилейди.", show_alert=True)
            return True
        if data.startswith("live:"):
            raw = data.removeprefix("live:")
            trip = self.store.delivery(int(raw)) if re.fullmatch(r"[1-9][0-9]{0,11}", raw) else None
            if not (_private(update) and trip and trip["customer_id"] == query.from_user.id):
                await query.answer("Бул жеткериў сизге тийисли емес.", show_alert=True)
                return True
            status = self.status_text(trip["order_id"])
            active = (trip["state"] != "arrived" and not trip["tracking_stopped"]
                      and (trip["live_until"] or 0) > time.time()
                      and (trip["map_expires_at"] or 0) > time.time())
            if not active or not trip["customer_map_message_id"]:
                await query.answer(status, show_alert=True)
                return True
            await query.answer()
            try:
                await context.bot.send_message(trip["customer_chat_id"], status + "\nЖоқарыдағы картаға басың.",
                                               reply_to_message_id=trip["customer_map_message_id"],
                                               allow_sending_without_reply=False)
            except BadRequest as error:
                if "not found" not in str(error).lower():
                    raise
                self.store.clear_customer_map(trip["order_id"])
                await self.flush(context.bot)
                await update.effective_message.reply_text(self.status_text(trip["order_id"]))
            return True
        if data.startswith("point:"):
            raw = data.removeprefix("point:")
            order = self.store.order(int(raw)) if re.fullmatch(r"[1-9][0-9]{0,11}", raw) else None
            trip = self.store.delivery(order["id"]) if order else None
            uid = query.from_user.id
            offered = order and not trip and self.store.has_role(uid,'courier') and self.store.db.execute("""
                SELECT 1 FROM active_orders o WHERE o.id=? AND o.user_id!=?
                AND NOT EXISTS(SELECT 1 FROM order_nominees WHERE order_id=o.id AND courier!=?)
                AND (EXISTS(SELECT 1 FROM courier_bulletins WHERE order_id=o.id AND recipient_id=? AND kind='new')
                    OR EXISTS(SELECT 1 FROM courier_offers WHERE order_id=o.id AND uid=? AND expires>?))
                """,(order["id"],uid,uid,uid,uid,time.time())).fetchone()
            if not (_private(update) and order and order["latitude"] is not None and
                    (self.is_admin(uid) or uid == order["user_id"] or offered or (trip and uid == trip["courier_id"]))):
                await query.answer("Бул мәнзил сизге тийисли емес.", show_alert=True)
                return True
            await query.answer()
            await update.effective_message.reply_location(order["latitude"], order["longitude"])
            return True
        if not re.match(r"^(dstart|darrive|dconfirm|dcancel|chat|endchat):", data):
            return False
        if not _private(update):
            await query.answer("Бул түйме тек өзиңиздиң жеке чатыңызда ислейди.", show_alert=True)
            return True
        match = re.fullmatch(r"(dstart|darrive|dconfirm|dcancel|chat|endchat):([1-9][0-9]{0,11})", data)
        if not match:
            await query.answer("Түйме қәте.", show_alert=True)
            return True
        action, number = match.groups()
        order_id, user_id = int(number), query.from_user.id
        if action == "chat":
            await query.answer()
            await self._start_chat(update, order_id)
            return True
        if action == "endchat":
            selected = self.store.chat_order(user_id)
            if selected and selected["order_id"] == order_id:
                self.store.stop_chat(user_id)
            await query.answer("Сәўбет жабылды.")
            return True
        delivery = self.store.delivery(order_id)
        if not delivery or delivery["courier_id"] != user_id or delivery["state"] == "arrived":
            await query.answer("Бул жеткериў белсенди емес.", show_alert=True)
            return True
        if action == "darrive":
            await query.answer()
            await update.effective_message.reply_text(
                f"Буйыртпа #{order_id} орнына жетип келдиңиз бе? "
                "Тастыйықласаңыз, пайдаланыўшыға хабар жибериледи ҳәм жанлы карта тоқтайды.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ Аўа, жетип келдим", callback_data=f"dconfirm:{order_id}")],
                    [InlineKeyboardButton("❌ Бийкар етиў", callback_data=f"dcancel:{order_id}")],
                ]),
            )
        elif action == "dcancel":
            await query.answer("Жеткериў даўам етпекте.")
        elif action == "dconfirm":
            if not self.present_for_arrival(self.store.order(order_id)):
                await query.answer("Клиенттиң мәнзилдеги жанлы локациясы күтилмекте.", show_alert=True)
                return True
            self.store.mark_arrived(order_id, user_id)
            await query.answer("Жетип келгени сақланды.")
            await self.flush(context.bot)
        return True

    async def shared_location(self, update, context):
        m=update.effective_message
        uid=update.effective_user.id
        loc=m.location
        db=self.store.db
        load=db.execute("SELECT * FROM loads WHERE uid=?",(uid,)).fetchone() if self.store.has_role(uid,"courier") else None
        slots=db.execute("""SELECT o.* FROM orders o LEFT JOIN deliveries d ON o.id=d.order_id
            WHERE o.user_id=? AND o.slot IN ('afternoon','evening','home') AND
            (d.state IS NULL OR d.state!='arrived')""",(uid,)).fetchall()
        if not load and not slots:
            return False
        if m.forward_origin or m.api_kwargs.get("forward_date"):
            return True
        now=time.time()
        observed=(m.edit_date or m.date).timestamp()
        until=m.date.timestamp()+_seconds(loc.live_period)
        if not -30<=now-observed<=LOCATION_FRESH_SECONDS:
            return True
        if not loc.live_period and not update.edited_message:
            if self.store.draft(uid):
                return False
            await m.reply_text("Ҳәзирги орынды тексериў ушын жанлы локация керек.\n"+LIVE_HELP)
            return True
        if load:
            if (load["source"] or 0)>m.message_id or (load["seq"] or -1)>=update.update_id:
                return True
            if load["source"]==m.message_id and (load["expiry"] or 0)<=(load["observed"] or 0):
                return True
            if update.edited_message and load["source"]!=m.message_id:
                return True
            if loc.horizontal_accuracy is not None and not 0<=loc.horizontal_accuracy<=1500:
                return True
            with db:
                db.execute("UPDATE loads SET lat=?,lon=?,accuracy=?,observed=?,expiry=?,source=?,seq=? WHERE uid=?",
                    (loc.latitude,loc.longitude,loc.horizontal_accuracy,observed,until,m.message_id,update.update_id,uid))
            self.store.dispatch_waiting()
            stops=self.store.route(uid)
            for r in stops:
                if until<=now:
                    self.store.stop_tracking(r["id"],update.update_id)
                    continue
                self.store.record_location(r["id"],uid,latitude=loc.latitude,longitude=loc.longitude,
                    accuracy=loc.horizontal_accuracy,updated_at=observed,source_message_id=m.message_id,
                    live_until=until,update_id=update.update_id)
            if stops and until>now and loc.horizontal_accuracy is not None and loc.horizontal_accuracy<=100:
                r=stops[0]
                if r["latitude"] is not None and distance_meters(loc.latitude,loc.longitude,r["latitude"],r["longitude"])<=100 and self.present_for_arrival(r):
                    self.store.mark_arrived(r["id"],uid)
            if update.message:
                await m.reply_text(self.route_text(uid)[:4000])
        else:
            for r in slots:
                if m.date.timestamp()<int(r["created_at"]) or r["latitude"] is None:
                    continue
                near=(loc.horizontal_accuracy is not None and 0<=loc.horizontal_accuracy<=100
                      and distance_meters(loc.latitude,loc.longitude,r["latitude"],r["longitude"])+loc.horizontal_accuracy<=100)
                with db:
                    db.execute("""INSERT INTO presence VALUES(?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET
                        observed=excluded.observed,expiry=excluded.expiry,source=excluded.source,seq=excluded.seq
                        WHERE excluded.seq>presence.seq AND excluded.source>=presence.source""",
                        (r["id"],observed,until if near else 0,m.message_id,update.update_id))
                trip=self.store.delivery(r["id"])
                if (trip and self.present_for_arrival(r) and not trip["tracking_stopped"]
                        and (trip["updated_at"] or 0)>=now-LOCATION_FRESH_SECONDS and (trip["live_until"] or 0)>now
                        and trip["accuracy"] is not None and trip["accuracy"]<=MAX_ARRIVAL_ACCURACY
                        and distance_meters(trip["latitude"],trip["longitude"],r["latitude"],r["longitude"])<=ARRIVAL_RADIUS_METERS):
                    self.store.mark_arrived(r["id"],trip["courier_id"])
            if update.message:
                await m.reply_text("Жанлы локация қабыл етилди. Белгиленген ўақытта мәнзилде болсаңыз, жеткериўши белгиленеди.")
        await self.flush(context.bot)
        return True

    def present_for_arrival(self, order):
        if order["slot"] in (None,"now"):
            return True
        now=time.time()
        return in_window(order["slot"],now) and bool(self.store.db.execute(
            "SELECT 1 FROM presence WHERE order_id=? AND observed>=? AND expiry>?",
            (order["id"],now-120,now)).fetchone())

    async def _location(self, update, context):
        message = update.effective_message
        if not _private(update) or not message.location:
            return False
        if await self.shared_location(update,context):
            return True
        delivery = self.store.active_delivery(update.effective_user.id)
        if delivery is None:
            return self.is_admin(update.effective_user.id) and bool(update.edited_message or message.location.live_period)
        if message.forward_origin or message.api_kwargs.get("forward_date"):
            if update.message:
                await message.reply_text("Өзиңиздиң жанлы локацияңызды усы ботқа жибериң.\n" + LIVE_HELP)
            return True
        source_id = delivery["source_message_id"]
        if update.edited_message and source_id != message.message_id:
            return True
        # A live message from an earlier trip must never track the next customer.
        if message.date.timestamp() < math.floor(delivery["assigned_at"]):
            return True
        location, now = message.location, time.time()
        period = _seconds(location.live_period)
        live_until = message.date.timestamp() + period
        if period <= 0 or live_until <= now:
            if source_id == message.message_id:
                for stop in self.store.route(update.effective_user.id):
                    self.store.stop_tracking(stop["id"], update.update_id)
                await self.flush(context.bot)
            elif update.message:
                await message.reply_text("Бул әпиўайы локация; жанлы локацияны қосың.\n" + LIVE_HELP)
            return True
        updated_at = (message.edit_date or message.date).timestamp()
        if not (-30 <= now - updated_at <= LOCATION_FRESH_SECONDS):
            return True
        accuracy = location.horizontal_accuracy
        if accuracy is not None and (not math.isfinite(accuracy) or not 0 <= accuracy <= 1500):
            return True
        uid = update.effective_user.id
        stops = self.store.route(uid)
        any_recorded = False
        for stop in stops:
            recorded = self.store.record_location(
                stop["id"], uid,
                latitude=location.latitude, longitude=location.longitude, accuracy=accuracy,
                updated_at=updated_at, source_message_id=message.message_id,
                live_until=live_until, update_id=update.update_id,
            )
            if not recorded:
                continue
            any_recorded = True
            stop_delivery = self.store.delivery(stop["id"])
            if (stop_delivery and _has_target_coordinates(stop_delivery)
                    and self.present_for_arrival(self.store.order(stop["id"]))
                    and accuracy is not None and accuracy <= MAX_ARRIVAL_ACCURACY
                    and distance_meters(location.latitude, location.longitude,
                                        stop_delivery["target_latitude"], stop_delivery["target_longitude"]) <= ARRIVAL_RADIUS_METERS):
                self.store.mark_arrived(stop["id"], uid)
        if not any_recorded:
            return True
        if update.message:
            ids = ", ".join(f"#{s['id']}" for s in stops)
            await message.reply_text(
                f"📍 Буйыртпа {ids}: жанлы локация қабыл етилди. "
                "Ол буйыртпа берген пайдаланыўшыларға автомат көрсетиледи.",
                reply_markup=self.trip_keyboard(self.store.delivery(delivery["order_id"])),
            )
        await self.flush(context.bot)
        return True

    async def edited_location(self, update, context):
        await self._location(update, context)

    async def receive(self, update, context):
        if not _private(update) or not update.message:
            return False
        if await self._location(update, context):
            return True
        user_id, message = update.effective_user.id, update.message
        if message.text and message.text.startswith("/"):
            return False
        delivery = self.store.chat_order(user_id)
        if not delivery or (self.store.draft(user_id) and delivery["courier_id"] != user_id):
            return False
        if message.contact or message.location or message.venue:
            await message.reply_text("Сәўбетте текст, сүўрет, видео ямаса даўыс жибериң. Шығыў: /suhbatni_yopish.")
            return True
        media = any((message.photo, message.video, message.audio, message.voice,
                     message.document, message.sticker, message.video_note, message.animation))
        if not message.text and not media:
            await message.reply_text("Бул хабар түри сәўбетте қолланылмайды. Текст ямаса медиа жибериң.")
            return True
        order_id = delivery["order_id"]
        if not self.store.claim_relay(user_id, message.message_id, order_id):
            return True
        admin_sender = user_id == delivery["courier_id"]
        target = delivery["customer_chat_id"] if admin_sender else delivery["courier_id"]
        role = ("Дүкан ийеси" if self.is_admin(user_id) else "Жеткериўши") if admin_sender else "Пайдаланыўшы"
        prefix = f"💬 Буйыртпа #{order_id} · {role}\n\n"
        try:
            if message.text:
                for start in range(0, len(message.text), 3500):
                    await context.bot.send_message(
                        target, prefix + message.text[start:start + 3500],
                        reply_markup=self.chat_keyboard(order_id), disable_web_page_preview=True,
                    )
            else:
                await context.bot.send_message(target, prefix + "📎 Медиа хабар:", reply_markup=self.chat_keyboard(order_id))
                await context.bot.copy_message(target, message.chat_id, message.message_id)
            self.store.finish_relay(user_id, message.message_id)
        except TelegramError as exc:
            self.store.finish_relay(user_id, message.message_id, error=True)
            LOG.warning("Chat relay failed: %s", type(exc).__name__)
            await message.reply_text(
                f"⚠️ #{order_id}: хабар жеткерилгенин тастыйықлай алмадық. "
                "Кейин қайта жазың ямаса телефон арқалы байланысың."
            )
        return True

    async def _send_event(self, bot, event, delivery):
        order_id, kind = delivery["order_id"], event["kind"]
        if kind == "assigned_courier":
            receipt=self.store.db.execute("SELECT message_id FROM payment_receipts WHERE order_id=?",(order_id,)).fetchone()
            if receipt and delivery["payment_method"]=="card" and not delivery["payment_verified_by"]:
                receipt_button=InlineKeyboardMarkup([[InlineKeyboardButton(
                    "Төлемди тастыйықлаў",callback_data=f"bank:{order_id}:{receipt['message_id']}")]])
                try:
                    await bot.copy_message(delivery["courier_id"],delivery["customer_chat_id"],receipt["message_id"],
                        caption=f"Click · #{order_id} · чек тастыйықлаў ушын көриң",reply_markup=receipt_button)
                except TelegramError:
                    LOG.warning("Receipt delivery to assigned courier failed for order %s",order_id)
        if kind == "assigned_customer":
            courier_phone = f"\n📱 {delivery['courier_phone']}" if delivery["courier_phone"] else ""
            text = (f"🚚 Буйыртпа #{order_id}: жеткериў басланды!\n"
                    f"Жеткериўши: {delivery['courier_name'] or delivery['courier_id']}.{courier_phone}\n"
                    "Жеткериўши жанлы локация жиберсе, оның жүриси усы чатта картада көринеди.")
            keyboard = self.chat_keyboard(order_id)
        elif kind == "assigned_courier":
            address = f"📍 Мәнзил: {delivery['delivery_address']}\n" if delivery["delivery_address"] else ""
            if _has_target_coordinates(delivery):
                arrival_help = (
                    "100 м ишинде анық GPS пенен жетип келгени автомат белгиленеди; "
                    "ямаса «Жетип келдим» түймесин қолланың."
                )
            else:
                arrival_help = (
                    "Мәнзил текст пенен берилген, жетип келиў автомат белгиленбейди. "
                    "Жетип келгенде «Жетип келдим» түймесин басып тастыйықлаң."
                )
            if self.app_url:
                arrival_help = "Жетип келгенде Mini App-та белгилең."
            text = (f"🚚 Буйыртпа #{order_id}: жеткериў басланды.\n"
                    f"👤 {delivery['customer_name']}\n📱 Nomer\n"
                    + (f"{delivery['liters']} литр\n" if delivery["liters"] else "")
                    + (water_label(delivery["water_option"]) + "\n" if delivery["water_option"] else "")
                    + "Төлем: " + payment_text(delivery) + "\n" + address + "\n" + LIVE_HELP
                    + "\n\n" + arrival_help)
            keyboard = self.trip_keyboard(delivery)
        elif kind == "arrived_customer":
            text = (f"✅ Жеткериў буйыртпа #{order_id} орнына жетип келди!\n"
                    "Жеткериўши менен байланысың. Жанлы карта тоқтатылды. "
                    "Сәўбет және 1 саат ашық.")
            keyboard = self.chat_keyboard(order_id)
        else:
            text = (f"✅ Буйыртпа #{order_id}: жетип келгени сақланды, пайдаланыўшыға хабар нәўбетке қойылды.\n"
                    "Telegram-да жанлы локация бөлистириўди де тоқтатың. "
                    "Кейинги жеткериўди /yetkazish арқалы баслаўға болады.")
            keyboard = self.chat_keyboard(order_id)
        slot=self.store.order(order_id)["slot"]
        if kind.startswith("assigned_") and slot not in (None,"now"):
            text += "\n📍 Клиент мәнзилде. " + WINDOWS[slot]
        if kind=="assigned_courier":
            text += "\n" + self.route_text(delivery["courier_id"])[:1800] + ("\n/yuk — машинадағы суў · /marshrut — бағдар" if self.app_url else "\n/yuk — машинадағы суў · /yetkazish — маршрут")
        if kind=="arrived_courier":
            text = f"📍 #{order_id} мәнзилине жетип келдиңиз. Суўды берген соң тастыйықлаң.\n" + self.route_text(delivery["courier_id"])[:2000]
            keyboard = self.chat_keyboard(order_id) if self.app_url else InlineKeyboardMarkup([[InlineKeyboardButton("✅ Суўды тапсырдым",callback_data=f"hand:{order_id}")],
                                            *verification_buttons(delivery,order_id), *self.chat_keyboard(order_id).inline_keyboard])
        if kind.startswith("assigned_"):
            selected = self.store.chat_order(event["recipient_id"])
            if selected and selected["order_id"] == order_id and kind == "assigned_customer" and not self.store.draft(event["recipient_id"]):
                text += f"\n💬 #{order_id} сәўбети ашық. Усы чатқа жазың. Шығыў: /suhbatni_yopish."
        recipient = self.store.user(event["recipient_id"])
        if recipient and recipient["language"] == "ru" and kind.endswith("_customer"):
            if kind == "assigned_customer":
                courier_phone = f"\n📱 {delivery['courier_phone']}" if delivery["courier_phone"] else ""
                text = f"🚚 Заказ №{order_id} в пути. Курьер: {delivery['courier_name'] or delivery['courier_id']}.{courier_phone}\nЕго геопозиция появится в чате, когда он начнёт трансляцию."
            else:
                text = f"✅ Курьер прибыл по заказу №{order_id}. Чат с ним доступен ещё один час."
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Написать курьеру", callback_data=f"chat:{order_id}")]])
        await bot.send_message(event["recipient_id"], text, reply_markup=keyboard, disable_web_page_preview=True)

    async def _sync_map(self, bot, delivery):
        order_id, now = delivery["order_id"], time.time()
        stopped = (delivery["state"] == "arrived" or delivery["tracking_stopped"]
                   or delivery["live_until"] is None or delivery["live_until"] <= now)
        if stopped:
            self.store.stop_tracking(order_id)
        message_id = delivery["customer_map_message_id"]
        map_expired = delivery["map_expires_at"] is not None and delivery["map_expires_at"] <= now
        if message_id and (stopped or map_expired):
            if not map_expired:
                try:
                    await bot.stop_message_live_location(delivery["customer_chat_id"], message_id)
                except BadRequest as exc:
                    if not any(phrase in str(exc).lower() for phrase in (
                        "message is not modified", "message can't be edited", "message to edit not found", "live location"
                    )):
                        raise
            self.store.clear_customer_map(order_id)
            message_id = None
        if stopped:
            return
        if message_id:
            try:
                await bot.edit_message_live_location(
                    latitude=delivery["latitude"], longitude=delivery["longitude"],
                    chat_id=delivery["customer_chat_id"], message_id=message_id,
                    horizontal_accuracy=delivery["accuracy"], reply_markup=self.chat_keyboard(order_id),
                )
            except BadRequest as exc:
                reason = str(exc).lower()
                if "message to edit not found" in reason or "message can't be edited" in reason:
                    self.store.clear_customer_map(order_id)
                    message_id = None
                elif "message is not modified" not in reason:
                    raise
            if message_id:
                self.store.mark_location_synced(order_id, delivery["last_update_id"])
                return
        if delivery["updated_at"] is not None and now - delivery["updated_at"] <= LOCATION_FRESH_SECONDS:
            # Telegram requires at least 60 seconds for a new live message.
            remaining = int(delivery["live_until"] - now)
            if remaining <= 0:
                return
            period = max(60, min(86400, remaining))
            message = await bot.send_location(
                delivery["customer_chat_id"], delivery["latitude"], delivery["longitude"],
                live_period=period, horizontal_accuracy=delivery["accuracy"],
                reply_markup=self.chat_keyboard(order_id),
            )
            self.store.set_customer_map(order_id, message.message_id, now + period, delivery["last_update_id"])

    async def route_notices(self,bot):
        now=time.time()
        db=self.store.db
        # Only fresh, accurate presence inside the selected window is actionable.
        rows=db.execute("""SELECT o.*,n.sent,n.retry FROM presence p JOIN orders o ON o.id=p.order_id
            LEFT JOIN ready_messages n ON n.order_id=o.id LEFT JOIN deliveries d ON d.order_id=o.id
            WHERE p.expiry>? AND p.observed>=? AND COALESCE(n.sent,0)=0 AND COALESCE(n.retry,0)<=?
            AND (d.state IS NULL OR d.state!='arrived')""",(now,now-120,now)).fetchall()
        for row in rows:
            if not in_window(row["slot"],now):
                continue
            sent=0
            try:
                await bot.send_message(row["chat_id"],f"📍 #{row['id']} · Мәнзилде екениңиз жанлы локация арқалы тастыйықланды.")
                sent=1
            except TelegramError:
                pass
            with db:
                db.execute("INSERT OR REPLACE INTO ready_messages VALUES(?,?,?)",(row["id"],now+60,sent))
        for uid in self.store.staff_ids("courier"):
            if not db.execute("SELECT 1 FROM loads WHERE uid=?",(uid,)).fetchone():
                continue
            route=self.store.route(uid)
            sequence=",".join(str(r["id"]) for r in route)
            state=db.execute("SELECT * FROM route_messages WHERE uid=?",(uid,)).fetchone()
            if state and (state["sequence"]==sequence or state["retry"]>now):
                continue
            if route:
                try:
                    await bot.send_message(uid,self.route_text(uid)[:3500]+f"\n📍 Биринши мәнзил: #{route[0]['id']}",
                                reply_markup=self.trip_keyboard(self.store.delivery(route[0]["id"])))
                except TelegramError:
                    with db:
                        db.execute("INSERT INTO route_messages VALUES(?,NULL,?) ON CONFLICT(uid) DO UPDATE SET retry=excluded.retry",
                                   (uid,now+60))
                    continue
            with db:
                db.execute("INSERT OR REPLACE INTO route_messages VALUES(?,?,0)",(uid,sequence))

    async def send_offers(self,bot):
        db=self.store.db
        for offer in db.execute("SELECT * FROM courier_offers WHERE sent=0 AND retry<=? AND expires>?",
                                (time.time(),time.time())).fetchall():
            order=self.store.order(offer["order_id"])
            try:
                await self.send_courier_card(bot, offer["uid"], order, [
                    InlineKeyboardButton("✅ Қабыл етиў",callback_data=f"offer:take:{offer['id']}"),
                    InlineKeyboardButton("Өткизип жибериў",callback_data=f"offer:skip:{offer['id']}"),
                ])
            except (Forbidden,BadRequest):
                self.store.dismiss_offer(offer)
            except TelegramError as error:
                delay=_seconds(error.retry_after)+1 if isinstance(error,RetryAfter) else 15
                with db:
                    db.execute("UPDATE courier_offers SET retry=? WHERE id=?",(time.time()+delay,offer["id"]))
                if isinstance(error,RetryAfter):
                    return
            else:
                with db:
                    db.execute("UPDATE courier_offers SET sent=1 WHERE id=?",(offer["id"],))

    async def courier_bulletins(self, bot):
        db=self.store.db
        with db:
            db.execute("""INSERT OR IGNORE INTO courier_bulletins(order_id,recipient_id,kind)
                SELECT o.id,r.user_id,'new' FROM active_orders o CROSS JOIN staff_roles r
                WHERE r.role='courier' AND o.user_id!=r.user_id
                AND NOT EXISTS(SELECT 1 FROM order_nominees n WHERE n.order_id=o.id AND n.courier!=r.user_id)
                AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.order_id=o.id)""")
        for item in db.execute('SELECT * FROM courier_bulletins WHERE sent=0 AND retry<=? LIMIT 30',(time.time(),)).fetchall():
            oid,uid,kind=item['order_id'],item['recipient_id'],item['kind']
            trip=self.store.delivery(oid)
            nominee=db.execute("SELECT courier FROM order_nominees WHERE order_id=?",(oid,)).fetchone()
            if (self.store.cancelled(oid)
                    or (kind=='new' and (not self.store.has_role(uid,'courier') or trip or (nominee and nominee[0]!=uid)))
                    or (kind=='claimed' and (not trip or trip['courier_id']==uid
                        or not (self.store.has_role(uid,'courier') or self.store.has_role(uid,'admin')
                                or uid==getattr(self.store,'admin_id',None))))
                    or (kind not in ('new','claimed') and not self.store.has_role(uid,'courier'))):
                with db: db.execute('UPDATE courier_bulletins SET sent=1 WHERE order_id=? AND recipient_id=? AND kind=?',(oid,uid,kind))
                continue
            try:
                if kind=='new':
                    order=self.store.order(oid)
                    buttons = [
                        InlineKeyboardButton("✅ Қабыл етиў", callback_data=f"claim:{oid}"),
                        InlineKeyboardButton("Өткизип жибериў", callback_data=f"skip:{oid}"),
                    ]
                    await self.send_courier_card(bot, uid, order, buttons)
                elif kind=='share_live':
                    if trip and trip['state']=='en_route' and trip['courier_id']==uid and (
                        trip['tracking_stopped'] or (trip['live_until'] or 0)<=time.time()
                    ):
                        user=self.store.user(uid)
                        help_text=("Откройте 📎 → Геопозиция → Транслировать геопозицию. Выберите время и отправьте в этот чат."
                                   if user and user['language']=='ru' else LIVE_HELP)
                        await bot.send_message(uid,f"📍 #{oid} · {help_text}",reply_markup=self.trip_keyboard(trip))
                elif kind=='claimed':
                    courier=self.store.user(trip['courier_id'])
                    courier_name=courier['full_name'] if courier else str(trip['courier_id'])
                    user=self.store.user(uid)
                    text=(f"✅ Курьер {courier_name} принял заказ №{oid}."
                          if user and user['language']=='ru' else
                          f"✅ {courier_name} буйыртпа #{oid}ны алды.")
                    await bot.send_message(uid,text)
            except (Forbidden,BadRequest):
                with db: db.execute('UPDATE courier_bulletins SET sent=1 WHERE order_id=? AND recipient_id=? AND kind=?',(oid,uid,kind))
            except TelegramError as error:
                delay=_seconds(error.retry_after)+1 if isinstance(error,RetryAfter) else 30
                with db: db.execute('UPDATE courier_bulletins SET retry=? WHERE order_id=? AND recipient_id=? AND kind=?',(time.time()+delay,oid,uid,kind))
                if isinstance(error,RetryAfter): return
            else:
                with db: db.execute('UPDATE courier_bulletins SET sent=1 WHERE order_id=? AND recipient_id=? AND kind=?',(oid,uid,kind))

    async def flush(self, bot):
        """Persisted events/last point survive restarts; network sends are retried."""
        async with self.flush_lock:
            for entry in self.store.db.execute("""SELECT c.*,o.chat_id FROM order_cancellations c
                    JOIN orders o ON o.id=c.order_id WHERE notified=0 LIMIT 20""").fetchall():
                profile=self.store.user(entry["chat_id"])
                label="Заказ отменён" if profile and profile["language"]=="ru" else "Буйыртпа бийкар етилди"
                try:
                    await bot.send_message(entry["chat_id"],f"{label} · #{entry['order_id']}\n{entry['reason']}")
                except Forbidden:
                    pass
                except TelegramError:
                    continue
                with self.store.db:
                    self.store.db.execute("UPDATE order_cancellations SET notified=1 WHERE order_id=?",(entry["order_id"],))
            self.store.dispatch_waiting()
            await self.send_offers(bot)
            await self.courier_bulletins(bot)
            await self.route_notices(bot)
            for event in self.store.delivery_events_due():
                delivery = self.store.delivery(event["order_id"])
                if delivery["state"] == "arrived" and event["kind"].startswith("assigned_"):
                    self.store.delivery_event_sent(event["id"])
                    continue
                try:
                    await self._send_event(bot, event, delivery)
                    self.store.delivery_event_sent(event["id"])
                except RetryAfter as exc:
                    self.store.delivery_event_failed(event["id"], "RetryAfter", delay=_seconds(exc.retry_after) + 1)
                    return
                except (Forbidden, BadRequest) as exc:
                    self.store.delivery_event_failed(event["id"], type(exc).__name__, blocked=True)
                except TelegramError as exc:
                    self.store.delivery_event_failed(event["id"], type(exc).__name__, delay=min(3600, 15 * 2 ** min(event["attempts"], 8)))
            for delivery in self.store.pending_location_sync():
                order_id = delivery["order_id"]
                if self.map_retry_at.get(order_id, 0) > time.time():
                    continue
                try:
                    await self._sync_map(bot, delivery)
                    self.map_retry_at.pop(order_id, None)
                except RetryAfter as exc:
                    self.map_retry_at[order_id] = time.time() + _seconds(exc.retry_after) + 1
                    return
                except TelegramError as exc:
                    LOG.warning("Live map deferred: %s", type(exc).__name__)
                    self.map_retry_at[order_id] = time.time() + (300 if isinstance(exc, Forbidden) else 15)
