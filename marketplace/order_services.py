import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from wallet.models import Transaction, Wallet
from wallet.services import record_platform_sale

from .models import SupplierOffer, SupplierOrder
from .supplier_api import (
    SupplierConnectionError,
    place_flashx_order,
    redact_rental_credentials,
)


logger = logging.getLogger(__name__)
SUPPLIER_BALANCE_RETRY_INTERVAL = timedelta(seconds=5)


def _is_insufficient_supplier_balance(message):
    message = message.casefold()
    return any(
        phrase in message
        for phrase in (
            "insufficient balance",
            "insufficient funds",
            "not enough balance",
            "balance is not enough",
            "balance too low",
        )
    )


def _supplier_balance_status_message(message):
    return (
        f"{SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX} {message}"
    )


@transaction.atomic
def complete_supplier_order(
    order_id,
    reviewer=None,
    note="",
    allow_open=False,
    allow_submitting=False,
    provider_reference="",
    rental_username="",
    rental_password="",
    rental_expires_at=None,
):
    order = SupplierOrder.objects.select_for_update().select_related(
        "transaction",
        "offer",
    ).get(pk=order_id)
    allowed_statuses = (SupplierOrder.Status.PROCESSING,)
    if allow_open:
        allowed_statuses = (
            SupplierOrder.Status.QUEUED,
            SupplierOrder.Status.SUBMITTING,
            SupplierOrder.Status.PROCESSING,
        )
    elif allow_submitting:
        allowed_statuses = (
            SupplierOrder.Status.SUBMITTING,
            SupplierOrder.Status.PROCESSING,
        )
    if order.status not in allowed_statuses:
        return False

    supplier_transaction = Transaction.objects.select_for_update().get(
        pk=order.transaction_id,
    )
    if supplier_transaction.status != Transaction.Status.PENDING:
        raise RuntimeError("Supplier order and wallet transaction statuses do not match.")

    record_platform_sale(
        supplier_transaction.amount,
        order.offer.name,
        supplier_transaction.reference,
    )
    supplier_transaction.status = Transaction.Status.COMPLETED
    supplier_transaction.save(update_fields=("status",))
    order.status = SupplierOrder.Status.COMPLETED
    order.reviewed_by = reviewer
    order.reviewed_at = timezone.now() if reviewer else None
    order.review_note = note.strip()[:255]
    order.status_message = (
        "Manually confirmed with the distributor."
        if allow_open
        else (
            "Automatically completed after supplier confirmation."
            if reviewer is None
            else "Marked successful after supplier review."
        )
    )
    if provider_reference:
        order.provider_reference = provider_reference[:128]
    if rental_username and rental_password:
        order.set_provider_login(
            rental_username,
            rental_password,
            rental_expires_at,
        )
    order.save(update_fields=(
        "status",
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "status_message",
        "provider_reference",
        "provider_login_username",
        "provider_login_password_encrypted",
        "provider_login_expires_at",
        "updated_at",
    ))
    return True


@transaction.atomic
def fail_supplier_order(
    order_id,
    reviewer=None,
    note="",
    allow_queued=False,
    allow_submitting=False,
    allow_open=False,
    provider_reference="",
):
    order = SupplierOrder.objects.select_for_update().get(pk=order_id)
    allowed_statuses = (SupplierOrder.Status.PROCESSING,)
    if allow_open:
        allowed_statuses = (
            SupplierOrder.Status.QUEUED,
            SupplierOrder.Status.SUBMITTING,
            SupplierOrder.Status.PROCESSING,
        )
    elif allow_queued:
        allowed_statuses += (SupplierOrder.Status.QUEUED,)
    if allow_submitting:
        allowed_statuses += (SupplierOrder.Status.SUBMITTING,)
    if order.status not in allowed_statuses:
        return False

    supplier_transaction = Transaction.objects.select_for_update().get(
        pk=order.transaction_id,
    )
    if supplier_transaction.status != Transaction.Status.PENDING:
        raise RuntimeError("Supplier order and wallet transaction statuses do not match.")

    wallet = Wallet.objects.select_for_update().get(pk=supplier_transaction.wallet_id)
    wallet.balance += supplier_transaction.amount
    wallet.save(update_fields=("balance", "updated_at"))
    Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.Type.REFUND,
        amount=supplier_transaction.amount,
        status=Transaction.Status.COMPLETED,
        description=f"Refund for failed supplier order {supplier_transaction.reference}",
        reference=f"REF-{supplier_transaction.reference}",
    )
    supplier_transaction.status = Transaction.Status.FAILED
    supplier_transaction.save(update_fields=("status",))
    order.status = SupplierOrder.Status.FAILED
    order.reviewed_by = reviewer
    order.reviewed_at = timezone.now() if reviewer else None
    order.review_note = note.strip()[:255]
    order.status_message = (
        note.strip()[:255]
        or "Supplier reported failure; payment refunded."
    )
    if provider_reference:
        order.provider_reference = provider_reference[:128]
    order.save(update_fields=(
        "status",
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "status_message",
        "provider_reference",
        "updated_at",
    ))
    return True


@transaction.atomic
def mark_supplier_order_processing(order_id, message="", provider_reference=""):
    order = SupplierOrder.objects.select_for_update().get(pk=order_id)
    if order.status not in (
        SupplierOrder.Status.SUBMITTING,
        SupplierOrder.Status.PROCESSING,
    ):
        return False
    order.status = SupplierOrder.Status.PROCESSING
    if message:
        order.status_message = message.strip()[:255]
    if provider_reference:
        order.provider_reference = provider_reference[:128]
    order.save(update_fields=(
        "status",
        "status_message",
        "provider_reference",
        "updated_at",
    ))
    return True


@transaction.atomic
def queue_supplier_order_retry(order_id):
    order = SupplierOrder.objects.select_for_update().get(pk=order_id)
    if (
        order.status != SupplierOrder.Status.PROCESSING
        or not order.supplier_balance_insufficient
    ):
        return False

    order.status = SupplierOrder.Status.QUEUED
    order.scheduled_at = timezone.now()
    order.status_message = "Retry queued after supplier balance top-up."
    order.save(update_fields=("status", "scheduled_at", "status_message", "updated_at"))
    return True


def _process_claimed_supplier_order(order_id):
    order = SupplierOrder.objects.select_related(
        "supplier",
        "offer",
        "transaction",
    ).get(pk=order_id)
    try:
        result = place_flashx_order(
            order.supplier,
            order.offer.offer_type,
            order.offer.service_id,
            order.transaction.customer_email,
        )
    except SupplierConnectionError as error:
        error_message = str(error)
        if order.offer.offer_type == SupplierOffer.OfferType.RENTAL:
            error_message = redact_rental_credentials(error_message)
        status_message = (
            _supplier_balance_status_message(error_message)
            if _is_insufficient_supplier_balance(error_message)
            else (
                f"FlashX rental response needs staff review: {error_message}"
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else f"Supplier submission needs review: {error_message}"
            )
        )
        mark_supplier_order_processing(order.pk, status_message)
        return

    safe_result_message = (
        redact_rental_credentials(result.message)
        if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
        else result.message
    )
    if _is_insufficient_supplier_balance(safe_result_message):
        status_message = _supplier_balance_status_message(safe_result_message)
    elif result.status == "success":
        complete_supplier_order(
            order.pk,
            note=(
                ""
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else result.message
            ),
            allow_submitting=True,
            provider_reference=result.provider_reference,
            rental_username=(
                result.rental_username
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else ""
            ),
            rental_password=(
                result.rental_password
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else ""
            ),
            rental_expires_at=(
                result.rental_expires_at
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else None
            ),
        )
        return
    elif result.status == "failed":
        fail_supplier_order(
            order.pk,
            note=(
                "FlashX could not complete the rental; payment refunded."
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else result.message or "Supplier reported failure; payment refunded."
            ),
            allow_submitting=True,
            provider_reference=result.provider_reference,
        )
        return
    else:
        status_message = (
            "FlashX is still processing the rental."
            if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
            else result.message or "Supplier is still processing the order."
        )
    mark_supplier_order_processing(
        order.pk,
        status_message,
        result.provider_reference,
    )


def submit_supplier_order_now(order_id):
    order = SupplierOrder.objects.get(pk=order_id)
    if order.status != SupplierOrder.Status.SUBMITTING:
        raise ValueError("Only submitting supplier orders can be sent to the API.")
    _process_claimed_supplier_order(order_id)
    order.refresh_from_db()
    return order


def process_due_supplier_orders(batch_size=25):
    now = timezone.now()
    SupplierOrder.objects.filter(
        status=SupplierOrder.Status.SUBMITTING,
        submitted_at__lte=now - timedelta(minutes=2),
    ).update(
        status=SupplierOrder.Status.PROCESSING,
        status_message="Submission status is unknown. Manual supplier review is required.",
        updated_at=now,
    )

    retry_before = now - SUPPLIER_BALANCE_RETRY_INTERVAL
    insufficient_order_ids = list(
        SupplierOrder.objects.filter(
            status=SupplierOrder.Status.PROCESSING,
            status_message__startswith=(
                SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX
            ),
            updated_at__lte=retry_before,
        ).order_by("updated_at").values_list("pk", flat=True)[:batch_size]
    )
    for order_id in insufficient_order_ids:
        SupplierOrder.objects.filter(
            pk=order_id,
            status=SupplierOrder.Status.PROCESSING,
            status_message__startswith=(
                SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX
            ),
            updated_at__lte=retry_before,
        ).update(
            status=SupplierOrder.Status.QUEUED,
            scheduled_at=now,
            status_message=(
                f"{SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX} "
                "Automatic retry queued."
            ),
            updated_at=now,
        )

    due_order_ids = list(
        SupplierOrder.objects.filter(
            status=SupplierOrder.Status.QUEUED,
            scheduled_at__lte=now,
        ).order_by("scheduled_at").values_list("pk", flat=True)[:batch_size]
    )
    for order_id in due_order_ids:
        claimed = SupplierOrder.objects.filter(
            pk=order_id,
            status=SupplierOrder.Status.QUEUED,
            scheduled_at__lte=now,
        ).update(
            status=SupplierOrder.Status.SUBMITTING,
            submitted_at=now,
            updated_at=now,
        )
        if not claimed:
            continue
        try:
            _process_claimed_supplier_order(order_id)
        except Exception:
            logger.exception(
                "Unexpected error while processing supplier order %s; "
                "leaving it for manual review.",
                order_id,
            )
            mark_supplier_order_processing(
                order_id,
                "Supplier response could not be confirmed. Manual review is required.",
            )
    return len(due_order_ids)
