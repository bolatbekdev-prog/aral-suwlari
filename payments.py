"""Manual payment selection, HUMO/VISA card management, and bank-transfer verification."""
import os
import re
import time
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

CARD_DETAILS = os.environ.get("CARD_DETAILS", "9860 0609 0486 2285 · Filatov Raxim").strip()
WATER_RATE = 500
BOTTLE_PRICES = (0, 60000, 40000)
MIN_LITERS = 20
if " · " in CARD_DETAILS:
    CARD_NUMBER, CARD_OWNER = CARD_DETAILS.split(" · ", 1)
else:
    CARD_NUMBER, CARD_OWNER = CARD_DETAILS, ""

CARD_NETWORKS = ("HUMO", "VISA", "UZCARD")


def normalize_card_number(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) != 16:
        raise ValueError("Karta raqami 16 ta raqamdan iborat bo'lishi kerak.")
    return " ".join(digits[i:i + 4] for i in range(0, 16, 4))


def detect_network(number: str) -> str:
    digits = re.sub(r"\D", "", number or "")
    if digits.startswith("9860"):
        return "HUMO"
    if digits.startswith("4"):
        return "VISA"
    if digits.startswith("8600") or digits.startswith("5614"):
        return "UZCARD"
    return "HUMO"


def init_payment_cards(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS payment_cards (
            network TEXT PRIMARY KEY CHECK (network IN ('HUMO', 'VISA', 'UZCARD')),
            number TEXT NOT NULL,
            owner TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            updated_at REAL NOT NULL
        )
    """)
    existing = db.execute("SELECT COUNT(*) FROM payment_cards").fetchone()[0]
    if not existing and CARD_NUMBER:
        digits = re.sub(r"\D", "", CARD_NUMBER)
        if len(digits) == 16:
            formatted = " ".join(digits[i:i + 4] for i in range(0, 16, 4))
            db.execute(
                "INSERT OR IGNORE INTO payment_cards(network, number, owner, active, updated_at) VALUES(?,?,?,?,?)",
                (detect_network(formatted), formatted, CARD_OWNER, 1, time.time()),
            )
    db.commit()


def get_active_cards(db) -> list[dict]:
    try:
        rows = db.execute(
            "SELECT network, number, owner, active, updated_at FROM payment_cards WHERE active=1 ORDER BY network"
        ).fetchall()
        if rows:
            return [dict(r) for r in rows]
    except Exception:
        pass
    return [{"network": detect_network(CARD_NUMBER), "number": CARD_NUMBER, "owner": CARD_OWNER, "active": 1}]


def get_all_cards(db) -> list[dict]:
    try:
        rows = db.execute(
            "SELECT network, number, owner, active, updated_at FROM payment_cards ORDER BY network"
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return get_active_cards(db)


def upsert_payment_card(db, network: str, number: str, owner: str, active: bool = True) -> dict:
    net = (network or "").strip().upper()
    if net not in CARD_NETWORKS:
        raise ValueError("Karta turi faqat HUMO, VISA yoki UZCARD bo'lishi mumkin.")
    formatted = normalize_card_number(number)
    clean_owner = (owner or "").strip()[:120]
    if len(clean_owner) < 2:
        raise ValueError("Karta egasining ismini kiriting.")
    now = time.time()
    with db:
        db.execute(
            """INSERT INTO payment_cards(network, number, owner, active, updated_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(network) DO UPDATE SET
                 number=excluded.number, owner=excluded.owner,
                 active=excluded.active, updated_at=excluded.updated_at""",
            (net, formatted, clean_owner, 1 if active else 0, now),
        )
    return {"network": net, "number": formatted, "owner": clean_owner, "active": 1 if active else 0, "updated_at": now}


def order_price(liters, bottle, count=None):
    volume = Decimal(str(liters))
    if not volume.is_finite() or not MIN_LITERS <= volume <= 999999:
        raise ValueError("Invalid volume")
    if bottle not in range(3):
        raise ValueError("Invalid bottle")
    if count is None:
        count = int((volume / 20).to_integral_value(rounding=ROUND_CEILING)) if bottle else 0
    if type(count) is not int or not (1 <= count <= 50000 if bottle else count == 0):
        raise ValueError("Invalid bottle count")
    water = int((volume * WATER_RATE).to_integral_value(rounding=ROUND_HALF_UP))
    return count, water, count * BOTTLE_PRICES[bottle]


METHODS = {"cash": "Нақ пул", "card": "Пластик карта"}


def payment_text(order):
    method = order["payment_method"]
    if method != "card":
        return METHODS.get(method, "Көрсетилмеген")
    state = "тастыйықланды" if order["payment_verified_by"] else "тастыйықлаў күтилип атыр"
    return f"{METHODS[method]} · {state}"


def customer_payment(order, db=None):
    text = "Төлем: " + payment_text(order)
    if order["payment_method"] == "card" and not order["payment_verified_by"]:
        if db is not None:
            cards = get_active_cards(db)
            card_lines = "\n".join(f"💳 {c['network']}: {c['number']} · {c['owner']}" for c in cards)
        else:
            card_lines = f"💳 {CARD_DETAILS}"
        text += f"\n{card_lines}\nЧекти усы чатқа #{order['id']} деп жазып жибериң."
    return text


def verification_buttons(order, order_id):
    return []
