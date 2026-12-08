"""Environment configuration. No credentials are stored in source code."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# The only interface languages the Mini App ships translations for. The bot stores
# the user's choice so the Mini App always opens in that language.
MINI_APP_LANGUAGES = ("kaa-Cyrl", "ru")
DEFAULT_LANGUAGE = "kaa-Cyrl"


def normalize_language(value) -> str | None:
    """Map a stored/Telegram language tag to a supported Mini App locale."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if text == "ru" or text.startswith(("ru-", "ru_")):
        return "ru"
    if text.startswith("kaa"):
        return "kaa-Cyrl"
    return None


# Public water prices: 400 sum per litre (10 l = 4 000, 19 l = 7 600, 20 l = 8 000),
# empty bottle deposit and the two bottle options offered at checkout.
WATER_PRICING = {"minimum": 20, "rate": 400, "bottles": [0, 60000, 40000]}
CARD_NUMBER = "9860 0609 0486 2285"
CARD_OWNER = "Filatov Raxim"


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    admin_id: int
    database_path: Path
    additional_admin_ids: tuple[int, ...] = ()


def load_settings() -> Settings:
    load_dotenv(BASE_DIR / ".env")
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
        raise ValueError(".env faylında BOT_TOKEN mánisin @BotFather bergen token menen toltırıń.")
    raw_admins = os.environ.get("ADMIN_ID", "0").strip()
    if not re.fullmatch(r"[0-9]{1,16}(?:\s*,\s*[0-9]{1,16})*", raw_admins):
        raise ValueError("ADMIN_ID ushın Telegram ID-lerin útir menen ajıratıp jazıń.")
    ids = tuple(dict.fromkeys(int(part) for part in raw_admins.split(",")))
    if any(uid >= 2**52 for uid in ids) or (len(ids) > 1 and 0 in ids):
        raise ValueError("ADMIN_ID ushın jeke Telegram ID-lerin tekseriń.")
    admin_id = ids[0]
    path = Path(os.environ.get("DATABASE_PATH", "data/aral_suwlari.sqlite3")).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return Settings(token=token, admin_id=admin_id, database_path=path.resolve(), additional_admin_ids=ids[1:])
