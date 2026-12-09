"""Manual payment selection and bank-transfer verification."""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from telegram import InlineKeyboardButton

CARD_DETAILS = "9860 0609 0486 2285 · Filatov Raxim"
WATER_RATE = 400
BOTTLE_PRICES = (0, 60000, 40000)
MIN_LITERS = 20
CARD_NUMBER, CARD_OWNER = CARD_DETAILS.split(" · ")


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


def customer_payment(order):
    text = "Төлем: " + payment_text(order)
    if order["payment_method"] == "card" and not order["payment_verified_by"]:
        text += f"\n💳 {CARD_DETAILS}\nУсы картаға өткериң."
    return text


def verification_buttons(order, order_id):
    if order["payment_method"] == "card" and not order["payment_verified_by"]:
        return [[InlineKeyboardButton("💳 Ақша түскенин тастыйықлаў", callback_data=f"bank:{order_id}")]]
    return []
