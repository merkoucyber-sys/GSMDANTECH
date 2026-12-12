from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.conf import settings

from .models import ExchangeRate


SUPPORTED_CURRENCIES = ("USDT", "KES", "USD", "UGX", "TZS")


def exchange_rate_for(currency):
    currency = (currency or "USDT").upper()
    if currency == "USDT":
        return Decimal("1")

    rate = ExchangeRate.objects.filter(currency=currency).values_list(
        "units_per_usdt",
        flat=True,
    ).first()
    if rate is not None:
        return rate

    if currency == "KES":
        configured_rate = getattr(settings, "PAYMENT_KES_PER_USDT", "")
        try:
            rate = Decimal(configured_rate)
        except (InvalidOperation, TypeError, ValueError):
            return None
        return rate if rate.is_finite() and rate > 0 else None
    if currency == "USD":
        return Decimal("1")
    return None


def available_display_currencies():
    currencies = ["USDT"]
    for currency in SUPPORTED_CURRENCIES[1:]:
        if exchange_rate_for(currency) is not None:
            currencies.append(currency)
    return currencies


def display_rates():
    return [
        {
            "currency": currency,
            "rate": exchange_rate_for(currency),
        }
        for currency in available_display_currencies()
    ]


def convert_usdt(amount, currency):
    rate = exchange_rate_for(currency)
    if rate is None:
        raise ValueError(f"No exchange rate is configured for {currency}.")
    return (Decimal(amount) * rate).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
