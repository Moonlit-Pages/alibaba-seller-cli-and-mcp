from decimal import Decimal, InvalidOperation
import re


def amount(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid decimal amount")
    if not d.is_finite():
        raise ValueError("invalid decimal amount")
    return d


def currency(value):
    value = str(value or "").upper()
    if not re.fullmatch(r"[A-Z]{3}", value):
        raise ValueError("invalid ISO 4217 currency code")
    return value


def total(items, shipping):
    currencies = {currency(x.get("currency")) for x in items} | {
        currency(shipping.get("currency"))
    }
    if len(currencies) != 1:
        raise ValueError("mixed currencies")
    value = amount(shipping.get("amount", "0"))
    if value < 0:
        raise ValueError("negative shipping fee")
    for x in items:
        qty = amount(x.get("qty"))
        price = amount(x.get("unit_price"))
        if qty <= 0 or price < 0:
            raise ValueError("quantity and price out of range")
        value += qty * price
    return {"amount": format(value, "f"), "currency": currencies.pop()}
