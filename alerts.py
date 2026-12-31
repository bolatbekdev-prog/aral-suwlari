"""Optional Telegram alert bots + ntfy push alerts for new and cancelled orders."""

import logging
import os
import threading

import httpx

LOG = logging.getLogger(__name__)
_MAIN_BOT_URL: str | None = None
_URL_LOCK = threading.Lock()


def _resolve_main_bot_url() -> str | None:
    global _MAIN_BOT_URL
    explicit = os.environ.get("MAIN_BOT_URL", "").strip()
    if explicit.startswith("https://"):
        return explicit.split("?", 1)[0]
    username = os.environ.get("MAIN_BOT_USERNAME", "").strip().lstrip("@")
    if username:
        return f"https://t.me/{username}"
    with _URL_LOCK:
        if _MAIN_BOT_URL is not None:
            return _MAIN_BOT_URL or None
        token = os.environ.get("BOT_TOKEN", "").strip()
        if not token:
            return None
        try:
            resp = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=5.0)
            name = (resp.json().get("result") or {}).get("username") or ""
            _MAIN_BOT_URL = f"https://t.me/{name}" if name else ""
        except (httpx.HTTPError, ValueError):
            return None
        return _MAIN_BOT_URL or None


def _send_ntfy(payload: dict, url: str, token: str):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        httpx.post(url, json=payload, headers=headers, timeout=5.0)
    except httpx.HTTPError as exc:
        LOG.warning("ntfy alert delivery failed: %s", type(exc).__name__)


def _send_telegram(
    token: str,
    chat_ids: list[int],
    text: str,
    *,
    order_id: int | None = None,
    parse_mode: str | None = None,
):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    bot_url = _resolve_main_bot_url()
    if bot_url and order_id:
        deep_url = f"{bot_url}?start=order_{order_id}"
    else:
        deep_url = bot_url
    markup = (
        {"inline_keyboard": [[{"text": "💧 Aral Suwları botiga o'tish", "url": deep_url}]]}
        if deep_url
        else None
    )
    for chat_id in chat_ids:
        payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if markup:
            payload["reply_markup"] = markup
        try:
            httpx.post(url, json=payload, timeout=5.0)
        except httpx.HTTPError as exc:
            LOG.warning("Telegram alert delivery failed: %s", type(exc).__name__)


def _dispatch(
    *,
    title: str,
    message: str,
    priority: int,
    tags: list[str],
    bot_token_env: str,
    recipients: list[int] | None = None,
    telegram_text: str | None = None,
    parse_mode: str | None = None,
    order_id: int | None = None,
):
    tg_token = os.environ.get(bot_token_env, "").strip()
    if tg_token and recipients:
        text = telegram_text or (f"{title}\n{message}" if message else title)
        unique_ids = list(dict.fromkeys(int(uid) for uid in recipients if uid))
        if unique_ids:
            threading.Thread(
                target=_send_telegram,
                args=(tg_token, unique_ids, text[:4000]),
                kwargs={"order_id": order_id, "parse_mode": parse_mode},
                daemon=True,
            ).start()

    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if topic:
        base_url = os.environ.get("NTFY_URL", "https://ntfy.sh").strip().rstrip("/")
        token = os.environ.get("NTFY_TOKEN", "").strip()
        payload = {
            "topic": topic,
            "title": title,
            "message": message[:500],
            "priority": priority,
            "tags": tags,
        }
        threading.Thread(target=_send_ntfy, args=(payload, base_url, token), daemon=True).start()


def notify_new_order(order, recipients: list[int] | None = None, full_text: str | None = None):
    parts = []
    if order["liters"]:
        parts.append(f"{order['liters']} л")
    if order["phone"]:
        parts.append(order["phone"])
    if order["delivery_address"]:
        parts.append(order["delivery_address"])
    _dispatch(
        title=f"🔔 Новый заказ #{order['id']}",
        message=" · ".join(parts) or "Aral Suwlari",
        priority=5,
        tags=["new_order", "droplet"],
        bot_token_env="NEW_ORDER_BOT_TOKEN",
        recipients=recipients,
        telegram_text=full_text,
        parse_mode="HTML" if full_text else None,
        order_id=order["id"],
    )


def notify_order_cancelled(order_id: int, reason: str = "", recipients: list[int] | None = None):
    cleaned = reason.strip()
    _dispatch(
        title=f"❌ Заказ отменён #{order_id}",
        message=f"Себеби: {cleaned}" if cleaned else "Aral Suwlari",
        priority=4,
        tags=["order_cancelled", "x"],
        bot_token_env="CANCEL_BOT_TOKEN",
        recipients=recipients,
        order_id=order_id,
    )
