import hashlib
import hmac
import json
from datetime import timedelta
from functools import wraps

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import validate_email
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from accounts.api_keys import hash_api_key
from accounts.models import ResellerAPIKey
from wallet.models import Wallet

from .api_config import public_api_base_url, reseller_api_is_enabled
from .forms import CreditPurchaseForm
from .models import SupplierOffer, SupplierOrder
from .order_services import (
    IdempotencyKeyConflict,
    InsufficientWalletBalance,
    SupplierOfferUnavailable,
    create_supplier_order,
)


def _api_error(code, message, status):
    return JsonResponse(
        {"error": {"code": code, "message": message}},
        status=status,
    )


def api_methods(*allowed_methods):
    def decorate(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method not in allowed_methods:
                response = _api_error(
                    "method_not_allowed",
                    f"Use one of these methods: {', '.join(allowed_methods)}.",
                    405,
                )
                response["Allow"] = ", ".join(allowed_methods)
                return response
            return view(request, *args, **kwargs)

        return wrapped

    return decorate


@api_methods("GET")
def api_docs(request):
    return render(request, "marketplace/api_docs.html", {
        "api_base_url": public_api_base_url(),
        "api_enabled": reseller_api_is_enabled(),
    })


def reseller_api_auth(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not reseller_api_is_enabled():
            return _api_error(
                "api_disabled",
                "The GSMDANTECH reseller API is temporarily disabled.",
                503,
            )
        authorization = request.headers.get("Authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if (
            not separator
            or scheme.casefold() != "bearer"
            or not token
            or token != token.strip()
            or len(token) > 100
            or not token.startswith("gsmd_")
        ):
            return _api_error(
                "authentication_required",
                "Send your reseller API key in the Authorization: Bearer header.",
                401,
            )

        try:
            key_hash = hash_api_key(token)
        except UnicodeEncodeError:
            return _api_error(
                "invalid_api_key",
                "The API key is invalid or revoked.",
                401,
            )
        api_key = (
            ResellerAPIKey.objects.select_related("user")
            .filter(key_hash=key_hash)
            .first()
        )
        if (
            not api_key
            or not hmac.compare_digest(api_key.key_hash, key_hash)
            or not api_key.user.is_active
        ):
            return _api_error(
                "invalid_api_key",
                "The API key is invalid or revoked.",
                401,
            )

        user_model = get_user_model()
        if (
            api_key.user.role != user_model.Role.RESELLER
            or api_key.user.is_staff
        ):
            return _api_error(
                "reseller_access_required",
                "This API is available to active reseller accounts only.",
                403,
            )

        now = timezone.now()
        if (
            api_key.last_used_at is None
            or api_key.last_used_at < now - timedelta(minutes=5)
        ):
            ResellerAPIKey.objects.filter(pk=api_key.pk).update(last_used_at=now)
        request.api_user = api_key.user
        return view(request, *args, **kwargs)

    return wrapped


def _serialize_offer(offer):
    return {
        "id": offer.pk,
        "name": offer.name,
        "type": offer.offer_type,
        "duration": offer.duration,
        "description": offer.description,
        "price": f"{offer.price:.2f}",
        "currency": "USDT",
        "requires_customer_email": offer.requires_registered_email,
    }


def _serialize_order(order):
    transaction_record = order.transaction
    result = {
        "id": order.pk,
        "reference": transaction_record.reference,
        "offer": {
            "id": order.offer_id,
            "name": order.offer.name,
            "type": order.offer.offer_type,
            "duration": order.offer.duration,
        },
        "status": order.status,
        "message": order.status_message,
        "amount": f"{transaction_record.amount:.2f}",
        "currency": "USDT",
        "customer_email": transaction_record.customer_email,
        "provider_reference": order.provider_reference,
        "created_at": transaction_record.created_at.isoformat(),
    }
    if order.status == SupplierOrder.Status.COMPLETED and order.has_provider_login:
        result["credentials"] = {
            "username": order.provider_login_username,
            "password": order.get_provider_login_password(),
            "expires_at": (
                order.provider_login_expires_at.isoformat()
                if order.provider_login_expires_at
                else None
            ),
        }
    return result


@csrf_exempt
@api_methods("GET")
@reseller_api_auth
def api_catalog(request):
    offers = SupplierOffer.objects.filter(
        is_active=True,
        supplier__is_active=True,
    ).select_related("supplier")
    return JsonResponse({
        "data": [_serialize_offer(offer) for offer in offers],
    })


@csrf_exempt
@api_methods("GET")
@reseller_api_auth
def api_wallet(request):
    wallet, _ = Wallet.objects.get_or_create(user=request.api_user)
    return JsonResponse({
        "data": {
            "balance": f"{wallet.balance:.2f}",
            "currency": "USDT",
            "updated_at": wallet.updated_at.isoformat(),
        },
    })


@csrf_exempt
@api_methods("GET", "POST")
@reseller_api_auth
def api_orders(request):
    if request.method == "GET":
        try:
            limit = int(request.GET.get("limit", "50"))
        except ValueError:
            return _api_error("invalid_limit", "limit must be an integer.", 400)
        if not 1 <= limit <= 100:
            return _api_error("invalid_limit", "limit must be between 1 and 100.", 400)

        orders = SupplierOrder.objects.filter(
            transaction__wallet__user=request.api_user,
        ).select_related(
            "transaction",
            "offer",
        )
        total = orders.count()
        try:
            data = [_serialize_order(order) for order in orders[:limit]]
        except ImproperlyConfigured:
            return _api_error(
                "credentials_unavailable",
                "Order credentials cannot be decrypted. Contact support.",
                503,
            )
        return JsonResponse({"data": data, "total": total, "limit": limit})

    if request.content_type != "application/json":
        return _api_error(
            "json_required",
            "Send the order as an application/json request body.",
            415,
        )
    try:
        payload = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _api_error("invalid_json", "The request body must be valid JSON.", 400)
    if not isinstance(payload, dict):
        return _api_error("invalid_json", "The JSON body must be an object.", 400)

    offer_id = payload.get("offer_id")
    if isinstance(offer_id, bool) or not isinstance(offer_id, int):
        return _api_error("invalid_offer_id", "offer_id must be an integer.", 400)
    offer = (
        SupplierOffer.objects.select_related("supplier")
        .filter(
            pk=offer_id,
            is_active=True,
            supplier__is_active=True,
        )
        .first()
    )
    if offer is None:
        return _api_error("offer_not_found", "This offer is unavailable.", 404)

    customer_email = payload.get("customer_email", "")
    if not isinstance(customer_email, str):
        return _api_error(
            "invalid_customer_email",
            "customer_email must be a string.",
            400,
        )
    customer_email = customer_email.strip()
    if offer.requires_registered_email:
        email_form = CreditPurchaseForm(data={"customer_email": customer_email})
        if not email_form.is_valid():
            return _api_error(
                "invalid_customer_email",
                "Enter a valid email registered with the service provider.",
                400,
            )
        customer_email = email_form.cleaned_data["customer_email"]
    elif customer_email:
        try:
            validate_email(customer_email)
        except ValidationError:
            return _api_error(
                "invalid_customer_email",
                "customer_email must be a valid email address.",
                400,
            )

    idempotency_key = request.headers.get("Idempotency-Key", "")
    if (
        not idempotency_key
        or len(idempotency_key) > 128
        or any(ord(char) < 33 or ord(char) > 126 for char in idempotency_key)
    ):
        return _api_error(
            "idempotency_key_required",
            "Send a unique Idempotency-Key header of 1 to 128 printable characters.",
            400,
        )
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "offer_id": offer.pk,
                "customer_email": customer_email,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()

    try:
        order, created = create_supplier_order(
            request.api_user,
            offer,
            customer_email,
            idempotency_key_hash=hash_api_key(idempotency_key),
            request_fingerprint=fingerprint,
        )
    except InsufficientWalletBalance as error:
        return _api_error(
            "insufficient_wallet_balance",
            (
                f"Wallet balance {error.available:.2f} USDT is below the "
                f"required {error.required:.2f} USDT."
            ),
            402,
        )
    except IdempotencyKeyConflict as error:
        return _api_error("idempotency_conflict", str(error), 409)
    except SupplierOfferUnavailable as error:
        return _api_error("offer_unavailable", str(error), 400)

    order.refresh_from_db()
    try:
        response = JsonResponse(
            {
                "data": _serialize_order(order),
                "replayed": not created,
            },
            status=201 if created else 200,
        )
    except ImproperlyConfigured:
        return _api_error(
            "credentials_unavailable",
            "Order credentials cannot be decrypted. Contact support.",
            503,
        )
    response["Location"] = f"/api/v1/orders/{order.pk}/"
    return response


@csrf_exempt
@api_methods("GET")
@reseller_api_auth
def api_order_detail(request, order_id):
    order = (
        SupplierOrder.objects.select_related("transaction", "offer")
        .filter(
            pk=order_id,
            transaction__wallet__user=request.api_user,
        )
        .first()
    )
    if order is None:
        return _api_error("order_not_found", "Order not found.", 404)
    try:
        return JsonResponse({"data": _serialize_order(order)})
    except ImproperlyConfigured:
        return _api_error(
            "credentials_unavailable",
            "Order credentials cannot be decrypted. Contact support.",
            503,
        )
