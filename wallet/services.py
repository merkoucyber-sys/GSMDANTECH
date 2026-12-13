from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from .models import ManualDepositClaim, Transaction, Wallet


@transaction.atomic
def approve_manual_deposit_claim(claim_id, reviewer):
    claim = ManualDepositClaim.objects.select_for_update().get(pk=claim_id)
    if claim.status != ManualDepositClaim.Status.PENDING:
        return False

    wallet = Wallet.objects.select_for_update().get(pk=claim.wallet_id)
    wallet.balance += claim.amount
    wallet.save(update_fields=["balance", "updated_at"])
    Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.Type.DEPOSIT,
        amount=claim.amount,
        description=f"Manual deposit via {claim.get_method_display()}",
        reference=f"MANUAL-{claim.reference.hex}",
        status=Transaction.Status.COMPLETED,
    )
    claim.status = ManualDepositClaim.Status.APPROVED
    claim.reviewed_by = reviewer
    claim.reviewed_at = timezone.now()
    claim.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    return True


@transaction.atomic
def reject_manual_deposit_claim(claim_id, reviewer, note=""):
    claim = ManualDepositClaim.objects.select_for_update().get(pk=claim_id)
    if claim.status != ManualDepositClaim.Status.PENDING:
        return False
    claim.status = ManualDepositClaim.Status.REJECTED
    claim.reviewed_by = reviewer
    claim.reviewed_at = timezone.now()
    claim.review_note = note.strip()[:255]
    claim.save(update_fields=[
        "status",
        "reviewed_by",
        "reviewed_at",
        "review_note",
    ])
    return True


def record_platform_sale(amount, description, source_reference):
    User = get_user_model()
    owner_email = settings.PLATFORM_OWNER_EMAIL
    if owner_email:
        try:
            owner = User.objects.get(
                is_superuser=True,
                is_active=True,
                email__iexact=owner_email,
            )
        except User.DoesNotExist as error:
            raise ImproperlyConfigured(
                "DANTECH_PLATFORM_OWNER_EMAIL must match an active superuser account."
            ) from error
        except User.MultipleObjectsReturned as error:
            raise ImproperlyConfigured(
                "DANTECH_PLATFORM_OWNER_EMAIL must uniquely identify one superuser account."
            ) from error
    else:
        try:
            owner = User.objects.get(is_superuser=True, is_active=True)
        except User.DoesNotExist as error:
            raise ImproperlyConfigured(
                "An active superuser account is required to receive tool sale income."
            ) from error
        except User.MultipleObjectsReturned as error:
            raise ImproperlyConfigured(
                "Set DANTECH_PLATFORM_OWNER_EMAIL to the active superuser account that receives tool sale income."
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
