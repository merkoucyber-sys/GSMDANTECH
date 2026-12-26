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


def admin_notification_counts(request):
    if not request.user.is_authenticated or not request.user.is_staff:
        return {}

    from marketplace.models import SupplierOrder
    from .models import ManualDepositClaim, Payment

    incoming_orders = SupplierOrder.objects.filter(
        status__in=(
            SupplierOrder.Status.QUEUED,
            SupplierOrder.Status.SUBMITTING,
            SupplierOrder.Status.PROCESSING,
        )
    ).count()
    insufficient_orders = SupplierOrder.objects.filter(
        status__in=(
            SupplierOrder.Status.QUEUED,
            SupplierOrder.Status.SUBMITTING,
            SupplierOrder.Status.PROCESSING,
        ),
        status_message__startswith=SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX,
    ).count()
    pending_manual_topups = ManualDepositClaim.objects.filter(
        status=ManualDepositClaim.Status.PENDING,
    ).count()
    pending_payments = Payment.objects.filter(
        status__in=(Payment.Status.PENDING, Payment.Status.VERIFYING),
    ).count()

    return {
        "admin_incoming_order_count": incoming_orders,
        "admin_insufficient_order_count": insufficient_orders,
        "admin_topup_count": pending_manual_topups + pending_payments,
    }
