import logging
import secrets
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from wallet.models import Transaction, Wallet
from wallet.services import record_platform_sale

from .models import Supplier, SupplierOffer, SupplierOrder
from .supplier_api import (
    SupplierConnectionError,
    check_configured_rest_order,
    check_flashx_order,
    place_configured_rest_order,
    place_dhru_fusion_order,
    place_flashx_order,
    redact_rental_credentials,
)


logger = logging.getLogger(__name__)
SUPPLIER_BALANCE_RETRY_INTERVAL = timedelta(seconds=5)
SUPPLIER_STATUS_POLL_INTERVAL = timedelta(seconds=30)


class InsufficientWalletBalance(Exception):
    def __init__(self, available, required):
        self.available = available
        self.required = required
        super().__init__("Insufficient wallet balance.")


class IdempotencyKeyConflict(Exception):
    pass


class SupplierOfferUnavailable(Exception):
    pass


def create_supplier_order(
    user,
    offer,
    customer_email="",
    idempotency_key_hash="",
    request_fingerprint="",
):
    if not offer.is_active or not offer.supplier.is_active:
        raise SupplierOfferUnavailable("This supplier offer is not available.")
    if (
        offer.supplier.integration_type == Supplier.IntegrationType.DHRU_FUSION
        and offer.offer_type not in (
            SupplierOffer.OfferType.ACTIVATION,
            SupplierOffer.OfferType.LICENSE,
        )
    ) or (
        offer.supplier.integration_type == Supplier.IntegrationType.REST
        and not offer.supplier.api_config
        and offer.offer_type == SupplierOffer.OfferType.LICENSE
    ):
        raise SupplierOfferUnavailable(
            "This offer type is not supported by the supplier API."
        )
    if offer.requires_registered_email and not customer_email:
        raise SupplierOfferUnavailable(
            "A valid service-provider email is required for this offer."
        )

    amount = offer.price.quantize(Decimal("0.01"))
    if amount < Decimal("0.01"):
        raise SupplierOfferUnavailable("This supplier offer has an invalid price.")

    submitted_at = timezone.now()
    with transaction.atomic():
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=user)
        if idempotency_key_hash:
            existing = (
                Transaction.objects.select_related("supplier_order")
                .filter(
                    wallet=wallet,
                    api_idempotency_key_hash=idempotency_key_hash,
                )
                .first()
            )
            if existing:
                if existing.api_request_fingerprint != request_fingerprint:
                    raise IdempotencyKeyConflict(
                        "This Idempotency-Key was already used for a different request."
                    )
                return existing.supplier_order, False

        if wallet.balance < amount:
            raise InsufficientWalletBalance(wallet.balance, amount)

        wallet.balance -= amount
        wallet.save(update_fields=("balance", "updated_at"))
        is_activation = offer.offer_type == SupplierOffer.OfferType.ACTIVATION
        supplier_transaction = Transaction.objects.create(
            wallet=wallet,
            transaction_type=(
                Transaction.Type.ACTIVATION
                if is_activation
                else (
                    Transaction.Type.RENTAL
                    if offer.offer_type == SupplierOffer.OfferType.RENTAL
                    else (
                        Transaction.Type.LICENSE
                        if offer.offer_type == SupplierOffer.OfferType.LICENSE
                        else Transaction.Type.CREDITS
                    )
                )
            ),
            amount=amount,
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference=f"SUP-{secrets.token_hex(8).upper()}",
            customer_email=customer_email,
            api_idempotency_key_hash=idempotency_key_hash,
            api_request_fingerprint=request_fingerprint,
        )
        manual_fulfillment = (
            offer.supplier.integration_type == Supplier.IntegrationType.MANUAL
        )
        supplier_order = SupplierOrder.objects.create(
            transaction=supplier_transaction,
            supplier=offer.supplier,
            offer=offer,
            status=(
                SupplierOrder.Status.PROCESSING
                if manual_fulfillment
                else SupplierOrder.Status.SUBMITTING
            ),
            scheduled_at=submitted_at,
            submitted_at=None if manual_fulfillment else submitted_at,
            status_message=(
                "Awaiting manual fulfillment by staff."
                if manual_fulfillment
                else "Submitting order directly to the supplier API."
            ),
        )

    if not manual_fulfillment:
        supplier_order = submit_supplier_order_now(supplier_order.pk)
    return supplier_order, True


def _is_insufficient_supplier_balance(message):
    message = message.casefold()
    return any(
        phrase in message
        for phrase in (
            "insufficient balance",
            "insufficient funds",
            "insufficient credits",
            "not enough balance",
            "not enough credits",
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
    login_username="",
    login_password="",
    login_expires_at=None,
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
    if login_username and login_password:
        order.set_provider_login(
            login_username,
            login_password,
            login_expires_at,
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
        if order.supplier.integration_type == Supplier.IntegrationType.DHRU_FUSION:
            if order.offer.offer_type not in (
                SupplierOffer.OfferType.ACTIVATION,
                SupplierOffer.OfferType.LICENSE,
            ):
                raise SupplierConnectionError(
                    "Dhru Fusion currently supports activation and license offers only."
                )
            result = place_dhru_fusion_order(
                order.supplier,
                order.offer.service_id,
                order.transaction.customer_email,
            )
        elif order.supplier.api_config:
            result = place_configured_rest_order(
                order.supplier,
                order.offer.offer_type,
                order.offer.service_id,
                order.transaction.customer_email,
                order.transaction.reference,
            )
        else:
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
                f"Supplier rental response needs staff review: {error_message}"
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
        rental_username = getattr(result, "rental_username", "")
        login_username = (
            rental_username
            if isinstance(rental_username, str)
            else getattr(result, "login_username", "")
        )
        if not isinstance(login_username, str):
            login_username = ""
        rental_password = getattr(result, "rental_password", "")
        login_password = (
            rental_password
            if isinstance(rental_password, str)
            else getattr(result, "login_password", "")
        )
        if not isinstance(login_password, str):
            login_password = ""
        rental_expires_at = getattr(result, "rental_expires_at", None)
        login_expires_at = (
            rental_expires_at
            if isinstance(rental_expires_at, datetime)
            else getattr(result, "login_expires_at", None)
        )
        if not isinstance(login_expires_at, datetime):
            login_expires_at = None
        if (
            order.supplier.api_config
            and order.offer.offer_type in (
                SupplierOffer.OfferType.RENTAL,
                SupplierOffer.OfferType.LICENSE,
            )
            and not (login_username and login_password)
        ):
            mark_supplier_order_processing(
                order.pk,
                "Supplier confirmed the order without returning usable login details. "
                "Staff review is required.",
                result.provider_reference,
            )
            return
        complete_supplier_order(
            order.pk,
            note=(
                ""
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else result.message
            ),
            allow_submitting=True,
            provider_reference=result.provider_reference,
            login_username=login_username,
            login_password=login_password,
            login_expires_at=login_expires_at,
        )
        return
    elif result.status == "failed":
        fail_supplier_order(
            order.pk,
            note=(
                "Supplier could not complete the rental; payment refunded."
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else result.message or "Supplier reported failure; payment refunded."
            ),
            allow_submitting=True,
            provider_reference=result.provider_reference,
        )
        return
    else:
        status_message = (
            "Supplier is still processing the rental."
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


def _poll_supplier_order_status(order_id):
    order = SupplierOrder.objects.select_related(
        "supplier",
        "offer",
        "transaction",
    ).get(pk=order_id)
    uses_flashx = (
        order.supplier.integration_type == Supplier.IntegrationType.REST
        and not order.supplier.api_config
    )
    if (
        order.status != SupplierOrder.Status.PROCESSING
        or not (
            order.supplier.has_configured_order_status_api
            or uses_flashx
        )
        or not order.provider_reference
    ):
        return False

    try:
        if order.supplier.api_config:
            result = check_configured_rest_order(order.supplier, order)
        else:
            result = check_flashx_order(order.supplier, order)
    except SupplierConnectionError as error:
        message = str(error)
        if order.offer.offer_type == SupplierOffer.OfferType.RENTAL:
            message = redact_rental_credentials(message)
        mark_supplier_order_processing(
            order.pk,
            f"Automatic supplier status check failed: {message}",
            order.provider_reference,
        )
        return True

    safe_message = (
        redact_rental_credentials(result.message)
        if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
        else result.message
    )
    if result.status == "success":
        needs_login = order.offer.offer_type in (
            SupplierOffer.OfferType.RENTAL,
            SupplierOffer.OfferType.LICENSE,
        )
        if needs_login and not (result.login_username and result.login_password):
            mark_supplier_order_processing(
                order.pk,
                "Supplier confirmed the order without returning usable login details. "
                "Staff review is required.",
                result.provider_reference,
            )
            return True
        complete_supplier_order(
            order.pk,
            note=safe_message,
            provider_reference=result.provider_reference,
            login_username=result.login_username,
            login_password=result.login_password,
            login_expires_at=result.login_expires_at,
        )
    elif result.status == "failed":
        fail_supplier_order(
            order.pk,
            note=(
                "Supplier could not complete the rental; payment refunded."
                if order.offer.offer_type == SupplierOffer.OfferType.RENTAL
                else safe_message or "Supplier reported failure; payment refunded."
            ),
            provider_reference=result.provider_reference,
        )
    else:
        mark_supplier_order_processing(
            order.pk,
            safe_message or "Supplier is still processing the order.",
            result.provider_reference,
        )
    return True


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

    status_supplier_ids = [
        supplier.pk
        for supplier in Supplier.objects.filter(
            integration_type=Supplier.IntegrationType.REST,
            is_active=True,
        )
        if supplier.has_configured_order_status_api or not supplier.api_config
    ]
    status_order_ids = list(
        SupplierOrder.objects.filter(
            supplier_id__in=status_supplier_ids,
            status=SupplierOrder.Status.PROCESSING,
            provider_reference__gt="",
            updated_at__lte=now - SUPPLIER_STATUS_POLL_INTERVAL,
        ).order_by("updated_at").values_list("pk", flat=True)[:batch_size]
    )
    for order_id in status_order_ids:
        try:
            _poll_supplier_order_status(order_id)
        except Exception:
            logger.exception(
                "Unexpected error while checking supplier order %s; "
                "leaving it for manual review.",
                order_id,
            )
            mark_supplier_order_processing(
                order_id,
                "Supplier status could not be confirmed. Manual review is required.",
            )
    return len(due_order_ids) + len(status_order_ids)
