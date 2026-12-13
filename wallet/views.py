import hmac
import json
from urllib.parse import urlparse

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import (
    AddFundsForm,
    ExchangeRateForm,
    ManualDepositClaimForm,
    PaymentInstructionsForm,
    available_manual_methods,
)
from .models import (
    ExchangeRate,
    ManualDepositClaim,
    Payment,
    PaymentInstructions,
    Wallet,
)
from .currencies import convert_usdt, display_rates, exchange_rate_for
from .payments import (
    PaymentProviderError,
    PaymentSetupError,
    handle_binance_webhook,
    handle_flutterwave_webhook,
    handle_mpesa_paybill_callback,
    handle_mpesa_stk_callback,
    handle_paypal_webhook,
    start_payment,
    validate_mpesa_paybill,
    verify_binance,
    verify_binance_webhook,
    verify_flutterwave,
    verify_paypal_order,
    verify_paypal_webhook,
)
from .services import (
    approve_manual_deposit_claim,
    reject_manual_deposit_claim,
)


@login_required
def wallet(request):
    wallet = Wallet.objects.get_or_create(user=request.user)[0]
    payment_instructions = PaymentInstructions.objects.filter(pk=1).first()
    manual_methods = available_manual_methods(payment_instructions)
    display_currency = request.user.display_currency
    transactions = wallet.transactions.all()[:20]
    payments = wallet.payments.all()[:10]
    paybill_payment = None
    paybill_reference = request.GET.get("paybill")
    if paybill_reference:
        paybill_payment = wallet.payments.filter(
            reference=paybill_reference,
            provider=Payment.Provider.MPESA_PAYBILL,
            status__in=(Payment.Status.PENDING, Payment.Status.COMPLETED),
        ).first()
    return render(request, "wallet/wallet.html", {
        "wallet": wallet,
        "display_currency": display_currency,
        "display_balance": convert_usdt(wallet.balance, display_currency),
        "display_rates": display_rates(),
        "transactions": transactions,
        "payments": payments,
        "paybill_payment": paybill_payment,
        "form": AddFundsForm(),
        "mpesa_shortcode": settings.MPESA_SHORTCODE,
        "binance_pay_merchant_api_enabled": settings.BINANCE_PAY_MERCHANT_API_ENABLED,
        "payment_instructions": payment_instructions,
        "manual_methods": manual_methods,
        "manual_form": ManualDepositClaimForm(
            payment_instructions=payment_instructions,
        ),
        "manual_deposit_claims": wallet.manual_deposit_claims.all()[:10],
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def payment_instructions_manager(request):
    instructions, _ = PaymentInstructions.objects.get_or_create(pk=1)
    if request.method == "POST":
        form = PaymentInstructionsForm(request.POST, instance=instructions)
        if form.is_valid():
            form.save()
            messages.success(request, "Customer payment details were saved.")
            return redirect("payment_instructions_manager")
    else:
        form = PaymentInstructionsForm(instance=instructions)
    return render(request, "wallet/payment_instructions_manager.html", {
        "form": form,
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def manual_deposit_manager(request):
    claims = ManualDepositClaim.objects.select_related(
        "wallet__user",
        "reviewed_by",
    )
    return render(request, "wallet/manual_deposit_manager.html", {
        "pending_claims": claims.filter(
            status=ManualDepositClaim.Status.PENDING,
        )[:100],
        "recent_claims": claims.exclude(
            status=ManualDepositClaim.Status.PENDING,
        )[:50],
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@require_POST
def review_manual_deposit(request, claim_id):
    claim = get_object_or_404(ManualDepositClaim, reference=claim_id)
    action = request.POST.get("action")
    if action == "approve":
        changed = approve_manual_deposit_claim(claim.pk, request.user)
        if changed:
            messages.success(
                request,
                f"Claim {claim.reference} was approved and "
                f"{claim.amount} USDT was credited.",
            )
        else:
            messages.warning(request, "This claim has already been reviewed.")
    elif action == "reject":
        changed = reject_manual_deposit_claim(
            claim.pk,
            request.user,
            request.POST.get("review_note", ""),
        )
        if changed:
            messages.success(request, f"Claim {claim.reference} was rejected.")
        else:
            messages.warning(request, "This claim has already been reviewed.")
    else:
        messages.error(request, "Choose approve or reject.")
    return redirect("manual_deposit_manager")


@login_required
@require_POST
def submit_manual_deposit_claim(request):
    instructions = PaymentInstructions.objects.filter(pk=1).first()
    form = ManualDepositClaimForm(
        request.POST,
        payment_instructions=instructions,
    )
    if not form.is_valid():
        errors = " ".join(
            error
            for field_errors in form.errors.values()
            for error in field_errors
        )
        messages.error(request, errors or "Check the payment claim and try again.")
        return redirect("wallet")

    wallet = Wallet.objects.get_or_create(user=request.user)[0]
    method = form.cleaned_data["method"]
    transaction_reference = form.cleaned_data["transaction_reference"]
    try:
        with transaction.atomic():
            claim = ManualDepositClaim.objects.create(
                wallet=wallet,
                method=method,
                amount=form.cleaned_data["amount"],
                transaction_reference=transaction_reference,
            )
    except IntegrityError:
        if not ManualDepositClaim.objects.filter(
            method=method,
            transaction_reference=transaction_reference,
        ).exists():
            raise
        messages.error(
            request,
            "That payment reference has already been submitted for review.",
        )
        return redirect("wallet")

    messages.success(
        request,
        f"Deposit claim {claim.reference} was submitted. "
        "Your wallet will be credited only after staff verify the transfer.",
    )
    return redirect("wallet")


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def exchange_rate_manager(request):
    if request.method == "POST":
        form = ExchangeRateForm(request.POST)
        if form.is_valid():
            ExchangeRate.objects.update_or_create(
                currency=form.cleaned_data["currency"],
                defaults={"units_per_usdt": form.cleaned_data["units_per_usdt"]},
            )
            messages.success(
                request,
                f"Exchange rate saved: 1 USDT = "
                f"{form.cleaned_data['units_per_usdt']} "
                f"{form.cleaned_data['currency']}.",
            )
            return redirect("exchange_rate_manager")
    else:
        form = ExchangeRateForm()

    configured_rates = list(ExchangeRate.objects.all())
    return render(request, "wallet/exchange_rate_manager.html", {
        "form": form,
        "rates": configured_rates,
        "effective_kes_rate": (
            exchange_rate_for("KES")
            if not any(rate.currency == "KES" for rate in configured_rates)
            else None
        ),
    })


@login_required
def add_funds(request):
    if request.method != "POST":
        return redirect("wallet")

    form = AddFundsForm(request.POST)
    if not form.is_valid():
        errors = " ".join(
            error
            for field_errors in form.errors.values()
            for error in field_errors
        )
        messages.error(request, errors or "Check the payment details and try again.")
        return redirect("wallet")

    wallet = Wallet.objects.get_or_create(user=request.user)[0]
    try:
        payment = start_payment(
            wallet,
            form.cleaned_data["provider"],
            form.cleaned_data["amount"],
            form.cleaned_data["phone_number"],
        )
    except PaymentSetupError as error:
        messages.error(request, str(error))
        return redirect("wallet")
    except PaymentProviderError as error:
        message = str(error)
        if form.cleaned_data["provider"] == Payment.Provider.BINANCE_PAY:
            message += (
                " Automatic Binance Pay checkout requires Merchant API credentials. "
                "For a normal Binance account, use the manual Binance Pay transfer "
                "instructions; staff must verify and approve the transfer."
            )
        messages.error(request, message)
        return redirect("wallet")

    if payment.checkout_url:
        parsed_url = urlparse(payment.checkout_url)
        hostname = (parsed_url.hostname or "").lower()
        allowed = {
            Payment.Provider.FLUTTERWAVE_CARD: hostname == "checkout.flutterwave.com",
            Payment.Provider.PAYPAL: hostname in {
                "www.paypal.com",
                "www.sandbox.paypal.com",
                "sandbox.paypal.com",
            },
            Payment.Provider.BINANCE_PAY: (
                hostname == "binance.com"
                or hostname.endswith(".binance.com")
                or hostname == "binanceapi.com"
                or hostname.endswith(".binanceapi.com")
            ),
        }.get(payment.provider, False)
        if parsed_url.scheme != "https" or not allowed:
            payment.status = Payment.Status.FAILED
            payment.save(update_fields=["status", "updated_at"])
            messages.error(request, "The payment provider returned an invalid checkout link.")
            return redirect("wallet")
        if payment.provider == Payment.Provider.BINANCE_PAY:
            return redirect("payment_detail", reference=payment.reference)
        return redirect(payment.checkout_url)

    if payment.provider == Payment.Provider.MPESA_STK:
        return redirect("payment_detail", reference=payment.reference)
    elif payment.provider == Payment.Provider.MPESA_PAYBILL:
        messages.success(
            request,
            "Use the Paybill instructions to complete your payment. Your wallet will be credited after confirmation.",
        )
        return redirect(f"{reverse('wallet')}?paybill={payment.reference}")
    return redirect("wallet")


@login_required
def payment_detail(request, reference):
    payment = get_object_or_404(
        Payment,
        reference=reference,
        wallet__user=request.user,
        provider__in=(
            Payment.Provider.BINANCE_PAY,
            Payment.Provider.PAYPAL,
            Payment.Provider.MPESA_STK,
        ),
    )
    if payment.provider == Payment.Provider.MPESA_STK:
        return render(request, "wallet/stk_payment.html", {"payment": payment})
    return render(request, "wallet/binance_payment.html", {"payment": payment})


@login_required
def payment_status(request, reference):
    payment = get_object_or_404(
        Payment,
        reference=reference,
        wallet__user=request.user,
        provider__in=(
            Payment.Provider.BINANCE_PAY,
            Payment.Provider.PAYPAL,
            Payment.Provider.MPESA_STK,
        ),
    )
    if payment.status == Payment.Status.PENDING:
        try:
            if payment.provider == Payment.Provider.BINANCE_PAY:
                verify_binance(payment)
            elif payment.provider == Payment.Provider.PAYPAL:
                verify_paypal_order(payment, payment.provider_reference)
        except (PaymentSetupError, PaymentProviderError) as error:
            return JsonResponse(
                {"status": payment.status, "message": str(error)},
                status=503,
            )
        payment.refresh_from_db()
    return JsonResponse({"status": payment.status})


@login_required
@require_POST
def verify_binance_payment(request, reference):
    payment = get_object_or_404(
        Payment,
        reference=reference,
        wallet__user=request.user,
        provider=Payment.Provider.BINANCE_PAY,
    )
    if payment.status == Payment.Status.PENDING:
        try:
            verify_binance(payment)
        except (PaymentSetupError, PaymentProviderError) as error:
            messages.error(request, str(error))
            return redirect("payment_detail", reference=reference)
    payment.refresh_from_db()
    if payment.status == Payment.Status.COMPLETED:
        messages.success(request, "Binance Pay confirmed. Your wallet has been credited.")
    elif payment.status == Payment.Status.PENDING:
        messages.info(request, "Payment is not confirmed yet. No funds were added.")
    else:
        messages.error(request, "Payment was not confirmed. No funds were added.")
    return redirect("payment_detail", reference=reference)


@login_required
def payment_return(request, reference):
    payment = get_object_or_404(
        Payment,
        reference=reference,
        wallet__user=request.user,
    )
    cancelled = request.GET.get("cancelled") == "1"
    if not cancelled and payment.status == Payment.Status.PENDING:
        try:
            if payment.provider == Payment.Provider.FLUTTERWAVE_CARD:
                verify_flutterwave(payment, request.GET.get("transaction_id"))
            elif payment.provider == Payment.Provider.BINANCE_PAY:
                verify_binance(payment)
            elif payment.provider == Payment.Provider.PAYPAL:
                verify_paypal_order(payment, request.GET.get("token", ""))
        except (PaymentSetupError, PaymentProviderError) as error:
            messages.error(request, str(error))
            if payment.provider == Payment.Provider.PAYPAL:
                return redirect("payment_detail", reference=reference)
            return redirect("wallet")

    payment.refresh_from_db()
    if payment.status == Payment.Status.COMPLETED:
        messages.success(request, "Thank you, payment received successfully.")
    elif cancelled:
        messages.info(request, "Payment was not completed. No funds were added.")
    elif payment.status == Payment.Status.FAILED:
        messages.error(request, "Payment was not confirmed. No funds were added.")
    else:
        if payment.provider == Payment.Provider.PAYPAL:
            return redirect("payment_detail", reference=reference)
        messages.info(
            request,
            "Payment is still pending. Your wallet will update automatically when confirmed.",
        )
    return redirect("wallet")


def _callback_token_matches(request):
    configured_token = settings.MPESA_CALLBACK_TOKEN
    supplied_token = request.GET.get("token", "")
    return bool(configured_token) and hmac.compare_digest(
        configured_token.encode("utf-8"),
        supplied_token.encode("utf-8"),
    )


def _json_body(request):
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


@csrf_exempt
@require_POST
def mpesa_stk_callback(request):
    if not _callback_token_matches(request):
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Unauthorized"}, status=401)
    payload = _json_body(request)
    if payload is None:
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid payload"}, status=400)
    reference = request.GET.get("ref", "")
    payment = Payment.objects.filter(
        reference=reference,
        provider=Payment.Provider.MPESA_STK,
        status=Payment.Status.PENDING,
    ).first()
    if not payment:
        return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
    try:
        handle_mpesa_stk_callback(payload, payment)
    except PaymentProviderError:
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Retry later"}, status=503)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
@require_POST
def mpesa_paybill_callback(request):
    if not _callback_token_matches(request):
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Unauthorized"}, status=401)
    payload = _json_body(request)
    if payload is None:
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid payload"}, status=400)
    handle_mpesa_paybill_callback(payload)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
@require_POST
def mpesa_paybill_validation(request):
    if not _callback_token_matches(request):
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Unauthorized"}, status=401)
    payload = _json_body(request)
    if payload is None:
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid payload"}, status=400)
    if not validate_mpesa_paybill(payload):
        return JsonResponse({
            "ResultCode": 1,
            "ResultDesc": "Invalid or expired payment reference",
        })
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
@require_POST
def flutterwave_webhook(request):
    secret = getattr(settings, "FLUTTERWAVE_WEBHOOK_SECRET", "")
    signature = request.headers.get("verif-hash", "")
    if not secret or not hmac.compare_digest(
        secret.encode("utf-8"),
        signature.encode("utf-8"),
    ):
        return HttpResponse(status=401)
    payload = _json_body(request)
    if payload is None:
        return HttpResponse(status=400)
    try:
        handle_flutterwave_webhook(payload)
    except (PaymentSetupError, PaymentProviderError):
        return HttpResponse(status=503)
    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def binance_webhook(request):
    try:
        verified = verify_binance_webhook(request.headers, request.body)
    except (PaymentSetupError, PaymentProviderError):
        return HttpResponse(status=503)
    if not verified:
        return HttpResponse(status=401)
    payload = _json_body(request)
    if payload is None:
        return HttpResponse(status=400)
    try:
        handle_binance_webhook(payload)
    except (PaymentSetupError, PaymentProviderError):
        return HttpResponse(status=503)
    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def paypal_webhook(request):
    payload = _json_body(request)
    if payload is None:
        return HttpResponse(status=400)
    try:
        if not verify_paypal_webhook(request.headers, payload):
            return HttpResponse(status=401)
        handle_paypal_webhook(payload)
    except (PaymentSetupError, PaymentProviderError):
        return HttpResponse(status=503)
    return HttpResponse(status=200)
