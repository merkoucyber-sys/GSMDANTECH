import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse

from .models import Payment, Transaction, Wallet
from .currencies import exchange_rate_for


logger = logging.getLogger(__name__)


class PaymentSetupError(Exception):
    pass


class PaymentProviderError(Exception):
    pass


def _request_json(method, url, *, data=None, headers=None, raw_data=None):
    request_headers = {"Accept": "application/json"}
    request_headers.update(headers or {})
    body = raw_data
    if data is not None:
        body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = Request(url, data=body, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:
            response_body = response.read()
    except HTTPError as error:
        logger.warning("Payment provider returned HTTP %s for %s", error.code, url)
        raise PaymentProviderError(
            "The payment provider rejected the request. Please try again."
        ) from error
    except (URLError, TimeoutError) as error:
        logger.warning("Payment provider request failed for %s: %s", url, error)
        raise PaymentProviderError(
            "The payment provider is temporarily unavailable. Please try again."
        ) from error
    try:
        response_data = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PaymentProviderError(
            "The payment provider returned an invalid response."
        ) from error
    if not isinstance(response_data, dict):
        raise PaymentProviderError("The payment provider returned an invalid response.")
    return response_data


def _require_config(*names):
    missing = [name for name in names if not getattr(settings, name, "")]
    if missing:
        raise PaymentSetupError(
            "This payment method is not configured yet. Contact support or try another method."
        )


def _public_url(path, query=None):
    base_url = getattr(settings, "PAYMENT_PUBLIC_URL", "")
    parsed_base = urlparse(base_url)
    if parsed_base.scheme != "https" or not parsed_base.netloc:
        raise PaymentSetupError(
            "Payments require DANTECH_PUBLIC_URL to be set to the public HTTPS address."
        )
    url = urljoin(f"{base_url}/", path.lstrip("/"))
    if query:
        url = f"{url}?{urlencode(query)}"
    return url


def _kes_amount(amount):
    rate = exchange_rate_for("KES")
    if rate is None:
        raise PaymentSetupError(
            "This payment method is unavailable until the KES-per-USDT rate is configured."
        )
    charge_amount = (amount * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return charge_amount, rate


def _callback_token():
    token = getattr(settings, "MPESA_CALLBACK_TOKEN", "")
    if not token:
        raise PaymentSetupError("M-Pesa callbacks are not configured yet.")
    return token


def _phone_number(value):
    phone = re.sub(r"[\s()+-]", "", value)
    if not phone.isdigit():
        raise PaymentSetupError("Enter a valid Kenyan M-Pesa phone number.")
    if phone.startswith("0"):
        phone = f"254{phone[1:]}"
    if len(phone) != 12 or not phone.startswith(("2547", "2541")):
        raise PaymentSetupError("Enter a valid Kenyan M-Pesa phone number.")
    return phone


def _payment_callback_url(name, payment=None):
    path = reverse(name)
    query = {"token": _callback_token()} if name.startswith("mpesa_") else {}
    if payment:
        query["ref"] = payment.reference
    return _public_url(path, query)


def _provider_reference():
    return f"DCH{secrets.token_hex(4).upper()}"


def _create_payment(wallet, provider, amount, phone_number=""):
    account_reference = _provider_reference()
    while Payment.objects.filter(account_reference=account_reference).exists():
        account_reference = _provider_reference()

    rate = None
    charge_amount = amount
    charge_currency = "USDT"
    normalized_phone = ""
    if provider in (Payment.Provider.MPESA_STK, Payment.Provider.MPESA_PAYBILL,
                    Payment.Provider.FLUTTERWAVE_CARD):
        charge_amount, rate = _kes_amount(amount)
        charge_currency = "KES"
    elif provider == Payment.Provider.BINANCE_PAY:
        charge_currency = settings.BINANCE_PAY_CURRENCY.upper()
        if charge_currency != "USDT":
            raise PaymentSetupError("Binance Pay wallet deposits must use USDT.")
    elif provider == Payment.Provider.PAYPAL:
        charge_currency = "USD"
        rate = exchange_rate_for("USD")
        if rate is None:
            raise PaymentSetupError(
                "PayPal is unavailable until the USD-per-USDT rate is configured."
            )
        charge_amount = (amount * rate).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    if provider == Payment.Provider.MPESA_STK:
        normalized_phone = _phone_number(phone_number)

    payment = Payment.objects.create(
        wallet=wallet,
        reference=str(uuid.uuid4()),
        account_reference=account_reference,
        provider=provider,
        amount=amount,
        charge_amount=charge_amount,
        charge_currency=charge_currency,
        exchange_rate=rate,
        phone_number=normalized_phone,
    )
    return payment


def start_payment(wallet, provider, amount, phone_number=""):
    if provider not in Payment.Provider.values:
        raise PaymentSetupError("Choose a supported payment method.")
    if (
        provider == Payment.Provider.BINANCE_PAY
        and not settings.BINANCE_PAY_MERCHANT_API_ENABLED
    ):
        raise PaymentSetupError(
            "Automatic Binance Pay checkout requires merchant API access. "
            "Use the manual Binance Pay transfer option for a normal account."
        )
    payment = _create_payment(wallet, provider, amount, phone_number)
    try:
        if provider == Payment.Provider.MPESA_STK:
            _start_mpesa_stk(payment)
        elif provider == Payment.Provider.MPESA_PAYBILL:
            _require_config("MPESA_SHORTCODE")
            _register_mpesa_c2b_urls()
        elif provider == Payment.Provider.FLUTTERWAVE_CARD:
            _start_flutterwave(payment)
        elif provider == Payment.Provider.BINANCE_PAY:
            _start_binance(payment)
        elif provider == Payment.Provider.PAYPAL:
            _start_paypal(payment)
    except (PaymentSetupError, PaymentProviderError):
        payment.status = Payment.Status.FAILED
        payment.save(update_fields=["status", "updated_at"])
        raise
    return payment


def _mpesa_access_token():
    _require_config("MPESA_CONSUMER_KEY", "MPESA_CONSUMER_SECRET")
    credentials = f"{settings.MPESA_CONSUMER_KEY}:{settings.MPESA_CONSUMER_SECRET}"
    authorization = base64.b64encode(credentials.encode("utf-8")).decode("ascii")
    response = _request_json(
        "GET",
        f"{settings.MPESA_API_BASE}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": f"Basic {authorization}"},
    )
    token = response.get("access_token")
    if not token:
        raise PaymentProviderError("M-Pesa authorization failed.")
    return token


def _register_mpesa_c2b_urls():
    if cache.get("mpesa-c2b-urls-registered"):
        return
    _require_config("MPESA_SHORTCODE")
    response = _request_json(
        "POST",
        f"{settings.MPESA_API_BASE}/mpesa/c2b/v1/registerurl",
        data={
            "ShortCode": settings.MPESA_SHORTCODE,
            "ResponseType": "Cancelled",
            "ConfirmationURL": _payment_callback_url("mpesa_c2b_callback"),
            "ValidationURL": _payment_callback_url("mpesa_c2b_validation"),
        },
        headers={"Authorization": f"Bearer {_mpesa_access_token()}"},
    )
    if response.get("ResponseCode") != "0":
        raise PaymentProviderError("M-Pesa Paybill callback registration failed.")
    cache.set("mpesa-c2b-urls-registered", True, 3600)


def _mpesa_start_url(payment):
    return _payment_callback_url("mpesa_stk_callback", payment)


def _mpesa_password(timestamp):
    _require_config("MPESA_SHORTCODE", "MPESA_PASSKEY")
    value = f"{settings.MPESA_SHORTCODE}{settings.MPESA_PASSKEY}{timestamp}"
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def _start_mpesa_stk(payment):
    token = _mpesa_access_token()
    _require_config("MPESA_SHORTCODE", "MPESA_PASSKEY")
    timestamp = (
        datetime.now(datetime_timezone.utc) + timedelta(hours=3)
    ).strftime("%Y%m%d%H%M%S")
    payload = {
        "BusinessShortCode": settings.MPESA_SHORTCODE,
        "Password": _mpesa_password(timestamp),
        "Timestamp": timestamp,
        "TransactionType": "CustomerPayBillOnline",
        "Amount": int(payment.charge_amount),
        "PartyA": payment.phone_number,
        "PartyB": settings.MPESA_SHORTCODE,
        "PhoneNumber": payment.phone_number,
        "CallBackURL": _mpesa_start_url(payment),
        "AccountReference": payment.account_reference,
        "TransactionDesc": "GSMDANTECH wallet deposit",
    }
    response = _request_json(
        "POST",
        f"{settings.MPESA_API_BASE}/mpesa/stkpush/v1/processrequest",
        data=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    if response.get("ResponseCode") != "0" or not response.get("CheckoutRequestID"):
        raise PaymentProviderError("M-Pesa could not start the STK Push.")
    payment.provider_reference = str(response["CheckoutRequestID"])
    payment.save(update_fields=["provider_reference", "updated_at"])


def _start_flutterwave(payment):
    _require_config("FLUTTERWAVE_SECRET_KEY")
    payload = {
        "tx_ref": payment.reference,
        "amount": str(payment.charge_amount),
        "currency": payment.charge_currency,
        "redirect_url": _public_url(
            reverse("payment_return", kwargs={"reference": payment.reference})
        ),
        "customer": {
            "email": payment.wallet.user.email,
            "name": payment.wallet.user.get_full_name() or payment.wallet.user.username,
            "phonenumber": payment.phone_number,
        },
        "payment_options": "card",
        "customizations": {
            "title": "GSMDANTECH wallet deposit",
            "description": f"Wallet deposit {payment.account_reference}",
        },
    }
    response = _request_json(
        "POST",
        "https://api.flutterwave.com/v3/payments",
        data=payload,
        headers={"Authorization": f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"},
    )
    link = response.get("data", {}).get("link")
    if response.get("status") != "success" or not link:
        raise PaymentProviderError("Visa checkout could not be started.")
    payment.checkout_url = link
    payment.save(update_fields=["checkout_url", "updated_at"])


def _binance_headers(payload):
    _require_config("BINANCE_PAY_API_KEY", "BINANCE_PAY_SECRET")
    timestamp = str(int(time.time() * 1000))
    nonce = secrets.token_hex(16)
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    message = f"{timestamp}\n{nonce}\n{body}\n"
    signature = hmac.new(
        settings.BINANCE_PAY_SECRET.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha512,
    ).hexdigest().upper()
    return body, {
        "Content-Type": "application/json",
        "BinancePay-Timestamp": timestamp,
        "BinancePay-Nonce": nonce,
        "BinancePay-Certificate-SN": settings.BINANCE_PAY_API_KEY,
        "BinancePay-Signature": signature,
    }


def _binance_request(endpoint, payload):
    body, headers = _binance_headers(payload)
    response = _request_json(
        "POST",
        f"{settings.BINANCE_PAY_API_BASE}{endpoint}",
        headers=headers,
        raw_data=body.encode("utf-8"),
    )
    if response.get("status") != "SUCCESS":
        raise PaymentProviderError("Binance Pay could not process the request.")
    return response.get("data", {})


def _start_binance(payment):
    payload = {
        "merchantTradeNo": payment.account_reference,
        "orderAmount": str(payment.charge_amount),
        "currency": payment.charge_currency,
        "goods": {
            "goodsType": "02",
            "goodsCategory": "Z000",
            "referenceGoodsId": payment.reference,
            "goodsName": "GSMDANTECH wallet deposit",
        },
        "env": {"terminalType": "WEB"},
        "returnUrl": _public_url(
            reverse("payment_return", kwargs={"reference": payment.reference})
        ),
        "cancelUrl": _public_url(
            reverse("payment_return", kwargs={"reference": payment.reference}),
            {"cancelled": "1"},
        ),
        "webhookUrl": _payment_callback_url("binance_webhook"),
    }
    response = _binance_request("/binancepay/openapi/v3/order", payload)
    checkout_url = response.get("checkoutUrl") or response.get("universalUrl")
    if not isinstance(checkout_url, str) or not checkout_url:
        raise PaymentProviderError("Binance Pay did not return a checkout link.")
    qr_code_url = response.get("qrcodeLink") or response.get("qrCodeLink") or ""
    parsed_qr_url = urlparse(qr_code_url) if isinstance(qr_code_url, str) else None
    if (
        parsed_qr_url is None
        or parsed_qr_url.scheme != "https"
        or not (
            parsed_qr_url.hostname == "binance.com"
            or (parsed_qr_url.hostname or "").endswith(".binance.com")
            or parsed_qr_url.hostname == "binanceapi.com"
            or (parsed_qr_url.hostname or "").endswith(".binanceapi.com")
        )
    ):
        qr_code_url = ""
    payment.provider_reference = str(response.get("prepayId") or payment.account_reference)
    payment.checkout_url = checkout_url
    payment.qr_code_url = qr_code_url
    payment.save(update_fields=[
        "provider_reference",
        "checkout_url",
        "qr_code_url",
        "updated_at",
    ])


def _paypal_access_token():
    _require_config("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET")
    credentials = f"{settings.PAYPAL_CLIENT_ID}:{settings.PAYPAL_CLIENT_SECRET}"
    authorization = base64.b64encode(credentials.encode("utf-8")).decode("ascii")
    response = _request_json(
        "POST",
        f"{settings.PAYPAL_API_BASE}/v1/oauth2/token",
        raw_data=b"grant_type=client_credentials",
        headers={
            "Authorization": f"Basic {authorization}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    token = response.get("access_token")
    if not token:
        raise PaymentProviderError("PayPal authorization failed.")
    return token


def _paypal_request(method, endpoint, *, data=None):
    token = _paypal_access_token()
    return _request_json(
        method,
        f"{settings.PAYPAL_API_BASE}{endpoint}",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "PayPal-Request-Id": str(uuid.uuid4()),
        },
    )


def _start_paypal(payment):
    return_url = _public_url(
        reverse("payment_return", kwargs={"reference": payment.reference})
    )
    cancel_url = _public_url(
        reverse("payment_return", kwargs={"reference": payment.reference}),
        {"cancelled": "1"},
    )
    response = _paypal_request(
        "POST",
        "/v2/checkout/orders",
        data={
            "intent": "CAPTURE",
            "purchase_units": [{
                "reference_id": payment.account_reference,
                "custom_id": payment.reference,
                "invoice_id": payment.account_reference,
                "amount": {
                    "currency_code": payment.charge_currency,
                    "value": f"{payment.charge_amount:.2f}",
                },
                "description": "GSMDANTECH wallet deposit",
            }],
            "application_context": {
                "brand_name": "GSMDANTECH",
                "user_action": "PAY_NOW",
                "return_url": return_url,
                "cancel_url": cancel_url,
            },
        },
    )
    approval_link = next(
        (
            link.get("href")
            for link in response.get("links", [])
            if link.get("rel") == "approve"
        ),
        None,
    )
    if response.get("status") not in ("CREATED", "PAYER_ACTION_REQUIRED") or not approval_link:
        raise PaymentProviderError("PayPal checkout could not be started.")
    payment.provider_reference = response["id"]
    payment.checkout_url = approval_link
    payment.save(update_fields=["provider_reference", "checkout_url", "updated_at"])


@transaction.atomic
def complete_payment(payment, provider_transaction_id):
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.status == Payment.Status.COMPLETED:
        return False
    if not provider_transaction_id:
        raise PaymentProviderError("The provider transaction reference is missing.")
    provider_transaction_id = str(provider_transaction_id)
    if Payment.objects.filter(
        provider=payment.provider,
        provider_transaction_id=provider_transaction_id,
    ).exclude(pk=payment.pk).exists():
        raise PaymentProviderError("This provider transaction was already applied.")
    wallet = Wallet.objects.select_for_update().get(pk=payment.wallet_id)
    wallet.balance += payment.amount
    wallet.save(update_fields=["balance", "updated_at"])
    Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.Type.DEPOSIT,
        amount=payment.amount,
        description=f"Wallet deposit via {payment.get_provider_display()}",
        reference=f"PAY-{payment.reference}",
        status=Transaction.Status.COMPLETED,
    )
    payment.provider_transaction_id = provider_transaction_id
    payment.status = Payment.Status.COMPLETED
    payment.save(update_fields=[
        "provider_transaction_id",
        "status",
        "updated_at",
    ])
    return True


def verify_flutterwave(payment, transaction_id):
    _require_config("FLUTTERWAVE_SECRET_KEY")
    transaction_id = str(transaction_id or "")
    if not transaction_id.isdigit():
        return False
    response = _request_json(
        "GET",
        f"https://api.flutterwave.com/v3/transactions/{transaction_id}/verify",
        headers={"Authorization": f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"},
    )
    details = response.get("data")
    if not isinstance(details, dict):
        return False
    try:
        paid_amount = Decimal(str(details.get("amount")))
    except InvalidOperation:
        return False
    if (
        response.get("status") != "success"
        or details.get("status") != "successful"
        or details.get("tx_ref") != payment.reference
        or details.get("currency") != payment.charge_currency
        or paid_amount != payment.charge_amount
    ):
        return False
    return complete_payment(payment, details.get("id"))


def verify_binance(payment):
    response = _binance_request(
        "/binancepay/openapi/v2/order",
        {"merchantTradeNo": payment.account_reference},
    )
    if not isinstance(response, dict):
        return False
    try:
        paid_amount = Decimal(str(response.get("orderAmount")))
    except InvalidOperation:
        return False
    if (
        response.get("merchantTradeNo") != payment.account_reference
        or response.get("status") != "PAID"
        or response.get("currency") != payment.charge_currency
        or paid_amount != payment.charge_amount
    ):
        return False
    return complete_payment(
        payment,
        response.get("transactionId") or response.get("bizId"),
    )


def _paypal_capture_order(order_id):
    try:
        return _paypal_request(
            "POST",
            f"/v2/checkout/orders/{order_id}/capture",
            data={},
        )
    except PaymentProviderError:
        return _paypal_request("GET", f"/v2/checkout/orders/{order_id}")


def verify_paypal_order(payment, order_id):
    if order_id != payment.provider_reference:
        return False
    order = _paypal_capture_order(order_id)
    if order.get("status") != "COMPLETED" or order.get("id") != payment.provider_reference:
        return False
    for unit in order.get("purchase_units", []):
        payments = unit.get("payments", {})
        for capture in payments.get("captures", []):
            amount = capture.get("amount", {})
            try:
                paid_amount = Decimal(str(amount.get("value")))
            except InvalidOperation:
                continue
            if (
                capture.get("status") == "COMPLETED"
                and amount.get("currency_code") == payment.charge_currency
                and paid_amount == payment.charge_amount
            ):
                return complete_payment(payment, capture.get("id"))
    return False


def verify_paypal_webhook(headers, payload):
    _require_config("PAYPAL_WEBHOOK_ID")
    required_headers = {
        "auth_algo": headers.get("paypal-auth-algo", ""),
        "cert_url": headers.get("paypal-cert-url", ""),
        "transmission_id": headers.get("paypal-transmission-id", ""),
        "transmission_sig": headers.get("paypal-transmission-sig", ""),
        "transmission_time": headers.get("paypal-transmission-time", ""),
    }
    if not all(required_headers.values()):
        return False
    response = _paypal_request(
        "POST",
        "/v1/notifications/verify-webhook-signature",
        data={
            **required_headers,
            "webhook_id": settings.PAYPAL_WEBHOOK_ID,
            "webhook_event": payload,
        },
    )
    return response.get("verification_status") == "SUCCESS"


def verify_binance_webhook(headers, raw_body):
    _require_config("BINANCE_PAY_API_KEY", "BINANCE_PAY_SECRET")
    timestamp = headers.get("BinancePay-Timestamp", "")
    nonce = headers.get("BinancePay-Nonce", "")
    serial = headers.get("BinancePay-Certificate-SN", "")
    signature = headers.get("BinancePay-Signature", "")
    if not all((timestamp, nonce, serial, signature)):
        return False
    try:
        if abs(int(time.time() * 1000) - int(timestamp)) > 300000:
            return False
    except ValueError:
        return False
    certificate = cache.get(f"binance-pay-cert:{serial}")
    if not certificate:
        response = _binance_request("/binancepay/openapi/certificates", {})
        certificates = (
            response.get("certs", [])
            if isinstance(response, dict)
            else response
        )
        if not isinstance(certificates, list):
            return False
        certificate = next(
            (
                item.get("certPublic")
                for item in certificates
                if isinstance(item, dict) and item.get("certSerial") == serial
            ),
            None,
        )
        if not certificate:
            return False
        cache.set(f"binance-pay-cert:{serial}", certificate, 3600)
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        public_key = serialization.load_pem_public_key(
            certificate.replace("\\n", "\n").encode("utf-8")
        )
        signed_message = (
            f"{timestamp}\n{nonce}\n{raw_body.decode('utf-8')}\n"
        ).encode("utf-8")
        public_key.verify(
            base64.b64decode(signature, validate=True),
            signed_message,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature:
        return False
    except (ValueError, TypeError):
        return False
    return True


def handle_mpesa_stk_callback(payload, payment):
    body = payload.get("Body")
    if not isinstance(body, dict):
        return False
    callback = body.get("stkCallback")
    if not isinstance(callback, dict):
        return False
    if callback.get("CheckoutRequestID") != payment.provider_reference:
        return False
    if str(callback.get("ResultCode")) != "0":
        payment.status = Payment.Status.FAILED
        payment.save(update_fields=["status", "updated_at"])
        return True
    callback_metadata = callback.get("CallbackMetadata") or {}
    if not isinstance(callback_metadata, dict):
        return False
    items = callback_metadata.get("Item", [])
    if not isinstance(items, list):
        return False
    metadata = {
        item.get("Name"): item.get("Value")
        for item in items
        if isinstance(item, dict)
    }
    try:
        paid_amount = Decimal(str(metadata.get("Amount")))
    except (InvalidOperation, TypeError):
        return False
    if paid_amount != payment.charge_amount:
        return False
    receipt = metadata.get("MpesaReceiptNumber")
    if not receipt:
        return False
    return complete_payment(payment, receipt)


def handle_mpesa_paybill_callback(payload):
    try:
        shortcode = str(payload.get("BusinessShortCode", ""))
        amount = Decimal(str(payload.get("TransAmount")))
        reference = str(payload.get("BillRefNumber", "")).strip().upper()
        transaction_id = str(payload.get("TransID", "")).strip()
    except (InvalidOperation, TypeError):
        return False
    if (
        not amount.is_finite()
        or shortcode != str(settings.MPESA_SHORTCODE)
        or not transaction_id
    ):
        return False
    payment = Payment.objects.filter(
        account_reference__iexact=reference,
        provider=Payment.Provider.MPESA_PAYBILL,
        status=Payment.Status.PENDING,
    ).first()
    if not payment or amount != payment.charge_amount:
        return False
    return complete_payment(payment, transaction_id)


def validate_mpesa_paybill(payload):
    try:
        shortcode = str(payload.get("BusinessShortCode", ""))
        amount = Decimal(str(payload.get("TransAmount")))
        reference = str(payload.get("BillRefNumber", "")).strip().upper()
    except (InvalidOperation, TypeError):
        return False
    if not amount.is_finite() or shortcode != str(settings.MPESA_SHORTCODE):
        return False
    return Payment.objects.filter(
        account_reference__iexact=reference,
        provider=Payment.Provider.MPESA_PAYBILL,
        status=Payment.Status.PENDING,
        charge_amount=amount,
    ).exists()


def handle_flutterwave_webhook(payload):
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        return False
    if payload.get("event") != "charge.completed" or data.get("status") != "successful":
        return False
    payment = Payment.objects.filter(
        reference=data.get("tx_ref"),
        provider=Payment.Provider.FLUTTERWAVE_CARD,
        status=Payment.Status.PENDING,
    ).first()
    if not payment:
        return False
    return verify_flutterwave(payment, data.get("id"))


def handle_binance_webhook(payload):
    data = payload.get("data") or payload
    if not isinstance(data, dict):
        return False
    reference = data.get("merchantTradeNo")
    payment = Payment.objects.filter(
        account_reference=reference,
        provider=Payment.Provider.BINANCE_PAY,
        status=Payment.Status.PENDING,
    ).first()
    if not payment:
        return False
    return verify_binance(payment)


def handle_paypal_webhook(payload):
    if payload.get("event_type") != "PAYMENT.CAPTURE.COMPLETED":
        return False
    resource = payload.get("resource") or {}
    if not isinstance(resource, dict):
        return False
    order_id = (
        resource.get("supplementary_data", {})
        .get("related_ids", {})
        .get("order_id")
    )
    if not order_id:
        return False
    payment = Payment.objects.filter(
        provider_reference=order_id,
        provider=Payment.Provider.PAYPAL,
        status=Payment.Status.PENDING,
    ).first()
    if not payment:
        return False
    return verify_paypal_order(payment, order_id)


