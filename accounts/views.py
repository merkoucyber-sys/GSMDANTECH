from django.contrib.auth import login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth import get_user_model
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from .api_keys import issue_reseller_api_key
from .forms import AccountForm, EmailOrUsernameAuthenticationForm, RegistrationForm
from .models import ResellerAPIKey
from marketplace.api_config import public_api_base_url, reseller_api_is_enabled
from marketplace.models import (
    CreditBalance,
    Rental,
    Supplier,
    SupplierOffer,
    ToolAccessAccount,
    ToolProduct,
)
from marketplace.services import (
    expire_tool_accounts,
    tool_catalog_for_user,
    unexpired_rental_query,
)
from wallet.models import Wallet
from wallet.currencies import convert_usdt


def home(request):
    tools = tool_catalog_for_user(request.user)
    rental_tools = [
        tool for tool in tools
        if tool.is_rentable and not tool.is_server_service
    ]
    activation_tools = [
        tool for tool in tools
        if tool.is_server_service or tool.supports_credits
    ]
    featured_tools = [
        tool for tool in rental_tools
        if tool.is_frequently_bought
    ] or rental_tools[:9]
    recent_tools = sorted(tools, key=lambda tool: tool.pk, reverse=True)[:9]
    display_currency = getattr(request.user, "display_currency", "USDT")
    supplier_offers = list(
        SupplierOffer.objects.filter(
            is_active=True,
            supplier__is_active=True,
            offer_type__in=(
                SupplierOffer.OfferType.ACTIVATION,
                SupplierOffer.OfferType.CREDITS,
                SupplierOffer.OfferType.RENTAL,
            ),
        ).select_related("supplier").order_by("-pk")
    )
    activation_offers = [
        offer for offer in supplier_offers
        if offer.offer_type != SupplierOffer.OfferType.RENTAL
    ]
    rental_offers = [
        offer for offer in supplier_offers
        if offer.offer_type == SupplierOffer.OfferType.RENTAL
    ]
    for offer in supplier_offers:
        offer.display_price = convert_usdt(offer.price, display_currency)

    wallet = None
    display_wallet_balance = None
    if request.user.is_authenticated:
        wallet = Wallet.objects.get_or_create(user=request.user)[0]
        display_wallet_balance = convert_usdt(wallet.balance, display_currency)

    return render(request, "home.html", {
        "display_currency": display_currency,
        "display_wallet_balance": display_wallet_balance,
        "featured_tools": featured_tools,
        "activation_tools": activation_tools,
        "recent_tools": recent_tools,
        "rental_tools": rental_tools,
        "supplier_offers": supplier_offers,
        "activation_offers": activation_offers,
        "rental_offers": rental_offers,
        "suppliers": Supplier.objects.filter(
            is_active=True,
            offers__is_active=True,
        ).distinct(),
    })


def _safe_public_next_url(request):
    next_url = request.POST.get("next") or request.GET.get("next", "")
    if (
        next_url
        and not next_url.startswith("/admin-panel/")
        and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return next_url
    return ""


def register(request):
    if request.user.is_authenticated:
        next_url = _safe_public_next_url(request)
        if next_url:
            return redirect(next_url)
        return redirect("admin_dashboard" if request.user.is_staff else "dashboard")

    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            next_url = _safe_public_next_url(request)
            if next_url:
                return redirect(next_url)
            return redirect("dashboard")
    else:
        form = RegistrationForm()

    return render(request, "accounts/register.html", {
        "form": form,
        "next_url": _safe_public_next_url(request),
    })


def login_view(request):
    if request.user.is_authenticated:
        return redirect("admin_dashboard" if request.user.is_staff else "dashboard")

    form = EmailOrUsernameAuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        next_url = _safe_public_next_url(request)
        if form.get_user().is_staff:
            if next_url.startswith("/admin-panel/"):
                return redirect(next_url)
            return redirect("admin_dashboard")
        if next_url:
            return redirect(next_url)
        return redirect("dashboard")

    return render(request, "accounts/login.html", {
        "form": form,
        "next_url": _safe_public_next_url(request),
    })


@login_required
def dashboard(request):
    if request.user.is_staff:
        return redirect("admin_dashboard")

    expire_tool_accounts()
    tools = tool_catalog_for_user(request.user)
    wallet = Wallet.objects.get_or_create(user=request.user)[0]
    display_currency = request.user.display_currency
    balances = {
        balance.product_id: balance.balance
        for balance in CreditBalance.objects.filter(user=request.user)
    }

    return render(request, "accounts/dashboard.html", {
        "tools": tools,
        "active_rentals": Rental.objects.filter(
            client=request.user,
            status=Rental.Status.ACTIVE,
        ).filter(unexpired_rental_query()).count(),
        "total_tool_credits": sum(balances.values()),
        "wallet": wallet,
        "display_currency": display_currency,
        "display_wallet_balance": convert_usdt(wallet.balance, display_currency),
        "recent_rentals": Rental.objects.filter(client=request.user).select_related("tool")[:3],
        "today": timezone.localdate(),
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def admin_dashboard(request):
    User = get_user_model()
    expire_tool_accounts()

    if request.method == "POST":
        user_id = request.POST.get("user_id")
        action = request.POST.get("action")
        target = User.objects.filter(pk=user_id).first()

        if target and target != request.user:
            if action == "deactivate":
                target.is_active = False
                target.save(update_fields=["is_active"])
                messages.success(request, f"{target.username} has been deactivated.")
            elif action == "activate":
                target.is_active = True
                target.save(update_fields=["is_active"])
                messages.success(request, f"{target.username} has been activated.")
            elif action == "make_admin" and request.user.is_superuser:
                target.role = User.Role.ADMIN
                target.is_staff = True
                target.save(update_fields=["role", "is_staff"])
                messages.success(request, f"{target.username} is now an administrator.")
            elif action == "make_client" and request.user.is_superuser:
                target.role = User.Role.CLIENT
                target.is_staff = False
                target.save(update_fields=["role", "is_staff"])
                messages.success(request, f"{target.username} is now a client.")
        else:
            messages.error(request, "That account cannot be changed.")

        return redirect("admin_dashboard")

    users = User.objects.order_by("-date_joined")
    context = {
        "users": users,
        "client_count": users.filter(role=User.Role.CLIENT).count(),
        "reseller_count": users.filter(role=User.Role.RESELLER).count(),
        "staff_count": users.filter(is_staff=True).count(),
        "active_count": users.filter(is_active=True).count(),
        "inactive_count": users.filter(is_active=False).count(),
        "available_tool_accounts": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.AVAILABLE,
        ).count(),
        "assigned_tool_account_count": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ASSIGNED,
        ).count(),
        "assigned_tool_accounts": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ASSIGNED,
        ).select_related("tool", "rental__client").order_by("expires_at")[:20],
        "unassigned_paid_rentals": Rental.objects.filter(
            status=Rental.Status.ACTIVE,
            process_status=Rental.ProcessStatus.SUCCESS,
            access_account__isnull=True,
        ).filter(unexpired_rental_query()).select_related(
            "tool",
            "client",
        ).order_by("created_at")[:20],
        "rotation_accounts": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ROTATION_REQUIRED,
        ).select_related("tool", "rental__client")[:20],
        "rotation_count": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ROTATION_REQUIRED,
        ).count(),
        "platform_wallet": (
            Wallet.objects.get_or_create(user=request.user)[0]
            if request.user.is_superuser
            else None
        ),
    }
    return render(request, "accounts/admin_dashboard.html", context)


@login_required
def account(request):
    if request.method == "POST":
        form = AccountForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Your account details have been updated.")
            return redirect("account")
    else:
        form = AccountForm(instance=request.user)

    return render(request, "accounts/account.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def api_access(request):
    if (
        request.user.role != get_user_model().Role.RESELLER
        or request.user.is_staff
    ):
        return HttpResponseForbidden("Reseller API access is not available for this account.")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "generate":
            generated_api_key = issue_reseller_api_key(request.user)
            return render(request, "accounts/api_access.html", {
                "api_key_record": request.user.api_key,
                "generated_api_key": generated_api_key,
                "api_base_url": public_api_base_url(),
                "api_enabled": reseller_api_is_enabled(),
            })
        if action == "revoke":
            ResellerAPIKey.objects.filter(user=request.user).delete()
            messages.success(request, "Your API key has been revoked.")
            return redirect("api_access")
        return HttpResponseForbidden("Unsupported API key action.")

    return render(request, "accounts/api_access.html", {
        "api_key_record": ResellerAPIKey.objects.filter(user=request.user).first(),
        "api_base_url": public_api_base_url(),
        "api_enabled": reseller_api_is_enabled(),
    })
