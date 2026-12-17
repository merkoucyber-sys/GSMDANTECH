import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from wallet.models import Transaction, Wallet
from wallet.services import record_platform_sale

from .models import SupplierOrder
from .supplier_api import SupplierConnectionError, place_flashx_order


logger = logging.getLogger(__name__)


@transaction.atomic
def complete_supplier_order(order_id, reviewer=None, note="", allow_open=False):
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
        else "Marked successful after supplier review."
    )
    order.save(update_fields=(
        "status",
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "status_message",
        "updated_at",
    ))
    return True


@transaction.atomic
def fail_supplier_order(order_id, reviewer=None, note=""):
    order = SupplierOrder.objects.select_for_update().get(pk=order_id)
    if order.status != SupplierOrder.Status.PROCESSING:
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
    order.status_message = note.strip()[:255]
    order.save(update_fields=(
        "status",
        "reviewed_by",
        "reviewed_at",
        "review_note",
        "status_message",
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
        mark_supplier_order_processing(
            order.pk,
            f"Supplier submission needs review: {error}",
        )
        return

    if result.status == "success":
        status_message = result.message or "Supplier reported success; awaiting staff review."
    elif result.status == "failed":
        status_message = result.message or "Supplier reported failure; awaiting staff review."
    else:
        status_message = result.message or "Supplier is processing; awaiting staff review."
    mark_supplier_order_processing(
        order.pk,
        status_message,
        result.provider_reference,
    )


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
