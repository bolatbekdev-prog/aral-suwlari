"""Virtual/proxy telephony interface for masked courier-to-customer calls.

This module does NOT place calls directly. A real telephony provider (e.g. Twilio,
Asterisk/SIP trunk, or local Uzbek PBX) must be configured via environment variables:
  TELEPHONY_PROVIDER=<provider_name>
  TELEPHONY_PROXY_NUMBER=+998XXXXXXXXX
"""

import os
from typing import Any


def telephony_status() -> dict[str, Any]:
    provider = os.environ.get("TELEPHONY_PROVIDER", "").strip()
    proxy_number = os.environ.get("TELEPHONY_PROXY_NUMBER", "").strip()
    configured = bool(provider and proxy_number)
    return {
        "configured": configured,
        "provider": provider or None,
        "proxy_number": proxy_number or None,
        "message": (
            f"Virtual/proxy call ready via {provider}."
            if configured
            else "Virtual telefon provayderi ulanmagan. Mijoz bilan ilova ichidagi chat orqali bog'laning."
        ),
    }


def get_proxy_call_info(order_id: int, courier_id: int) -> dict[str, Any]:
    """Return masked call info for a courier without exposing the customer's phone."""
    info = telephony_status()
    info["order_id"] = order_id
    info["courier_id"] = courier_id
    if not info["configured"]:
        info["call_url"] = None
        return info
    # Provider integration hook: replace with provider session/DID mapping API call.
    info["call_url"] = f"tel:{info['proxy_number']}"
    return info
