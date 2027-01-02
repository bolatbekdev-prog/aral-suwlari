"""Aral suwları — Qaraqalpaq tilindegi jetkerip beriw botı.

Run: python bot.py
Tests: python -m unittest discover -s tests -v
"""

import asyncio
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from weakref import WeakValueDictionary
from urllib.parse import urlencode

from telegram import (
    BotCommand,
    BotCommandScopeChat,
    InputMediaPhoto,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonWebApp,
    WebAppInfo,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    BaseUpdateProcessor,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import mini_app_url, Settings, load_settings
from database import Store
from routing import WINDOWS, WATER_OPTIONS, LEGACY_WATER_OPTIONS, water_label
from advertising import AD_BUTTON, Advertising
from bot_language import LocalizedBot, actor, russian, source_button
from payments import order_price, CARD_DETAILS, METHODS, customer_payment, payment_text, verification_buttons
from reports import Reports
from delivery import DeliveryService
from locations import resolve_location, yandex_url

LOG = logging.getLogger("aral_suwlari")
LOCAL_TIME = timezone(timedelta(hours=5))
LOCATION = "📍 Локациямды жибериў"
MANUAL_LOCATION = "🗺 Локацияны қол менен жибериў"
ADDRESS = "🏠 Мәнзилди жазыў"
PHONE = "📱 Телефон нөмиримди жибериў"
CANCEL = "❌ Бийкар етиў"
NEW_ORDER = "💧 Жаңа буйыртпа"
STATUS = "📋 Буйыртпамның жағдайы"
USERS = "👥 Пайдаланыўшылар"
ADMIN_ORDERS = "📋 Буйыртпалар"
REPORT = "📊 Есабат"
DELIVERIES = "🚚 Жеткериўлер"
LEGACY_BUTTONS = {
    "📍 Lokaciyamdı jiberiw": LOCATION,
    "🗺 Lokaciyanı qol menen jiberiw": MANUAL_LOCATION,
    "🏠 Mánzildi jazıw": ADDRESS,
    "📱 Telefon nomerimdi jiberiw": PHONE,
    "❌ Biykar etiw": CANCEL,
    "💧 Jańa buyırtpa": NEW_ORDER,
    "📋 Buyırtpam jaǵdayı": STATUS,
    "👥 Paydalanıwshılar": USERS,
    "📋 Buyırtpalar": ADMIN_ORDERS,
    "📊 Hisobot": REPORT,
    "🚚 Jetkeriwler": DELIVERIES,
    **LEGACY_WATER_OPTIONS,
}
BOTTLE_DIR = Path(__file__).resolve().parent / "assets" / "bottles"
BOTTLE_PHOTOS = ((BOTTLE_DIR / "with-handle.png", "1 · Тутқалы баклашка"),
                 (BOTTLE_DIR / "without-handle.png", "2 · Тутқасыз баклашка"))
COMMAND_ALIASES = {
    "addadmin": "admin_qoshish", "addcourier": "kuryer_qoshish",
    "deladmin": "admin_ochirish", "delcourier": "kuryer_ochirish", "couriers": "kuryerlar",
    "order": "buyurtma", "status": "holat", "cancel": "bekor", "orders": "buyurtmalar",
    "users": "foydalanuvchilar", "deliveries": "yetkazish", "help": "yordam",
    "chat": "suhbat", "endchat": "suhbatni_yopish", "myid": "mening_id",
}
CANONICAL_COMMANDS = {alias: name for name, alias in COMMAND_ALIASES.items()}
USERS_PAGE_SIZE = 8


def liters_keyboard():
    return ReplyKeyboardMarkup([["20 литр"], [CANCEL]], resize_keyboard=True, one_time_keyboard=True)


def parse_liters(text):
    # Telegram can keep a previous reply keyboard open across a deployment.
    if text and text.endswith(" so‘m"):
        text = text.removesuffix(" so‘m").replace(" litr · ", " литр · ") + " сум"
    if text in ("10 литр · 4 000 сум", "19 литр · 7 600 сум", "20 литр · 8 000 сум", "20 литр · 10 000 сум"):
        text = text.split()[0]
    match = re.fullmatch(r"([0-9]{1,6}(?:[.,][0-9]{1,3})?)\s*(?:литр|л|litr|l)?", (text or "").strip(), re.I)
    if not match:
        return None
    value = match[1].replace(",", ".")
    whole, _, fraction = value.partition(".")
    value = (str(int(whole)) + "." + fraction.rstrip("0")).rstrip(".")
    return value if value != "0" else None



def water_keyboard(user_id, phone_message_id, method, liters):
    prefix = f"bottle:{user_id}:{phone_message_id}:"
    choices = (("1-сүўрет · Тутқалы баклашка", "1"), ("2-сүўрет · Тутқасыз баклашка", "2"),
               (WATER_OPTIONS[0], "0"), (CANCEL, "cancel"))
    rows = []
    for label, value in choices:
        if value != "cancel" and float(liters) >= 20:
            _, water, bottles = order_price(liters, int(value))
            total = f"{water + bottles:,}".replace(",", " ")
            label = f"{label} · {total} сум"
        rows.append([InlineKeyboardButton(label, callback_data=prefix + value)])
    selected = method or "cash"
    rows.insert(-1, [InlineKeyboardButton(("✅ " if key == selected else "") + label,
                     callback_data=f"method:{user_id}:{phone_message_id}:{key}") for key,label in METHODS.items()])
    return InlineKeyboardMarkup(rows)


class ChatUpdateProcessor(BaseUpdateProcessor):
    """Process independent chats concurrently, preserving each conversation's order."""
    def __init__(self):
        super().__init__(32)
        self.locks = WeakValueDictionary()

    async def initialize(self):
        pass

    async def shutdown(self):
        self.locks.clear()

    async def do_process_update(self, update, coroutine):
        chat = update.effective_chat
        lock = self.locks.setdefault(chat.id if chat else None, asyncio.Lock())
        async with lock:
            await coroutine


def home_keyboard(is_admin=False):
    if is_admin:
        return ReplyKeyboardMarkup(
            [[USERS], [ADMIN_ORDERS], [DELIVERIES], [REPORT, AD_BUTTON]], resize_keyboard=True
        )
    return ReplyKeyboardMarkup([[NEW_ORDER], [STATUS]], resize_keyboard=True)


def location_keyboard():
    return ReplyKeyboardMarkup(
        [[KeyboardButton(LOCATION, request_location=True)], [MANUAL_LOCATION], [CANCEL]],
        resize_keyboard=True,
    )


def phone_keyboard():
    return ReplyKeyboardMarkup(
        [[KeyboardButton(PHONE, request_contact=True)], [CANCEL]],
        resize_keyboard=True,
    )


def normalize_phone(raw: str) -> str | None:
    """Accept UZ local numbers or an explicitly international E.164 number."""
    if not raw or len(raw) > 40:
        return None
    value = re.sub(r"[\s()\-]", "", raw)
    if re.fullmatch(r"[0-9]{9}", value):
        value = "+998" + value
    elif re.fullmatch(r"998[0-9]{9}", value):
        value = "+" + value
    if not re.fullmatch(r"\+[1-9][0-9]{9,14}", value):
        return None
    if value.startswith("+998") and len(value) != 13:
        return None
    return value


def map_url(order):
    coordinates = f"{order['latitude']:.7f},{order['longitude']:.7f}"
    return "https://www.google.com/maps/search/?" + urlencode({"api": 1, "query": coordinates})


def order_keyboard(order, *, show_payment=True):
    rows = []
    if order["latitude"] is not None:
        rows.append([InlineKeyboardButton("Google Maps", url=map_url(order))])
    elif order["delivery_address"]:
        search = "https://www.google.com/maps/search/?" + urlencode({"api":1,"query":order["delivery_address"]+", Nukus"})
        if len(search)<=2048:
            rows.append([InlineKeyboardButton("Google Maps", url=search)])
    url = yandex_url(order["latitude"], order["longitude"], order["delivery_address"])
    if url:
        button = InlineKeyboardButton("Yandex Maps", url=url)
        if rows:
            rows[0].append(button)
        else:
            rows.append([button])
    if order["latitude"] is not None:
        rows.insert(0, [InlineKeyboardButton("📍 Telegram картасы", callback_data=f"point:{order['id']}")])
    if show_payment:
        rows.extend(verification_buttons(order,order["id"]))
    return InlineKeyboardMarkup(rows)


def order_text(order, notice_status=None, show_phone: bool = True):
    created = datetime.fromtimestamp(order["created_at"], LOCAL_TIME).strftime("%d.%m.%Y %H:%M")
    status = "⏳ Жеткериўшиниң тастыйықлаўы күтилмекте" if order["status"] == "pending" else "✅ Қабыл етилди"
    lines = [
        f"💧 <b>Арал суўлары | Буйыртпа #{order['id']}</b>",
        "",
        f"👤 Аты: {escape(order['full_name'])}",
    ]
    if show_phone:
        lines.append(f"📱 Телефон: <code>{escape(order['phone'])}</code>")
    else:
        lines.append("📱 Nomer")
    if order["liters"]:
        lines.append(f"💧 {order['liters']} литр")
    lines.append("Төлем: " + payment_text(order))
    if order["slot"]:
        lines.append("🕒 " + WINDOWS[order["slot"]])
    if order["water_option"]:
        lines.append(escape(water_label(order["water_option"])))
    if show_phone and order["username"]:
        lines.append(f"Telegram: @{escape(order['username'])}")
    lines.append(f"🕒 Ўақты: {created} (UTC+5)")
    if order["delivery_address"]:
        lines.append(f"🏠 Мәнзил: {escape(order['delivery_address'])}")
    if order["latitude"] is not None:
        lines.append(f'📍 <a href="{escape(map_url(order), quote=True)}">Google Maps-та локация</a>')
    lines.extend(["", status])
    if order["status"] == "accepted":
        lines.append({
            "sent": "📨 Тастыйықлаў хабары пайдаланыўшыға жиберилди.",
            "blocked": "⚠️ Пайдаланыўшыға хабар жиберилмеди. Телефон арқалы байланысың.",
        }.get(notice_status, "📨 Тастыйықлаў хабары жибериў нәўбетинде."))
    return "\n".join(lines)


class AralBot:
    def __init__(self, settings: Settings, store: Store):
        self.settings = settings
        self.store = store
        self.store.admin_id = settings.admin_id
        self.bottle_file_ids = ()
        self.delivery_lock = asyncio.Lock()
        self.delivery = DeliveryService(settings, store, self.send_courier_card)
        self.ads = Advertising(self)
        self.app_url = mini_app_url()

    def is_admin(self, user_id: int) -> bool:
        return self.delivery.is_admin(user_id)

    def is_staff(self, uid):
        return self.is_admin(uid) or self.store.has_role(uid, "courier")

    def menu(self, uid):
        if self.app_url:
            rows = []
            if self.is_admin(uid):
                rows += [[USERS, REPORT], [AD_BUTTON]]
            elif self.store.has_role(uid, "courier"):
                rows.append([REPORT])
            return ReplyKeyboardMarkup(rows, resize_keyboard=True) if rows else ReplyKeyboardRemove()
        if not self.is_admin(uid) and self.store.has_role(uid, "courier"):
            return ReplyKeyboardMarkup([[DELIVERIES, REPORT]], resize_keyboard=True)
        return home_keyboard(self.is_admin(uid))

    async def choose_language(self, update, context=None):
        profile = self.store.user(update.effective_user.id)
        language = profile["language"] if profile else None
        prompt = {"ru":"Выберите язык", "kaa":"Тилди таңлаң"}.get(language, "Тилди таңлаң · Выберите язык")
        await update.effective_message.reply_text(
            prompt,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("Қарақалпақша", callback_data="lang:kaa"),
                InlineKeyboardButton("Русский", callback_data="lang:ru"),
            ]]),
        )

    def localized_app_url(self, language):
        separator = "&" if "?" in self.app_url else "?"
        return f"{self.app_url}{separator}lang={language}"

    def app_launch(self, language):
        russian = language == "ru"
        label = "Открыть приложение" if russian else "Қосымшаны ашыў"
        url = self.localized_app_url(language)
        return InlineKeyboardMarkup([[InlineKeyboardButton(label, web_app=WebAppInfo(url=url))]])

    async def language_selected(self, update, context):
        query = update.callback_query
        uid = query.from_user.id
        if not query.message or query.message.chat.type != "private" or query.message.chat.id != uid:
            await query.answer()
            return
        language = query.data.split(":")[1]
        with self.store.db:
            self.store.db.execute("INSERT INTO user_languages(language,user_id) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET language=excluded.language", (language, uid))
        await query.answer()
        await self.refresh_commands(context.bot,uid)
        if self.app_url:
            await context.bot.set_chat_menu_button(chat_id=uid,menu_button=MenuButtonWebApp(
                text="Заказать воду" if language=="ru" else "Суў буйыртыў", web_app=WebAppInfo(url=self.localized_app_url(language))))
        text = ("Нажмите кнопку, чтобы открыть Арал Суўлары." if language == "ru" else
                "Арал суўлары қосымшасын ашыў ушын түймени басың.")
        if not self.app_url:
            await query.edit_message_text("Язык сохранён." if language == "ru" else "Тил сақланды.")
            await query.message.reply_text("Бас меню", reply_markup=self.menu(uid))
            return
        await query.edit_message_text(text, reply_markup=self.app_launch(language))
        if self.is_staff(uid):
            await query.message.reply_text("Меню" if language=="ru" else "Бас меню", reply_markup=self.menu(uid))

    async def app_panel(self, update, context=None):
        user = self.store.user(update.effective_user.id)
        if not user or not user["language"]:
            return await self.choose_language(update, context)
        russian = user["language"] == "ru"
        text = ("Откройте приложение. Изменить язык — /til." if russian else
                "Қосымшаны ашың. Тилди өзгертиў: /til.")
        if not self.is_staff(update.effective_user.id):
            text += (" Другой объём воды — /litr." if russian else " Басқа литр муғдары ушын /litr.")
        await update.effective_message.reply_text(text, reply_markup=self.app_launch(user["language"]))

    async def staff_panel(self, update):
        if self.app_url:
            return await self.app_panel(update)
        uid = update.effective_user.id
        text = ("Админ бөлими. /buyurtmalar · /yetkazish" if self.is_admin(uid) else
                "🚚 Жеткериўши бөлими. /yetkazish — маршрут. /hisobot — Excel.")
        await update.effective_message.reply_text(text, reply_markup=self.menu(uid))

    async def refresh_commands(self, bot, uid):
        try:
            if self.is_admin(uid):
                await set_admin_commands(bot, uid, self.app_url)
            elif self.store.has_role(uid, "courier"):
                await bot.set_my_commands([BotCommand("marshrut" if self.app_url and name == "yetkazish" else name, description) for name, description in (
                    ("til", "Тил"), ("start", "Жеткериўши бөлими"), ("yetkazish", "Бағдар ҳәм буйыртпалар"),
                    ("hisobot", "Excel есабаты"), ("yuk", "Машинадағы суў муғдары"),
                    ("suhbat", "Буйыртпашы менен сәўбет"), ("suhbatni_yopish", "Сәўбетти жабыў"),
                    ("mening_id", "Telegram ID"), ("yordam", "Жәрдем")) if not (self.app_url and name == "mening_id")], scope=BotCommandScopeChat(uid))
            elif self.store.user(uid) and self.store.user(uid)["language"]:
                await bot.set_my_commands(customer_commands(self.app_url), scope=BotCommandScopeChat(uid))
            else:
                await bot.delete_my_commands(scope=BotCommandScopeChat(uid))
        except TelegramError as error:
            LOG.warning("Command menu refresh deferred: %s", type(error).__name__)

    def admin_order_keyboard(self, order, viewer=None):
        rows = [list(row) for row in order_keyboard(order, show_payment=not self.app_url).inline_keyboard]
        rows.extend(self.delivery.order_buttons(order, viewer or self.settings.admin_id))
        return InlineKeyboardMarkup(rows)

    async def send_courier_card(self, bot, uid, order, buttons=(), note=""):
        rows = list(order_keyboard(order, show_payment=False).inline_keyboard)
        if buttons:
            rows.append(buttons)
        return await bot.send_message(uid, self.admin_order_text(order, show_phone=True) + note, parse_mode=ParseMode.HTML,
                                      reply_markup=InlineKeyboardMarkup(rows), disable_web_page_preview=True)

    def admin_order_text(self, order, show_phone: bool = True):
        text = order_text(order, self.store.notification_status(order["id"], "customer_accepted"), show_phone=show_phone)
        delivery_status = self.delivery.status_text(order["id"])
        if order["status"] == "accepted" and not delivery_status:
            delivery_status = ("Бос жеткериўши күтилмекте." if self.store.staff_ids("courier") else
                               "Жеткериўши жоқ. Жеткериўшини /kuryer_qoshish ID менен қосың.")
        return text + ("\n\n" + escape(delivery_status) if delivery_status else "")

    async def track_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        actor.set(update.effective_user.id if update.effective_user else None)
        if update.message and (update.message.text or "").startswith("/"):
            context.user_data.pop("staff_action", None)
            context.user_data.pop("ad", None)
        user, chat = update.effective_user, update.effective_chat
        if (user and not user.is_bot and chat and chat.type == "private"
                and chat.id == user.id):
            self.store.track_user(
                user_id=user.id, chat_id=chat.id,
                full_name=user.full_name, username=user.username,
            )

    async def deliver(self, bot):
        """Retryable at-least-once sends; one worker per bot process."""
        async with self.delivery_lock:
            # Admins added after an order arrived still need its open-order card.
            with self.store.db:
                self.store.db.execute("""INSERT OR IGNORE INTO staff_notices(order_id,user_id)
                    SELECT o.id,r.user_id FROM active_orders o CROSS JOIN staff_roles r
                    LEFT JOIN deliveries d ON d.order_id=o.id
                    WHERE r.role='admin' AND r.user_id!=? AND (d.order_id IS NULL OR d.state!='arrived')
                    AND NOT EXISTS(SELECT 1 FROM admin_cards c WHERE c.order_id=o.id AND c.admin_id=r.user_id)""",
                    (self.settings.admin_id,))
            notices = self.store.db.execute("SELECT * FROM staff_notices WHERE retry_at<=?", (time.time(),)).fetchall()
            for notice in notices:
                order = self.store.order(notice["order_id"])
                recipient = notice["user_id"]
                try:
                    if recipient != self.settings.admin_id and self.is_admin(recipient):
                        card = await bot.send_message(recipient, self.admin_order_text(order), parse_mode=ParseMode.HTML,
                                               reply_markup=self.admin_order_keyboard(order, recipient), disable_web_page_preview=True)
                        self.store.save_admin_card(order["id"], recipient, card.message_id)
                except TelegramError as error:
                    delay = error.retry_after if isinstance(error, RetryAfter) else 60
                    if isinstance(delay, timedelta):
                        delay = delay.total_seconds()
                    if isinstance(error, (BadRequest, Forbidden)):
                        delay = 86400
                    with self.store.db:
                        self.store.db.execute("UPDATE staff_notices SET retry_at=? WHERE order_id=? AND user_id=?",
                                              (time.time()+delay+1, order["id"], recipient))
                    continue
                with self.store.db:
                    self.store.db.execute("DELETE FROM staff_notices WHERE order_id=? AND user_id=?", (order["id"],recipient))
            for item in self.store.due_notifications():
                order = self.store.order(item["order_id"])
                kind = item["kind"]
                pricing = self.store.db.execute("SELECT * FROM order_prices WHERE order_id=?",(order["id"],)).fetchone()
                total = f"{pricing['water_cost']+pricing['bottle_cost']:,}".replace(",", " ") if pricing else None
                # Once accepted, a late 'waiting' receipt or new-order card is obsolete.
                if order["status"] == "accepted" and kind != "customer_accepted":
                    self.store.notification_sent(item["id"])
                    continue
                try:
                    if kind == "admin_order":
                        if not self.settings.admin_id:
                            continue  # Setup mode; delivery resumes after configuration.
                        card = await bot.send_message(
                            chat_id=self.settings.admin_id,
                            text=self.admin_order_text(order),
                            parse_mode=ParseMode.HTML,
                            reply_markup=self.admin_order_keyboard(order),
                            disable_web_page_preview=True,
                        )
                        self.store.save_admin_card(order["id"], self.settings.admin_id, card.message_id)
                        from alerts import notify_new_order
                        staff = [
                            self.settings.admin_id,
                            *self.settings.additional_admin_ids,
                            *self.store.staff_ids("admin"),
                            *self.store.staff_ids("courier"),
                        ]
                        notify_new_order(order, recipients=staff, full_text=self.admin_order_text(order))
                    elif self.store.user(order["user_id"])["language"] == "ru":
                        accepted = kind == "customer_accepted"
                        label = "принят" if accepted else "сохранён"
                        text = f"Заказ №{order['id']} {label}."
                        if order["liters"]:
                            text += f" Объём: {order['liters']} л."
                        if total:
                            text += f"\nИтого: {total} сум."
                        if order["payment_method"] == "card":
                            if order["payment_verified_by"]:
                                text += "\nОплата картой подтверждена."
                            else:
                                text += f"\nПеревод на карту: {CARD_DETAILS}. Отправьте скриншот чека в этот чат с подписью #{order['id']}."
                        elif order["payment_method"] == "cash":
                            text += "\nОплата наличными."
                        if order["slot"] not in (None, "now"):
                            text += "\nКогда будете на месте, отправьте в этот чат трансляцию геопозиции."
                        await bot.send_message(order["chat_id"],text,reply_markup=self.menu(order["user_id"]))
                    elif kind == "customer_receipt":
                        await bot.send_message(
                            chat_id=order["chat_id"],
                            text=(f"📝 Буйыртпаңыз #{order['id']} сақланды.\n"
                                  f"{order['liters'] + ' литр · ' if order['liters'] else ''}{water_label(order['water_option'])}\n"
                                  + customer_payment(order) + (f"\nЖәми: {total} сум" if total else "") + "\n"
                                  + ("🕒 " + WINDOWS[order["slot"]] + "\nМәнзилде екениңизди билдириў ушын 📎 → Location → Share live location жибериң.\n" if order["slot"] and order["slot"] != "now" else "")
                                  + "Бот жеткериўшини таңлайды. "
                                  "Буйыртпа қабыл етилгенде сизге хабар жиберемиз."),
                            reply_markup=self.menu(order["user_id"]),
                        )
                    else:
                        await bot.send_message(
                            chat_id=order["chat_id"],
                            text=(f"✅ Буйыртпаңыз қабыл етилди!\n\n"
                                  f"💧 Арал суўлары\n🧾 Буйыртпа: #{order['id']}\n\n"
                                  "Жеткерип бериў бойынша сиз бенен байланысамыз. "
                                  "Рахмет!\n" + customer_payment(order)),
                            reply_markup=self.menu(order["user_id"]),
                        )
                    self.store.notification_sent(item["id"])
                except RetryAfter as exc:
                    wait = exc.retry_after
                    seconds = wait.total_seconds() if isinstance(wait, timedelta) else float(wait)
                    self.store.notification_failed(item["id"], "RetryAfter", delay=seconds + 1)
                    # Pause the batch so another message cannot immediately hit the same limit.
                    break
                except (Forbidden, BadRequest) as exc:
                    self.store.notification_failed(item["id"], type(exc).__name__, blocked=True)
                    LOG.warning("Notification %s blocked: %s", item["id"], type(exc).__name__)
                except TelegramError as exc:
                    delay = min(3600, 15 * 2 ** min(item["attempts"], 8))
                    self.store.notification_failed(item["id"], type(exc).__name__, delay=delay)
                    LOG.warning("Notification %s deferred: %s", item["id"], type(exc).__name__)

            for card in self.store.changed_admin_cards():
                state = card["current_state"]
                label = {"accepted": "✅ Қабыл етилди", "assigned": "🚚 Жеткериў басланды",
                         "arrived": "✅ Жетип келди"}[state]
                number = card["order_id"]
                try:
                    await bot.edit_message_text(
                        chat_id=card["admin_id"], message_id=card["message_id"],
                        text=f"Буйыртпа #{number} · {label}",
                        reply_markup=None if self.app_url else InlineKeyboardMarkup([[InlineKeyboardButton(
                            "Буйыртпаны көриў", callback_data=f"view:{number}")]]),
                    )
                except RetryAfter as error:
                    delay = error.retry_after
                    seconds = delay.total_seconds() if isinstance(delay, timedelta) else delay
                    self.store.defer_admin_card(card, seconds + 1)
                    break
                except (BadRequest, Forbidden):
                    pass  # Deleted, inaccessible, or already updated card.
                except TelegramError:
                    self.store.defer_admin_card(card, 30)
                    continue
                self.store.mark_admin_card(card, state)

    async def weekly_reminders(self, context):
        now = datetime.now(LOCAL_TIME)
        monday = (now - timedelta(days=now.weekday())).replace(hour=10, minute=0, second=0, microsecond=0)
        next_week = monday if now < monday else monday + timedelta(weeks=1)
        for row in self.store.weekly_recipients(now.timestamp(), int(next_week.timestamp())):
            if not self.store.claim_reminder(row):
                continue
            if self.is_staff(row["chat_id"]):
                continue
            try:
                name = f"@{row['username']}" if row["username"] else row["full_name"].strip()
                if self.store.user(row["chat_id"])["language"] == "ru":
                    await context.bot.send_message(row["chat_id"], f"💧 Здравствуйте, {name}! Нужна вода? Для заказа нажмите /start.")
                    continue
                greeting = f"Сәлем, {name}!" if name else "Сәлем!"
                await context.bot.send_message(row["chat_id"], f"💧 {greeting} Суў керек пе? Суўыңыз таўсылып атырған болса, "
                                               "буйыртпа бериў ушын /start түймесин басың.")
            except RetryAfter as error:
                delay = error.retry_after
                seconds = delay.total_seconds() if isinstance(delay, timedelta) else delay
                self.store.retry_reminder(row, time.time() + seconds + 1)
                break
            except (Forbidden, BadRequest):
                continue
            except TelegramError as error:
                # The API may have delivered the request before the connection failed.
                LOG.warning("Weekly reminder delivery unconfirmed: %s", type(error).__name__)
                break

    async def retry_job(self, context: ContextTypes.DEFAULT_TYPE):
        await self.deliver(context.bot)
        await self.delivery.flush(context.bot)

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        self.store.stop_chat(user.id)
        u = self.store.user(user.id)
        if u and u["phone"] and not self.is_staff(user.id):
            self.store.activate_pending_courier(user.id, u["phone"])
        if self.is_staff(user.id) or (u and u["language"]=="ru"):
            await self.refresh_commands(context.bot,user.id)
        self.store.revive_notifications(user.id, self.settings.admin_id)
        self.store.revive_delivery_events(user.id)
        start_arg = (context.args or [None])[0]
        invite_match = re.fullmatch(r"invite_([A-Za-z0-9]{6,24})", start_arg or "")
        if invite_match and not self.is_admin(user.id):
            accepted = self.store.accept_courier_invite(user.id, invite_match[1])
            if accepted:
                self.store.cancel_draft(user.id)
                await self.refresh_commands(context.bot, user.id)
                await update.message.reply_text(
                    "✅ Сиз жеткериўши сыпатында қосылдыңыз!",
                    reply_markup=self.menu(user.id),
                )
                if accepted.get("created_by") and accepted["created_by"] != user.id:
                    try:
                        await context.bot.send_message(
                            accepted["created_by"],
                            f"✅ {user.full_name} жеткериўши сыпатында қосылды!",
                        )
                    except TelegramError:
                        pass
                if self.app_url:
                    await self.app_panel(update)
                return
        if start_arg == "kuryer" and not self.is_staff(user.id):
            await update.message.reply_text(
                "🚚 Жеткериўши сыпатында дизимнен өтиў ушын төмендеги түймени басып телефон нөмириңизди жибериң:",
                reply_markup=ReplyKeyboardMarkup([[KeyboardButton(PHONE, request_contact=True)]], resize_keyboard=True, one_time_keyboard=True),
            )
            return
        order_match = re.fullmatch(r"order_([1-9][0-9]{0,11})", start_arg or "")
        if order_match and self.is_staff(user.id):
            oid = int(order_match[1])
            order = self.store.order(oid)
            if not order:
                await update.message.reply_text(f"❌ Буйыртпа #{oid} табылмады.")
                return
            if self.is_admin(user.id):
                await update.message.reply_text(
                    self.admin_order_text(order),
                    parse_mode=ParseMode.HTML,
                    reply_markup=self.admin_order_keyboard(order, user.id),
                    disable_web_page_preview=True,
                )
            else:
                trip = self.store.delivery(oid)
                if trip and trip["courier_id"] == user.id:
                    await update.message.reply_text(
                        self.admin_order_text(order, show_phone=True),
                        parse_mode=ParseMode.HTML,
                        reply_markup=self.delivery.trip_keyboard(trip),
                        disable_web_page_preview=True,
                    )
                elif not trip and not self.store.cancelled(oid):
                    await self.send_courier_card(context.bot, user.id, order, [
                        InlineKeyboardButton("✅ Қабыл етиў", callback_data=f"claim:{oid}"),
                        InlineKeyboardButton("Өткизип жибериў", callback_data=f"skip:{oid}"),
                    ])
                else:
                    await update.message.reply_text(
                        self.admin_order_text(order, show_phone=True),
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
            return
        if self.app_url:
            if self.is_staff(user.id) and u and u["language"]:
                await update.message.reply_text("Бас меню", reply_markup=self.menu(user.id))
            await self.app_panel(update)
            await self.deliver(context.bot)
            await self.delivery.flush(context.bot)
            return
        if self.is_admin(user.id):
            with self.store.db:
                self.store.db.execute("UPDATE staff_notices SET retry_at=0 WHERE user_id=?", (user.id,))
            await update.message.reply_text(
                "💧 Арал суўлары — админ бөлими\n\n"
                f"👥 Пайдаланыўшылар саны: {self.store.user_count()} (админ менен бирге)\n\n"
                "Жаңа буйыртпалар усы чатқа келеди.\n"
                "Буйыртпада телефон нөмири, жеткериў мәнзили ҳәм "
                "жеткериў жағдайы көринеди.\n\n"
                "/admin_qoshish ID · /admin_ochirish ID — админлер\n/kuryer_qoshish ID · /kuryer_ochirish ID — жеткериўшилер\n/kuryerlar — дизим\n"
                "/buyurtmalar — күтип турған буйыртпалар\n"
                "/buyurtmalar 15 — 15-санлы буйыртпаны көриў\n"
                "/foydalanuvchilar — пайдаланыўшылар саны ҳәм дизими\n"
                "/yetkazish — жеткериў ҳәм жанлы локация\n"
                "/suhbat НОМЕР — буйыртпашы менен чат\n"
                "/suhbatni_yopish — чаттан шығыў\n"
                "/mening_id — Telegram ID",
                reply_markup=self.menu(update.effective_user.id),
            )
            await self.deliver(context.bot)
            await self.delivery.flush(context.bot)
            return
        if self.store.has_role(user.id, "courier"):
            await update.message.reply_text("🚚 Жеткериўши бөлими. /yuk 650 — машинадағы литрди киритиң, соң жанлы локация жибериң. /yetkazish — маршрут. /hisobot — Excel.",
                                            reply_markup=self.menu(user.id))
            await self.delivery.deliveries(update, context)
            return
        await self.new_order(update, context)
        await self.delivery.flush(context.bot)

    async def new_order(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.is_staff(update.effective_user.id):
            await self.staff_panel(update)
            return
        # Telegram's native request_location keyboard is unavailable in Telegram
        # Desktop. When the Mini App is configured, send every customer through its
        # HTTPS geolocation flow instead of leaving desktop users stuck at the pin step.
        if self.app_url:
            return await self.app_panel(update, context)
        self.store.stop_chat(update.effective_user.id)
        if not self.settings.admin_id:
            await update.message.reply_text(
                "⚙️ Бот еле сазланып атыр.\n"
                "Дүкан ийеси: /mening_id арқалы ID-ди алып, .env файлында ADMIN_ID "
                "мәнисин толтырың ҳәм ботты қайта иске түсириң.",
                reply_markup=ReplyKeyboardRemove(),
            )
            return
        self.store.revive_notifications(update.effective_user.id, self.settings.admin_id)
        self.store.begin_draft(update.effective_user.id)
        await update.message.reply_text(
            f"💧 Суўды қай жерге жеткеремиз?\n\n"
            f"«{LOCATION}» түймесин басың. GPS табылмаса, «Қолда таңлаў» ямаса 📎 → Location арқалы картада орныңызды белгилеп жибериң.\n\n"
            "Телефон нөмириңизди бир рет жиберсеңиз жеткиликли.",
            reply_markup=location_keyboard(),
        )

    async def staff(self, update, context):
        if not self.is_admin(update.effective_user.id):
            await update.message.reply_text("Бул буйрық тек админ ушын.")
            return
        name = update.message.text.split()[0].split("@")[0][1:].lower()
        command = "/" + CANONICAL_COMMANDS.get(name, name)
        await self.staff_action(update, context, command, context.args or [])

    async def staff_action(self, update, context, command, args):
        context.user_data.pop("staff_action", None)
        if command == "/couriers":
            lines = [label for _, label in self.delivery.courier_choices()]
            for p in self.store.pending_couriers():
                lines.append(f"⏳ Күтиўде · {p['phone']}")
            lines = lines or ["Жеткериўши жоқ. /kuryer_qoshish"]
            for start in range(0, len(lines), 25):
                await update.message.reply_text("\n".join(lines[start:start+25]))
            return
        if len(args) == 0:
            context.user_data["staff_action"] = command
            role = "Админ" if command.endswith("admin") else "Жеткериўши"
            verb = "қосыў" if command.startswith("/add") else "алып таслаў"
            if command == "/addcourier":
                await update.message.reply_text(
                    "Жеткериўши қосыў ушын телефон нөмирин жибериң.\n"
                    "Үлги: +998901234567\n"
                    "Бийкар етиў: /bekor."
                )
            elif command == "/delcourier":
                await update.message.reply_text(
                    "Жеткериўшини алып таслаў ушын оның атын ямаса телефон нөмирин жибериң (+998901234567).\n"
                    "Бийкар етиў: /bekor."
                )
            else:
                await update.message.reply_text(
                    f"{role} {verb} ушын оның Telegram чат ID нөмирин жибериң. "
                    "ID нөмирин /mening_id арқалы билсе болады. Бийкар етиў ушын /bekor буйрығын жибериң."
                )
            return
        raw_arg = " ".join(args).strip()
        if command == "/delcourier":
            removed_label = None
            if re.fullmatch(r"[1-9][0-9]{0,15}", raw_arg) and self.store.remove_role(int(raw_arg), "courier"):
                u = self.store.user(int(raw_arg))
                removed_label = u["full_name"] if u and u["full_name"] else raw_arg
                await self.refresh_commands(context.bot, int(raw_arg))
            if not removed_label:
                found = self.store.find_user_by_phone(raw_arg)
                if found and self.store.remove_role(found["user_id"], "courier"):
                    removed_label = found["full_name"] or (found["phone"] or raw_arg)
                    await self.refresh_commands(context.bot, found["user_id"])
            if not removed_label:
                for uid in self.store.staff_ids("courier"):
                    u = self.store.user(uid)
                    if u and u["full_name"] and u["full_name"].strip().lower() == raw_arg.lower():
                        if self.store.remove_role(uid, "courier"):
                            removed_label = u["full_name"]
                            await self.refresh_commands(context.bot, uid)
                            break
            if not removed_label and self.store.remove_pending_courier(raw_arg):
                removed_label = raw_arg
            if removed_label:
                await update.message.reply_text(f"✅ {removed_label} — жеткериўши дизиминен алынды.")
            else:
                await update.message.reply_text("Бул пайдаланыўшы усы ролде жоқ.")
            return
        target = None
        display_label = None
        digits_only = re.sub(r"\D", "", raw_arg)
        looks_like_phone = (
            raw_arg.startswith("+")
            or not re.fullmatch(r"[1-9][0-9]{0,15}", raw_arg)
            or (len(digits_only) in (9, 11, 12) and not self.store.user(int(raw_arg)))
        )
        if command == "/addcourier" and looks_like_phone:
            created = self.store.create_courier_invite(update.effective_user.id, raw_arg)
            if created:
                tok, formatted_phone = created
                uname = getattr(context.bot, "username", None)
                ref_link = f"https://t.me/{uname}?start=invite_{tok}" if uname else f"/start invite_{tok}"
                await update.message.reply_text(
                    f"📲 {formatted_phone} ушын жеткериўши силтемеси таяр:\n\n"
                    f"{ref_link}\n\n"
                    f"Усы силтемени {formatted_phone} ийесине жибериң — ол Start басыўы менен автомат жеткериўши болады (алдын ботқа кирген болса да)."
                )
                return
            context.user_data["staff_action"] = command
            await update.message.reply_text(
                "Нөмирди дурыс форматта жибериң. Үлги: +998901234567"
            )
            return
        if target is None:
            if len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,15}", args[0]):
                context.user_data["staff_action"] = command
                role = "Админ" if command.endswith("admin") else "Жеткериўши"
                verb = "қосыў" if command.startswith("/add") else "алып таслаў"
                hint = "телефон нөмирин (+998 90 123 45 67)" if command.endswith("courier") else "Telegram чат ID нөмирин"
                await update.message.reply_text(f"{role} {verb} ушын оның {hint} жибериң. Бийкар етиў ушын /bekor буйрығын жибериң.")
                return
            target = int(args[0])
        if target >= 2**52:
            await update.message.reply_text("Жеке Telegram чат ID-син тексериң.")
            return
        role = "admin" if command.endswith("admin") else "courier"
        role_name = "админ" if role == "admin" else "жеткериўши"
        label = display_label or str(target)
        if command in ("/deladmin", "/delcourier"):
            if role == "admin" and target == self.settings.admin_id:
                await update.message.reply_text("Бас админ сақланады.")
                return
            if not self.store.remove_role(target, role):
                await update.message.reply_text("Бул пайдаланыўшы усы ролде жоқ.")
                return
            await self.refresh_commands(context.bot,target)
            note = " Ҳәзирги жеткериўин тамамлайды." if role == "courier" and self.store.active_delivery(target) else ""
            await update.message.reply_text(f"✅ {label} — {role_name} дизиминен алынды.{note}")
            return
        self.store.add_role(target, role)
        self.store.cancel_draft(target)
        await self.refresh_commands(context.bot,target)
        await update.message.reply_text(f"✅ {label} — {role_name}. Жаңа меню ушын /start.")

    async def myid(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(
            f"🆔 Сизиң Telegram ID: {update.effective_user.id}\n\n"
            "Дүкан ийеси усы санды .env файлында ADMIN_ID орнына жазады."
        )

    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.store.has_role(update.effective_user.id, "courier") and not self.is_admin(update.effective_user.id):
            await self.staff_panel(update)
            return
        self.store.stop_chat(update.effective_user.id)
        self.store.cancel_draft(update.effective_user.id)
        if self.is_admin(update.effective_user.id):
            await update.message.reply_text("Админ бөлими.", reply_markup=self.menu(update.effective_user.id))
            return
        await update.message.reply_text(
            "Жаңа буйыртпаны толтырыў тоқтатылды.\n"
            "Алдын жиберилген буйыртпалар өзгермейди.",
            reply_markup=self.menu(update.effective_user.id),
        )

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.store.has_role(update.effective_user.id, "courier") and not self.is_admin(update.effective_user.id):
            await self.staff_panel(update)
            return
        if self.is_admin(update.effective_user.id):
            await update.message.reply_text(
                "Буйыртпаларды /buyurtmalar, жеткериўди /yetkazish арқалы басқарың.",
                reply_markup=self.menu(update.effective_user.id),
            )
            return
        self.store.revive_notifications(update.effective_user.id, self.settings.admin_id)
        self.store.revive_delivery_events(update.effective_user.id)
        order = self.store.latest(update.effective_user.id)
        if order is None:
            await update.message.reply_text("Сиз еле буйыртпа бермедиңиз. Баслаў ушын /buyurtma жибериң.")
            return
        text = "✅ Буйыртпаңыз қабыл етилди!" if order["status"] == "accepted" else "⏳ Жеткериўшиниң тастыйықлаўы күтилмекте."
        delivery_status = self.delivery.status_text(order["id"])
        delivery = self.store.delivery(order["id"])
        if order["status"] == "accepted" and not delivery:
            delivery_status = "Бос жеткериўши күтилмекте."
        rows = []
        if order["latitude"] is not None:
            rows.append([InlineKeyboardButton("📍 Telegram картасы", callback_data=f"point:{order['id']}")])
        if delivery and delivery["state"] != "arrived":
            rows.insert(0, [InlineKeyboardButton("🚚 Жеткериўши қай жерде?", callback_data=f"live:{order['id']}")])
        if delivery and (delivery["state"] != "arrived"
                         or (delivery["arrived_at"] or 0) >= time.time() - 3600):
            rows.append([InlineKeyboardButton(
                "💬 Жеткериўши менен чат", callback_data=f"chat:{order['id']}"
            )])
        keyboard = InlineKeyboardMarkup(rows) if rows else None
        await update.message.reply_text(
            f"🧾 Соңғы буйыртпаңыз: #{order['id']}\n{text}"
            + "\n" + customer_payment(order)
            + (f"\n💧 {order['liters']} литр" if order["liters"] else "")
            + (f"\n{water_label(order['water_option'])}" if order["water_option"] else "")
            + (f"\n\n{delivery_status}" if delivery_status else ""),
            reply_markup=keyboard,
        )
        await self.delivery.flush(context.bot)

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if self.app_url:
            return await self.app_panel(update)
        if self.store.has_role(update.effective_user.id, "courier") and not self.is_admin(update.effective_user.id):
            await self.staff_panel(update)
            return
        if self.is_admin(update.effective_user.id):
            await update.message.reply_text(
                "💧 Арал суўлары — админ\n\n"
                "/foydalanuvchilar — пайдаланыўшылар\n/buyurtmalar — буйыртпалар\n"
                "/yetkazish — жеткериўлер\n/suhbat НОМЕР — буйыртпашы менен чат\n"
                "/suhbatni_yopish — чаттан шығыў\n/mening_id — Telegram ID\n\n"
                "Жеткериўшини бот таңлайды. Буйыртпаны жеткериўши қабыл етеди. "
                "Жанлы излеў ушын телефонда 📎 → Location → Share Live Location таңлаң. "
                "Жеткериў ўақтында орныңыз тек сол буйыртпашыға көринеди.",
                reply_markup=self.menu(update.effective_user.id),
            )
            return
        await update.message.reply_text(
            "💧 Арал суўлары\n\n"
            "/buyurtma — жаңа буйыртпа\n/holat — соңғы буйыртпа жағдайы\n"
            "/bekor — толтырылып атырған буйыртпаны тоқтатыў\n/mening_id — Telegram ID\n\n"
            "/yetkazish — жеткериўлер\n/suhbat НОМЕР — жеткериўши менен чат\n"
            "/suhbatni_yopish — чаттан шығыў\n\n"
            "Дәслеп жеткериў мәнзилин, кейин телефон нөмирин жибериң. "
            "Жеткериўши буйыртпаны қабыл еткеннен кейин сизге хабар келеди.\n\n"
            "Картадан орын таңлаў ушын «Локацияны қол менен жибериў» "
            "түймесин басың. Google Maps / Yandex Maps / Apple Maps силтемесин ямаса "
            "координатаны жибериўге болады.\n"
            "Телефон нөмирин +998901234567 түринде қол менен де жазыўға болады."
        )

    async def location_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(
            "<b>🗺 Локацияны қол менен жибериў</b>\n\n"
            "GPS ушын телефон сазламаларында Telegram-ға локация рухсатын бериң.\n"
            "📎 → <b>Location</b> → картадан жеткериў орнын таңлаң → <b>Жибериў</b>.\n\n"
            "Google Maps, Yandex Maps ямаса Apple Maps-та орынды белгилеп, "
            "<b>Бөлисиў</b> арқалы силтемени усы чатқа да жибере аласыз.",
            parse_mode=ParseMode.HTML,
            reply_markup=location_keyboard(), disable_web_page_preview=True,
        )

    def users_content(self, requested_page=1):
        total = self.store.user_count()
        pages = max(1, (total + USERS_PAGE_SIZE - 1) // USERS_PAGE_SIZE)
        page = min(max(1, requested_page), pages)
        offset = (page - 1) * USERS_PAGE_SIZE
        lines = [
            "👥 <b>Пайдаланыўшылар</b>",
            f"Жәми: <b>{total}</b> (админ менен бирге)",
            f"Бет: {page}/{pages}",
            "Ботқа жеке чатта жазғанлар; соңғы белсендилик бойынша.",
        ]
        for index, user in enumerate(self.store.users_page(limit=USERS_PAGE_SIZE, offset=offset), offset + 1):
            name = escape((user["full_name"] or "Аты еле белгили емес")[:128])
            profile = f'<a href="tg://user?id={user["user_id"]}">{name}</a>'
            role = " (админ)" if self.is_admin(user["user_id"]) else ""
            first_seen = datetime.fromtimestamp(user["first_seen"], LOCAL_TIME).strftime("%d.%m.%Y %H:%M")
            last_seen = datetime.fromtimestamp(user["last_seen"], LOCAL_TIME).strftime("%d.%m.%Y %H:%M")
            username = f"@{escape(user['username'][:32])}" if user["username"] else "—"
            phone = escape(user["phone"][:20]) if user["phone"] else "Еле жиберилмеген"
            lines.extend([
                "", f"{index}. {profile}{role}",
                f"ID: <code>{user['user_id']}</code> · {username}",
                f"📱 {phone} · Буйыртпалар: {user['order_count']}",
                f"Биринши: {first_seen} · Соңғы: {last_seen} (UTC+5)",
            ])
        if not total:
            lines.append("\nЕле пайдаланыўшылар жоқ.")
        navigation = []
        if page > 1:
            navigation.append(InlineKeyboardButton("⬅️ Алдынғы", callback_data=f"users:{page - 1}"))
        if page < pages:
            navigation.append(InlineKeyboardButton("Кейинги ➡️", callback_data=f"users:{page + 1}"))
        buttons = [navigation] if navigation else []
        buttons.append([InlineKeyboardButton("🔄 Жаңалаў", callback_data=f"users:{page}")])
        return "\n".join(lines), InlineKeyboardMarkup(buttons)

    async def users(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if (not self.is_admin(update.effective_user.id)
                or update.effective_chat.id != update.effective_user.id
                or update.effective_chat.type != "private"):
            await update.message.reply_text("Бул буйрық тек админ ушын.")
            return
        args = context.args or []
        if args and (len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", args[0])):
            await update.message.reply_text("Мысалы: /foydalanuvchilar ямаса /foydalanuvchilar 2 (бет нөмири).")
            return
        text, keyboard = self.users_content(int(args[0]) if args else 1)
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
            disable_web_page_preview=True,
        )

    async def orders(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self.is_admin(update.effective_user.id):
            await update.message.reply_text("Бул буйрық тек админ ушын.")
            return
        self.store.revive_notifications(update.effective_user.id, self.settings.admin_id)
        if context.args:
            if len(context.args) != 1 or not re.fullmatch(r"[0-9]{1,12}", context.args[0]):
                await update.message.reply_text("Мысалы: /buyurtmalar 15")
                return
            order = self.store.order(int(context.args[0]))
            if not order:
                await update.message.reply_text("Буйыртпа табылмады.")
                return
            await update.message.reply_text(
                self.admin_order_text(order),
                parse_mode=ParseMode.HTML, reply_markup=self.admin_order_keyboard(order, update.effective_user.id),
                disable_web_page_preview=True,
            )
            return
        items = self.store.admin_orders()
        if not items:
            await update.message.reply_text("✅ Ашық буйыртпалар жоқ. Жеткериў тарийхы: /yetkazish.")
            return
        buttons = [[InlineKeyboardButton(
            f"{'⏳' if order['status'] == 'pending' else '✅'} #{order['id']} · {order['full_name'][:35]}", callback_data=f"view:{order['id']}"
        )] for order in items]
        await update.message.reply_text(
            f"📋 Ашық буйыртпалар: {self.store.admin_order_count()}\n"
            f"Тастыйықлаў күтип турғанлар: {self.store.pending_count()}\n"
            "Дәслепки 20 буйыртпа көрсетиледи. Толық көриў ушын түймени басың. "
            "Басқа буйыртпа: /buyurtmalar НОМЕР.",
            reply_markup=InlineKeyboardMarkup(buttons),
        )

    async def show_bottles(self, message, draft):
        async def send_album(file_ids=()):
            media = []
            for index, (path, caption) in enumerate(BOTTLE_PHOTOS):
                if file_ids:
                    media.append(InputMediaPhoto(file_ids[index], caption=caption))
                else:
                    # A Path becomes a file:// URI. The hosted Bot API requires an attachment.
                    media.append(InputMediaPhoto(path.read_bytes(), filename=path.name, caption=caption))
            return await message.reply_media_group(media, write_timeout=15)

        prompt = "Суўды қалай жеткеремиз?"
        try:
            cached = self.bottle_file_ids
            if cached:
                try:
                    await send_album(cached)
                except BadRequest:
                    cached = ()
            if not cached:
                sent = await send_album()
                self.bottle_file_ids = tuple(item.photo[-1].file_id for item in sent)
        except (TelegramError, OSError) as error:
            LOG.warning("Bottle photos unavailable: %s", type(error).__name__)
            prompt = "Суўды қалай жеткеремиз? Бир түймени басың."
        prompt = f"{draft['liters']} литр. Төлем усылын, соң ыдысты таңлаң." + "\n" + prompt + "\n🕒 Басқа ўақытта керек болса: /vaqt"
        await message.reply_text(prompt, reply_markup=water_keyboard(message.chat_id, draft["phone_message_id"], draft["payment_method"], draft["liters"]))

    async def receipt(self, message, uid, bot):
        is_image = message.photo or (message.document and (message.document.mime_type or "").startswith("image/"))
        if not is_image:
            return False
        caption = (message.caption or "").strip()
        number = re.fullmatch(r"#([1-9][0-9]{0,11})", caption)
        if not number and self.store.chat_order(uid):
            return False
        orders = self.store.db.execute("""SELECT o.id,p.water_cost+p.bottle_cost AS total FROM active_orders o
            LEFT JOIN order_prices p ON p.order_id=o.id WHERE o.user_id=? AND o.payment_method='card'
            AND o.payment_verified_by IS NULL
            AND (? IS NULL OR o.id=?) ORDER BY o.id DESC LIMIT 2""",
            (uid, number and int(number[1]), number and int(number[1]))).fetchall()
        ru = self.store.user(uid)["language"] == "ru"
        if not orders and not number:
            return False
        if len(orders)!=1:
            await message.reply_text("Отправьте чек с номером активного заказа в подписи, например #25." if ru else
                                     "Чектиң астына белсенди буйыртпа нөмирин жазып жибериң, мысалы #25.")
            return True
        oid,total = orders[0]
        with self.store.db:
            self.store.db.execute("INSERT OR REPLACE INTO payment_receipts VALUES(?,?)",(oid,message.message_id))
        sent = False
        recipients = set(self.store.staff_ids("admin")) | {self.settings.admin_id}
        trip = self.store.delivery(oid)
        if trip:
            recipients.add(trip["courier_id"])
        for recipient_id in recipients:
            if not recipient_id: continue
            profile = self.store.user(recipient_id)
            label = "Подтвердить оплату" if profile and profile["language"]=="ru" else "Төлемди тастыйықлаў"
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(label,callback_data=f"bank:{oid}:{message.message_id}")]])
            try:
                await bot.copy_message(recipient_id,uid,message.message_id,caption=f"Click · #{oid}" + (f" · {total:,} сум" if total is not None else ""),reply_markup=keyboard)
                sent = True
            except TelegramError:
                LOG.warning("Receipt delivery failed for order %s to %s",oid,recipient_id)
        if sent:
            if ru:
                response="Чек отправлен администратору и назначенному курьеру." if trip else "Чек отправлен администратору."
            else:
                response="Чек админге ҳәм бекитилген жеткериўшиге жиберилди." if trip else "Чек админге жиберилди."
            await message.reply_text(response)
        else:
            await message.reply_text("Не удалось передать чек. Отправьте его повторно." if ru else "Чек жиберилмеди. Қайта жибериң.")
        return True

    async def receive(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message, user = update.message, update.effective_user
        button = LEGACY_BUTTONS.get(message.text, source_button(message.text))
        if button == AD_BUTTON:
            await self.ads.start(update,context)
            return
        if button in (CANCEL,USERS,ADMIN_ORDERS,DELIVERIES):
            context.user_data.pop("ad",None)
        if await self.ads.receive(update,context):
            return
        pending = context.user_data.get("staff_action")
        if pending and self.is_admin(user.id) and button not in (NEW_ORDER, STATUS, CANCEL, USERS, ADMIN_ORDERS, DELIVERIES):
            staff_args = (message.text or "").split()
            if message.contact and message.contact.user_id:
                c = message.contact
                self.store.track_user(
                    user_id=c.user_id, chat_id=c.user_id,
                    full_name=" ".join(filter(None, [c.first_name, c.last_name])).strip() or str(c.user_id),
                    username=None,
                )
                if c.phone_number:
                    with self.store.db:
                        self.store.db.execute("UPDATE users SET phone=? WHERE user_id=?", (c.phone_number, c.user_id))
                staff_args = [str(c.user_id)]
            elif message.forward_origin and getattr(message.forward_origin, "sender_user", None):
                fu = message.forward_origin.sender_user
                self.store.track_user(user_id=fu.id, chat_id=fu.id, full_name=fu.full_name, username=fu.username)
                staff_args = [str(fu.id)]
            await self.staff_action(update, context, pending, staff_args)
            return
        if message.contact and message.contact.phone_number and not pending:
            if message.contact.user_id == user.id:
                raw_phone = message.contact.phone_number
                if not raw_phone.startswith("+"):
                    raw_phone = "+" + raw_phone
                with self.store.db:
                    self.store.db.execute("UPDATE users SET phone=? WHERE user_id=?", (raw_phone, user.id))
                if self.store.activate_pending_courier(user.id, raw_phone):
                    self.store.cancel_draft(user.id)
                    await self.refresh_commands(context.bot, user.id)
                    await message.reply_text("✅ Сиз жеткериўши сыпатында белсендирилдиңиз!", reply_markup=self.menu(user.id))
                    if self.app_url:
                        await self.app_panel(update)
                    return
                if not self.store.draft(user.id):
                    await message.reply_text("📱 Телефон нөмириңиз сақланды.", reply_markup=ReplyKeyboardRemove())
                    return
        context.user_data.pop("staff_action", None)
        if self.app_url and button in (NEW_ORDER, STATUS, ADMIN_ORDERS, DELIVERIES):
            return await self.app_panel(update)
        if button == NEW_ORDER:
            await self.new_order(update, context)
            return
        if button == STATUS:
            await self.status(update, context)
            return
        if button == CANCEL:
            await self.cancel(update, context)
            return
        if button == USERS:
            self.store.stop_chat(user.id)
            await self.users(update, context)
            return
        if button == ADMIN_ORDERS:
            self.store.stop_chat(user.id)
            await self.orders(update, context)
            return
        if button == DELIVERIES:
            self.store.stop_chat(user.id)
            await self.delivery.deliveries(update, context)
            return
        draft = self.store.draft(user.id)
        location = message.location or (message.venue.location if message.venue else None)
        location_action = button in (ADDRESS, LOCATION, MANUAL_LOCATION)
        if not self.settings.admin_id and (draft or message.web_app_data or location or location_action):
            await self.new_order(update, context)
            return
        if self.is_staff(user.id):
            if not (message.web_app_data or location_action or button in WATER_OPTIONS):
                if await self.delivery.receive(update, context):
                    return
            await self.staff_panel(update)
            return
        if await self.receipt(message,user.id,context.bot):
            return
        if draft and draft["delivery_address"] and draft["latitude"] is None:
            self.store.begin_draft(user.id)
            draft = self.store.draft(user.id)
        if message.web_app_data:
            # An old Telegram keyboard can still be open during an upgrade.
            if draft and draft["step"] == "phone":
                await message.reply_text("Мәнзилиңиз сақланды. Телефон нөмириңизди жибериң.",
                                         reply_markup=phone_keyboard())
            elif draft:
                await message.reply_text("📎 → Location арқалы картада жеткериў орнын белгилеп жибериң.",
                                         reply_markup=location_keyboard())
            else:
                await message.reply_text("Бас меню", reply_markup=self.menu(user.id))
            return
        if location_action:
            self.store.stop_chat(user.id)
        # A phone's static pin is a checkout destination, even with an old delivery chat.
        static_pin = location and not location.live_period
        if not draft and not location_action and not static_pin and await self.delivery.receive(update, context):
            return
        if not draft:
            if self.app_url:
                return await self.app_panel(update)
            if location or location_action:
                self.store.begin_draft(user.id)
                draft = self.store.draft(user.id)
            else:
                await message.reply_text(
                    "Жаңа буйыртпа ушын /buyurtma жибериң.", reply_markup=self.menu(user.id),
                )
                return
        if button in (ADDRESS, MANUAL_LOCATION, LOCATION):
            await self.location_help(update, context)
            return
        coordinates = None
        if location:
            lat, lon = location.latitude, location.longitude
            if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                await message.reply_text("Локация қәте. Картадан қайта жибериң.")
                return
            coordinates = (lat, lon)
        elif message.text:
            coordinates = await resolve_location(message.text)
        if coordinates:
            lat, lon = coordinates
            profile = self.store.user(user.id)
            saved_phone = normalize_phone(profile["phone"]) if profile else None
            if not self.store.set_location(user.id, lat, lon, saved_phone=saved_phone, message_id=message.message_id):
                await message.reply_text("Буйыртпа жағдайын /holat арқалы көриң.")
                return
            if saved_phone:
                await message.reply_text(
                    f"📍 Локацияңыз сақланды. 📱 {saved_phone}\n"
                    "Неше литр суў керек? Кеминде 20 литр.\n"
                    "Нөмир өзгерген болса, жаңа нөмирди жибериң.", reply_markup=liters_keyboard())
                return
            await message.reply_text(
                "📍 Локацияңыз сақланды.\n\n"
                f"Координата: {lat:.7f}, {lon:.7f}\n"

                "Енди «Телефон нөмиримди жибериў» түймесин басың ямаса "
                "нөмириңизди +998901234567 түринде жазың.",
                parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=phone_keyboard(),
            )
            return
        if draft["step"] == "location":
            await message.reply_text(
                "Локация анықланбады. 📎 → Location арқалы орынды таңлаң, "
                "Google Maps / Yandex Maps / Apple Maps силтемесин ямаса координатаны жибериң.\n\n"
                "Силтемеде анық орын болыўы керек. Силтеме ашылмаса, картадан "
                "координатаны нусқалап жибериң: енлиғи, бойлығы.",
                reply_markup=location_keyboard(),
            )
            return
        changing_phone = message.contact or normalize_phone(message.text)
        if draft["checkout_phone"] and not draft["liters"] and not changing_phone:
            liters = parse_liters(message.text)
            if liters and float(liters)>=20:
                self.store.set_liters(user.id, liters)
                await self.show_bottles(message, self.store.draft(user.id))
            else:
                await message.reply_text("Неше литр суў керек? Кеминде 20 литр (10 000 сум).", reply_markup=liters_keyboard())
            return
        if context.user_data.get("awaiting_own_container") and draft and draft["checkout_phone"] and draft["liters"] and message.text and not button:
            desc = message.text.strip()[:120]
            if desc:
                context.user_data.pop("awaiting_own_container", None)
                order = self.submit_water_choice(user, draft, f"{WATER_OPTIONS[0]} ({desc})")
                if order:
                    await self.delivery.flush(context.bot)
                    await self.deliver(context.bot)
                return
        if draft["checkout_phone"] and (button in WATER_OPTIONS or button in ("1", "2")):
            option = WATER_OPTIONS[int(message.text)] if button in ("1", "2") else button
            order = self.submit_water_choice(user, draft, option)
            if order:
                await self.delivery.flush(context.bot)
                await self.deliver(context.bot)
            return
        if message.contact:
            if message.contact.user_id != user.id:
                await message.reply_text(
                    "Өзиңиздиң телефон нөмириңизди жибериң. "
                    "Төмендеги түймени басың ямаса нөмириңизди қол менен жазың.",
                    reply_markup=phone_keyboard(),
                )
                return
            raw = message.contact.phone_number
            # Telegram contacts may omit the leading '+'.
            if not raw.startswith("+"):
                raw = "+" + raw
        else:
            raw = message.text or ""
        phone = normalize_phone(raw)
        if not phone and draft["checkout_phone"]:
            await message.reply_text("Суўды қалай жеткеремиз? Бир түймени басың.", reply_markup=water_keyboard(user.id, draft["phone_message_id"], draft["payment_method"], draft["liters"]))
            return
        if not phone:
            await message.reply_text(
                "Телефон нөмири қәте. Мысалы: +998901234567.\n"
                "Ямаса «Телефон нөмиримди жибериў» түймесин басың.",
                reply_markup=phone_keyboard(),
            )
            return
        if self.store.save_checkout_phone(user.id, phone, message.message_id):
            await message.reply_text("Неше литр суў керек? Кеминде 20 литр. Түймени басың ямаса муғдарын жазың.",
                                     reply_markup=liters_keyboard())

    def submit_water_choice(self, user, draft, option):
        if self.is_staff(user.id) or not draft["liters"] or float(draft["liters"]) < 20:
            return None
        return self.store.submit(user_id=user.id, chat_id=user.id, full_name=user.full_name,
                                 username=user.username, phone=draft["checkout_phone"],
                                 source_message_id=draft["phone_message_id"], water_option=option)

    async def choose_time(self, update, context):
        uid = update.effective_user.id
        if self.is_staff(uid):
            await self.staff_panel(update)
            return
        draft = self.store.draft(uid)
        if not draft or not draft["liters"]:
            await update.message.reply_text("Буйыртпада литрди таңлағаннан кейин /vaqt басың.")
            return
        slots = WINDOWS if draft["latitude"] is not None else {"now": WINDOWS["now"]}
        note = "Ўақытты таңлаң. Кейинге қалдырсаңыз, мәнзилде екениңизди жанлы локация менен билдириң."
        if len(slots) == 1:
            note = "Кейинги ўақыт ушын картада мәнзил керек. Жаңадан баслаў: /buyurtma."
        await update.message.reply_text(note,reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(label,callback_data=f"slot:{uid}:{draft['phone_message_id']}:{slot}")]
            for slot,label in slots.items()]))

    async def slot_callback(self, query):
        uid = query.from_user.id
        draft = self.store.draft(uid)
        parts = query.data.split(":")
        if (self.is_staff(uid) or not draft or not draft["liters"] or not query.message or query.message.chat.id != uid
                or len(parts)!=4 or parts[1:3]!=[str(uid),str(draft["phone_message_id"])]
                or parts[3] not in WINDOWS or (parts[3]!="now" and draft["latitude"] is None)):
            await query.answer("Таңлаў ескирген.",show_alert=True)
            return
        with self.store.db:
            self.store.db.execute("UPDATE drafts SET slot=? WHERE user_id=?",(parts[3],uid))
        await query.answer()
        await query.edit_message_text(f"{draft['liters']} литр" + "\n🕒 " + WINDOWS[parts[3]] +
                                      "\nСуўды қалай жеткеремиз?",reply_markup=water_keyboard(uid, draft["phone_message_id"], draft["payment_method"], draft["liters"]))

    async def bottle_callback(self, query, context):
        match = re.fullmatch(r"bottle:([0-9]+):([0-9]+):(0|1|2|cancel)", query.data)
        user = query.from_user
        draft = self.store.draft(user.id)
        if (not match or not query.message or query.message.chat.type != "private"
                or query.message.chat.id != user.id or int(match[1]) != user.id or not self.settings.admin_id
                or self.is_staff(user.id) or not draft or draft["latitude"] is None or not draft["liters"] or not draft["checkout_phone"]
                or draft["phone_message_id"] != int(match[2])):
            await query.answer("Бул таңлаў ескирген. Жаңа буйыртпа ушын /buyurtma.", show_alert=True)
            return
        cancelled = match[3] == "cancel"
        if not cancelled and float(draft["liters"])<20:
            self.store.set_liters(user.id,None)
            await query.answer("Кеминде 20 литр (10 000 сум).",show_alert=True)
            await query.message.reply_text("Кеминде 20 литр (10 000 сум).",reply_markup=liters_keyboard())
            return
        if cancelled:
            self.store.cancel_draft(user.id)
            text = "Буйыртпа бийкар етилди."
        elif match[3] == "0":
            context.user_data["awaiting_own_container"] = True
            await query.answer()
            await query.edit_message_text("🫙 Ыдысыңыз не ямаса қандай? (мысалы: 20л баклашка, канистра...)\nЖазып жибериң:")
            return
        else:
            option = WATER_OPTIONS[int(match[3])]
            self.submit_water_choice(user, draft, option)
            text = f"✅ {option}"
        try:
            await query.answer()
            await query.edit_message_text(text)
        except TelegramError as error:
            LOG.warning("Bottle selection display unavailable: %s", type(error).__name__)
        if cancelled:
            await query.message.reply_text("Бас меню", reply_markup=self.menu(user.id))
        else:
            await self.delivery.flush(context.bot)
            await self.deliver(context.bot)

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        uid = query.from_user.id
        data = query.data or ""
        if data.startswith(("bank:", "method:")):
            if not query.message or query.message.chat.type != "private" or query.message.chat.id != uid:
                await query.answer("Рухсат жоқ.", show_alert=True)
                return
            match = re.fullmatch(r"method:([0-9]+):([0-9]+):(card|cash)", data)
            if match and not self.is_staff(uid) and int(match[1]) == uid:
                draft = self.store.draft(uid)
                if draft and draft["liters"] and draft["phone_message_id"] == int(match[2]):
                    with self.store.db:
                        self.store.db.execute("UPDATE drafts SET payment_method=? WHERE user_id=?", (match[3],uid))
                    await query.answer(METHODS[match[3]])
                    if (draft["payment_method"] or "cash") != match[3]:
                        await query.edit_message_reply_markup(reply_markup=water_keyboard(uid,int(match[2]),match[3],draft["liters"]))
                    return
            bank = re.fullmatch(r"bank:([1-9][0-9]{0,11}):([1-9][0-9]{0,11})",data)
            if bank:
                order_id = int(bank[1])
                trip = self.store.delivery(order_id)
                courier_check = bool(trip and trip["courier_id"]==uid and self.store.has_role(uid,"courier"))
                if self.is_admin(uid) or courier_check:
                    with self.store.db:
                        changed = self.store.db.execute("""UPDATE orders SET payment_verified_by=? WHERE id=?
                            AND id NOT IN (SELECT order_id FROM order_cancellations) AND payment_method='card' AND payment_verified_by IS NULL
                            AND EXISTS(SELECT 1 FROM payment_receipts WHERE order_id=orders.id AND message_id=?)
                            AND (?=1 OR EXISTS(SELECT 1 FROM deliveries WHERE order_id=orders.id AND courier_id=?))""",
                            (uid,order_id,int(bank[2]),int(not courier_check),uid)).rowcount
                    await query.answer("Төлем тастыйықланды." if changed else "Қайта тастыйықлаў талап етилмейди.",show_alert=True)
                    if changed:
                        order=self.store.order(order_id)
                        await context.bot.send_message(order["chat_id"],f"✅ #{order_id} · Карта төлеми тастыйықланды.")
                        if courier_check:
                            user=self.store.user(uid)
                            name=user["full_name"] if user else str(uid)
                            admin=self.settings.admin_id
                            if admin and admin!=uid:
                                profile=self.store.user(admin)
                                text=(f"✅ Курьер {name} подтвердил оплату по заказу №{order_id}."
                                      if profile and profile["language"]=="ru" else
                                      f"✅ Курьер {name} #{order_id} буйыртпасының карта төлемин тастыйықлады.")
                                await context.bot.send_message(admin,text)
                    return
            await query.answer("Түйме ескирген ямаса рухсат жоқ.",show_alert=True)
            return
        if (update.callback_query.data or "").startswith("slot:"):
            await self.slot_callback(update.callback_query)
            return
        if (update.callback_query.data or "").startswith("bottle:"):
            await self.bottle_callback(update.callback_query, context)
            return
        if await self.delivery.callback(update, context):
            if (update.callback_query.data or "").startswith("offer:"):
                await self.deliver(context.bot)
                await self.delivery.flush(context.bot)
            return
        query = update.callback_query
        if not self.is_admin(query.from_user.id) or (
            not query.message or query.message.chat.id != query.from_user.id
            or query.message.chat.type != "private"
        ):
            await query.answer("Бул түйме тек админ ушын.", show_alert=True)
            return
        users_match = re.fullmatch(r"users:([1-9][0-9]{0,8})", query.data or "")
        if users_match:
            await query.answer()
            text, keyboard = self.users_content(int(users_match[1]))
            try:
                await query.edit_message_text(
                    text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
            except BadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    raise
            return
        match = re.fullmatch(r"(accept|view):([0-9]{1,12})", query.data or "")
        if not match:
            await query.answer("Түйме қәте.", show_alert=True)
            return
        action, raw_id = match.groups()
        order_id = int(raw_id)
        order = self.store.order(order_id)
        if not order:
            await query.answer("Буйыртпа табылмады.", show_alert=True)
            return
        cancelled = self.store.cancelled(order_id)
        if cancelled:
            reason = (cancelled["reason"] or "").strip()
            msg = f"❌ Буйыртпа #{order_id} бийкар етилген." + (f"\nСебеби: {reason}" if reason else "")
            await query.answer(msg[:200], show_alert=True)
            return
        if action == "view":
            await query.answer()
        else:
            await query.answer("Буйыртпаны бот таңлаған жеткериўши қабыл етеди.",show_alert=True)
        try:
            await query.edit_message_text(
                text=self.admin_order_text(order),
                parse_mode=ParseMode.HTML, reply_markup=self.admin_order_keyboard(order, update.effective_user.id),
                disable_web_page_preview=True,
            )
        except TelegramError as exc:
            # Deleted/already edited message cards do not roll back a saved acceptance.
            LOG.warning("Order card %s not edited: %s", order_id, type(exc).__name__)

    async def unknown(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text("Буйрық табылмады. Жәрдем ушын /yordam жибериң.")

    async def error(self, update, context: ContextTypes.DEFAULT_TYPE):
        # Do not log token-bearing URLs, phone numbers or full Update objects.
        LOG.error("Handler error: %s", type(context.error).__name__)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text(
                    "Ўақтынша қәтелик жүз берди. Буйыртпа жағдайын /holat арқалы тексериң."
                )
            except TelegramError:
                pass


def customer_commands(app_url):
    commands = [
        BotCommand("start", "Баслаў"),
        BotCommand("buyurtma", "Жаңа буйыртпа"),
        BotCommand("vaqt", "Жеткериў ўақтын таңлаў"),
        BotCommand("holat", "Буйыртпамның жағдайы"),
        BotCommand("bekor", "Бийкар етиў"),
        BotCommand("mening_id", "Telegram ID"),
        BotCommand("yordam", "Жәрдем"),
        BotCommand("yetkazish", "Жеткериўлер"),
        BotCommand("suhbat", "Жеткериўши менен сәўбет"),
        BotCommand("suhbatni_yopish", "Сәўбетти жабыў"),
    ]
    if app_url:
        commands = [c for c in commands if c.command not in {"buyurtma","vaqt","holat","yetkazish","mening_id"}]
    return [*commands, BotCommand("til","Тил")]


async def set_admin_commands(bot, user_id, app_url=None):
    commands = [BotCommand("start", "Админ бөлими"),
         BotCommand("reklama","Реклама жибериў"),
         BotCommand("hisobot", "Улыўма Excel есабаты"),
         BotCommand("admin_qoshish", "Админ қосыў"),
         BotCommand("kuryer_qoshish", "Жеткериўши қосыў"),
         BotCommand("admin_ochirish", "Админ ҳуқықын алып таслаў"),
         BotCommand("kuryer_ochirish", "Жеткериўшини алып таслаў"),
         BotCommand("kuryerlar", "Бос ҳәм бәнт жеткериўшилер"),
         BotCommand("foydalanuvchilar", "Пайдаланыўшылар"),
         BotCommand("buyurtmalar", "Буйыртпалар"),
         BotCommand("yetkazish", "Жеткериўлер"),
         BotCommand("suhbat", "Буйыртпашы менен сәўбет"),
         BotCommand("suhbatni_yopish", "Сәўбетти жабыў"),
         BotCommand("mening_id", "Telegram ID"),
         BotCommand("yordam", "Жәрдем")]
    if app_url:
        commands = [c for c in commands if c.command not in {"buyurtmalar", "yetkazish", "mening_id"}]
    commands.append(BotCommand("til","Тил"))
    await bot.set_my_commands(commands, scope=BotCommandScopeChat(user_id))


def build_application(settings: Settings, store: Store, *, request=None):
    for uid in settings.additional_admin_ids:
        store.seed_admin(uid)
    service = AralBot(settings, store)
    reports = Reports(service)

    async def post_init(app):
        try:
            await app.bot.set_my_commands(customer_commands(service.app_url))
            if service.app_url:
                await app.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                    text="Суў буйыртыў", web_app=WebAppInfo(url=service.app_url)))
            if settings.admin_id:
                for uid in {settings.admin_id, *store.staff_ids("admin"), *store.staff_ids("courier")}:
                    await service.refresh_commands(app.bot, uid)
        except TelegramError as exc:
            LOG.warning("Command menu unavailable: %s", type(exc).__name__)

    async def post_shutdown(app):
        store.close()

    builder = (Application.builder().bot(LocalizedBot(settings,store,request)).concurrent_updates(ChatUpdateProcessor())
               .post_init(post_init).post_shutdown(post_shutdown))
    app = builder.build()
    app.bot_data["aral"] = service
    private = filters.ChatType.PRIVATE
    # A separate handler group records visitors without consuming their command/message.
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE, service.track_user), group=-1)
    app.add_handler(CallbackQueryHandler(service.track_user), group=-1)
    for name, handler in [
        ("reklama",service.ads.start), ("vaqt",service.choose_time), ("yuk",service.delivery.load), ("hisobot",reports.command),
        ("start", service.start), ("order", service.new_order), ("status", service.status),
        ("cancel", service.cancel), ("myid", service.myid), ("help", service.help),
        ("deladmin", service.staff), ("delcourier", service.staff), ("addadmin", service.staff), ("addcourier", service.staff), ("couriers", service.staff),
        ("orders", service.orders), ("users", service.users),
        ("deliveries", service.delivery.deliveries),
        ("chat", service.delivery.chat), ("endchat", service.delivery.endchat),
    ]:
        if service.app_url and name in {"orders", "deliveries", "order"}:
            handler = service.app_panel
        app.add_handler(CommandHandler([name, COMMAND_ALIASES[name]] if name in COMMAND_ALIASES else name, handler, filters=private))
    app.add_handler(CommandHandler("til", service.choose_language, filters=private))
    app.add_handler(CallbackQueryHandler(service.language_selected, pattern=r"^lang:(kaa|ru)$"))
    if service.app_url:
        app.add_handler(CommandHandler("litr", service.new_order, filters=private))
        app.add_handler(CommandHandler("marshrut", service.delivery.route_command, filters=private))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE & filters.Text([REPORT, russian(REPORT), "📊 Hisobot"]), reports.command))
    app.add_handler(CallbackQueryHandler(service.ads.callback,pattern=r"^ad:"))
    app.add_handler(CallbackQueryHandler(reports.callback,pattern=r"^report:(kun|hafta|oy):(current|previous)$"))
    app.add_handler(CallbackQueryHandler(service.callback))
    app.add_handler(MessageHandler(private & filters.COMMAND, service.unknown))
    app.add_handler(MessageHandler(
        private & filters.UpdateType.EDITED_MESSAGE & filters.LOCATION,
        service.delivery.edited_location,
    ))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE, service.receive))
    if app.job_queue is None:
        raise RuntimeError("requirements.txt ishindegi job-queue paketin ornatıń.")
    app.job_queue.run_repeating(service.ads.send_due, interval=3, first=5)
    app.job_queue.run_repeating(reports.scheduled, interval=300, first=10)
    app.job_queue.run_repeating(service.weekly_reminders, interval=15, first=1)
    app.job_queue.run_repeating(service.retry_job, interval=15, first=3)
    app.add_error_handler(service.error)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    try:
        settings = load_settings()
    except ValueError as exc:
        print(f"Sazlaw qáteligi: {exc}")
        return 1
    store = Store(settings.database_path)
    application = build_application(settings, store)
    print("💧 Aral suwları botı iske túsirilmekte. Toqtatıw: Ctrl+C")
    if settings.admin_id == 0:
        print("Sazlaw rejimi: botqa /mening_id jiberiń, ADMIN_ID-di toltırıń hám qayta iske túsiriń.")
    try:
        application.run_polling(
            allowed_updates=["message", "edited_message", "callback_query"], drop_pending_updates=False,
        )
    except TelegramError as exc:
        print(f"Telegram menen baylanıs qáteligi: {type(exc).__name__}. Token hám internettı tekseriń.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
