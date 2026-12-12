from django.db.models import Count
from django.db.models import Q
from django.utils import timezone

from .models import CreditBalance, Rental, ResellerPrice, ToolAccessAccount, ToolProduct
from wallet.currencies import convert_usdt


def expire_tool_accounts():
    today = timezone.localdate()
    now = timezone.now()
    Rental.objects.filter(
        status=Rental.Status.ACTIVE,
    ).filter(
        Q(expires_at__lte=now)
        | Q(expires_at__isnull=True, end_date__lt=today)
    ).update(status=Rental.Status.COMPLETED)
    return ToolAccessAccount.objects.filter(
        status=ToolAccessAccount.Status.ASSIGNED,
    ).filter(
        Q(expires_at_exact__lte=now)
        | Q(expires_at_exact__isnull=True, expires_at__lt=today)
    ).update(status=ToolAccessAccount.Status.ROTATION_REQUIRED)


def unexpired_rental_query():
    return Q(expires_at__gt=timezone.now()) | Q(
        expires_at__isnull=True,
        end_date__gte=timezone.localdate(),
    )


def tool_catalog_for_user(user):
    products = list(ToolProduct.objects.filter(is_active=True).select_related("supplier"))
    display_currency = (
        getattr(user, "display_currency", "USDT")
        if getattr(user, "role", None) == "reseller"
        else "USDT"
    )
    balances = {}
    reseller_prices = {}
    if user.is_authenticated:
        balances = {
            balance.product_id: balance.balance
            for balance in CreditBalance.objects.filter(user=user)
        }
        if getattr(user, "role", None) == "reseller":
            reseller_prices = {
                price.product_id: price
                for price in ResellerPrice.objects.filter(reseller=user)
            }
    available_accounts = dict(
        ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.AVAILABLE,
        )
        .values("tool_id")
        .annotate(account_count=Count("id"))
        .values_list("tool_id", "account_count")
    )
    for product in products:
        product.credits_owned = balances.get(product.pk, 0)
        product.available_account_count = available_accounts.get(product.pk, 0)
        reseller_price = reseller_prices.get(product.pk)
        product.display_rental_price = (
            reseller_price.rental_price_per_day
            if reseller_price
            else product.rental_price_per_day
        )
        product.display_credit_price = (
            reseller_price.credit_price if reseller_price else product.credit_price
        )
        product.display_currency = display_currency
        product.display_rental_price = convert_usdt(
            product.display_rental_price,
            display_currency,
        )
        product.display_credit_price = convert_usdt(
            product.display_credit_price,
            display_currency,
        )
    return products


def product_prices_for_user(user, product):
    if user.is_authenticated and getattr(user, "role", None) == "reseller":
        reseller_price = ResellerPrice.objects.filter(
            reseller=user,
            product=product,
        ).first()
        if reseller_price:
            return reseller_price.rental_price_per_day, reseller_price.credit_price
    return product.rental_price_per_day, product.credit_price
