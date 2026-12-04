"""Manual payment selection and bank-transfer verification."""
from telegram import InlineKeyboardButton

CARD_DETAILS = "9860 0609 0486 2285 · Filatov Raxim"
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
        text += f"\n💳 {CARD_DETAILS}\nСумманы жеткериўши менен анықласып, усы картаға өткериң."
    return text


def verification_buttons(order, order_id):
    if order["payment_method"] == "card" and not order["payment_verified_by"]:
        return [[InlineKeyboardButton("💳 Ақша түскенин тастыйықлаў", callback_data=f"bank:{order_id}")]]
    return []
