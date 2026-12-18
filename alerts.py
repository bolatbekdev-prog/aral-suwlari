"""Optional Telegram alert bots + ntfy push alerts for new and cancelled orders."""

import logging
import os
import threading

import httpx

LOG = logging.getLogger(__name__)


def _send_ntfy(payload: dict, url: str, token: str):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        httpx.post(url, json=payload, headers=headers, timeout=5.0)
    except httpx.HTTPError as exc:
        LOG.warning("ntfy alert delivery failed: %s", type(exc).__name__)


def _send_telegram(token: str, chat_ids: list[int], text: str):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chat_id in chat_ids:
        try:
            httpx.post(url, json={"chat_id": chat_id, "text": text}, timeout=5.0)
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
):
    tg_token = os.environ.get(bot_token_env, "").strip()
    if tg_token and recipients:
        text = f"{title}\n{message}" if message else title
        unique_ids = list(dict.fromkeys(int(uid) for uid in recipients if uid))
        if unique_ids:
            threading.Thread(
                target=_send_telegram,
                args=(tg_token, unique_ids, text[:4000]),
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


def notify_new_order(order, recipients: list[int] | None = None):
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
    )


def notify_order_cancelled(order_id: int, reason: str = "", recipients: list[int] | None = None):
    _dispatch(
        title=f"❌ Заказ отменён #{order_id}",
        message=reason.strip() or "Aral Suwlari",
        priority=4,
        tags=["order_cancelled", "x"],
        bot_token_env="CANCEL_BOT_TOKEN",
        recipients=recipients,
    )
