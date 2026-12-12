from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured

from .models import Transaction, Wallet


def record_platform_sale(amount, description, source_reference):
    User = get_user_model()
    try:
        owner = User.objects.get(is_superuser=True)
    except User.DoesNotExist as error:
        raise ImproperlyConfigured(
            "A superuser account is required to receive tool sale income."
        ) from error
    except User.MultipleObjectsReturned as error:
        raise ImproperlyConfigured(
            "Only one superuser account can receive tool sale income."
        ) from error

    wallet, _ = Wallet.objects.select_for_update().get_or_create(user=owner)
    wallet.balance += amount
    wallet.save(update_fields=["balance", "updated_at"])
    return Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.Type.SALE_INCOME,
        amount=amount,
        description=f"Sale income: {description}",
        reference=f"SALE-{source_reference}",
        status=Transaction.Status.COMPLETED,
    )
