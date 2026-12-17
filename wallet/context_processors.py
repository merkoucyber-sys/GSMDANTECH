from decimal import Decimal, InvalidOperation

from .currencies import convert_usdt
from .forms import AddFundsForm
from .models import Wallet


def low_balance_prompt(request):
    purchase = request.session.pop("low_balance_purchase", None)
    if not isinstance(purchase, dict) or not request.user.is_authenticated:
        return {}

    try:
        price = Decimal(purchase["price"]).quantize(Decimal("0.01"))
    except (KeyError, InvalidOperation, TypeError, ValueError):
        return {}

    wallet = Wallet.objects.get_or_create(user=request.user)[0]
    shortfall = price - wallet.balance
    if shortfall <= 0:
        return {}

    currency = request.user.display_currency
    return {
        "low_balance_purchase": {
            "name": purchase.get("name", "this service"),
            "price": convert_usdt(price, currency),
            "currency": currency,
            "balance": convert_usdt(wallet.balance, currency),
            "ledger_balance": wallet.balance,
            "shortfall": shortfall,
            "top_up_amount": max(shortfall, Decimal("1.00")),
        },
        "low_balance_payment_methods": AddFundsForm().fields["provider"].choices,
    }
