"""Optional ntfy push alerts for new and cancelled Aral Suwlari orders."""

import logging
import os
import threading

import httpx

LOG = logging.getLogger(__name__)


def _send(payload: dict, url: str, token: str):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        httpx.post(url, json=payload, headers=headers, timeout=5.0)
    except httpx.HTTPError as exc:
        LOG.warning("Alert delivery failed: %s", type(exc).__name__)


def _notify(title: str, message: str, *, priority: int, tags: list[str]):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    base_url = os.environ.get("NTFY_URL", "https://ntfy.sh").strip().rstrip("/")
    token = os.environ.get("NTFY_TOKEN", "").strip()
    payload = {
        "topic": topic,
        "title": title,
        "message": message[:500],
        "priority": priority,
        "tags": tags,
    }
    threading.Thread(target=_send, args=(payload, base_url, token), daemon=True).start()


def notify_new_order(order):
    parts = []
    if order["liters"]:
        parts.append(f"{order['liters']} л")
    if order["phone"]:
        parts.append(order["phone"])
    if order["delivery_address"]:
        parts.append(order["delivery_address"])
    _notify(
        f"Новый заказ #{order['id']}",
        " · ".join(parts) or "Aral Suwlari",
        priority=5,
        tags=["new_order", "droplet"],
    )


def notify_order_cancelled(order_id: int, reason: str = ""):
    _notify(
        f"Заказ отменён #{order_id}",
        reason.strip() or "Aral Suwlari",
        priority=4,
        tags=["order_cancelled", "x"],
    )
