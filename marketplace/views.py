import random
import secrets
from decimal import Decimal
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Value
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .forms import (
    CreditPurchaseForm,
    ResellerPriceForm,
    SupplierForm,
    SupplierOfferCreateForm,
    SupplierOfferForm,
    ToolAccessAccountForm,
    ToolProductForm,
)
from .models import (
    CreditBalance,
    Rental,
    ResellerPrice,
    Supplier,
    SupplierOrder,
    SupplierOffer,
    ToolAccessAccount,
    ToolProduct,
)
from .services import (
    expire_tool_accounts,
    product_prices_for_user,
    tool_catalog_for_user,
    unexpired_rental_query,
)
from .supplier_api import (
    SupplierConnectionError,
    test_flashx_connection,
)
from .order_services import complete_supplier_order, fail_supplier_order
from wallet.models import Transaction, Wallet
from wallet.currencies import convert_usdt, exchange_rate_for
from wallet.services import record_platform_sale


def _action_redirect(request):
    destination = request.POST.get("next", "")
    if destination and url_has_allowed_host_and_scheme(
        destination,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(destination)
    return redirect("home")


def _prompt_for_wallet_top_up(request, item_name, amount):
    request.session["low_balance_purchase"] = {
        "name": item_name,
        "price": str(amount.quantize(Decimal("0.01"))),
    }
    messages.error(
        request,
        "Insufficient wallet balance. No funds were charged. Add the shortfall to continue.",
        extra_tags="insufficient-balance",
    )


def _record_rental_result(user, tool, process_status, message, amount=Decimal("0.00")):
    today = timezone.localdate()
    return Rental.objects.create(
        client=user,
        tool=tool,
        title=tool.name,
        item_name=tool.name,
        start_date=today,
        end_date=today,
        total_amount=amount,
        status=Rental.Status.CANCELLED,
        process_status=process_status,
        process_message=message,
    )


@login_required
def rental_history(request):
    expire_tool_accounts()
    rentals = Rental.objects.filter(client=request.user).select_related("tool", "client")
    activities = [
        {
            "title": rental.title,
            "kind": "Service rental",
            "account": (
                ""
                if rental.status == Rental.Status.COMPLETED
                else rental.client.email
            ),
            "created_at": rental.created_at,
            "status": rental.process_status,
            "status_label": (
                rental.get_status_display()
                if rental.status == Rental.Status.COMPLETED
                else rental.get_process_status_display()
            ),
            "order_id": rental.order_reference or f"RENTAL-{rental.pk}",
            "quantity": 1,
            "details": (
                rental.get_status_display()
                if rental.status == Rental.Status.COMPLETED
                else rental.process_message or rental.get_status_display()
            ),
            "amount": rental.total_amount,
            "rental": rental,
        }
        for rental in rentals
    ]
    supplier_orders = Transaction.objects.filter(
        wallet__user=request.user,
        transaction_type__in=(
            Transaction.Type.CREDITS,
            Transaction.Type.ACTIVATION,
        ),
    ).select_related("supplier_order__supplier")
    for order in supplier_orders:
        status_labels = {
            Transaction.Status.PENDING: ("pending", "In progress"),
            Transaction.Status.COMPLETED: ("success", "Success"),
            Transaction.Status.FAILED: ("failed", "Failed"),
        }
        status, status_label = status_labels[order.status]
        customer_email = order.customer_email or request.user.email
        supplier_order = getattr(order, "supplier_order", None)
        if order.status == Transaction.Status.COMPLETED:
            details = (
                f"Credits were added to {customer_email}. Please check your account."
                if order.transaction_type == Transaction.Type.CREDITS
                else f"The account for {customer_email} was activated successfully."
            )
        elif supplier_order and order.status == Transaction.Status.FAILED:
            reason = (
                supplier_order.review_note
                or supplier_order.status_message
                or "The supplier could not fulfill the request."
            )
            details = (
                f"Your request for {customer_email} was rejected. Reason: {reason} "
                "The amount was returned to your wallet."
            )
            status_label = "Rejected"
        elif supplier_order and supplier_order.status == SupplierOrder.Status.QUEUED:
            details = (
                f"Your order for {customer_email} is queued. Please allow 2–5 minutes "
                "for processing, then refresh this page for updates."
            )
        elif (
            supplier_order
            and supplier_order.supplier.integration_type == Supplier.IntegrationType.MANUAL
        ):
            request_type = (
                "activation request"
                if order.transaction_type == Transaction.Type.ACTIVATION
                else "order"
            )
            details = (
                f"Your {request_type} for {customer_email} is awaiting manual review. "
                "Staff will update its status after checking with the distributor."
            )
        elif supplier_order and supplier_order.status == SupplierOrder.Status.SUBMITTING:
            details = f"Your order for {customer_email} is being submitted to the supplier."
        elif supplier_order:
            details = (
                f"Your order for {customer_email} is still processing. "
                "Refresh this page for updates."
            )
        else:
            details = order.description
        activities.append({
            "title": order.description,
            "kind": (
                "Supplier activation"
                if order.transaction_type == Transaction.Type.ACTIVATION
                else "Tool credits"
            ),
            "account": customer_email,
            "created_at": order.created_at,
            "status": status,
            "status_label": status_label,
            "order_id": order.reference,
            "quantity": None,
            "details": details,
            "amount": order.amount,
            "rental": None,
        })
    activities.sort(key=lambda activity: activity["created_at"], reverse=True)
    return render(request, "marketplace/rental_history.html", {
        "activities": activities,
        "today": timezone.localdate(),
    })


@login_required
def tool_catalog(request):
    expire_tool_accounts()
    tools = tool_catalog_for_user(request.user)
    service = request.GET.get("service")
    if service is None and request.GET.get("category") == "server-services":
        service = "server-credits"
    if service in ("activations", "credits", "services", "server-credits"):
        service = "server-credits"
    elif service != "rentals":
        service = "all"
    category_groups = {}
    for tool in tools:
        category_groups.setdefault(tool.category, []).append(tool)
    supplier_offers = SupplierOffer.objects.filter(
        is_active=True,
        supplier__is_active=True,
        offer_type__in=(
            SupplierOffer.OfferType.ACTIVATION,
            SupplierOffer.OfferType.CREDITS,
        ),
    ).select_related("supplier")
    display_currency = request.user.display_currency
    wallet = Wallet.objects.get_or_create(user=request.user)[0]
    supplier_rate = exchange_rate_for(display_currency)
    if supplier_rate is None:
        raise ValueError(f"No exchange rate is configured for {display_currency}.")
    supplier_offers = supplier_offers.annotate(
        display_price=ExpressionWrapper(
            F("price") * Value(supplier_rate),
            output_field=DecimalField(max_digits=24, decimal_places=6),
        ),
    )
    return render(request, "marketplace/tools.html", {
        "category_groups": [
            {"name": category, "tools": category_groups[category]}
            for category in sorted(category_groups, key=str.casefold)
        ],
        "supplier_offers": supplier_offers,
        "selected_service": service,
        "display_currency": display_currency,
        "wallet": wallet,
        "display_wallet_balance": convert_usdt(wallet.balance, display_currency),
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def tool_product_manager(request):
    form = ToolProductForm()
    offer_form = SupplierOfferCreateForm()
    if request.method == "POST" and request.POST.get("form_type") == "supplier_offer":
        offer_form = SupplierOfferCreateForm(request.POST)
        if offer_form.is_valid():
            offer = offer_form.save()
            messages.success(request, f"{offer.name} was added to the supplier listings.")
            return redirect("tool_product_manager")
    elif request.method == "POST":
        form = ToolProductForm(request.POST, request.FILES)
        if form.is_valid():
            product = form.save()
            messages.success(request, f"{product.name} was added to the tool catalog.")
            return redirect("tool_product_manager")

    return render(request, "marketplace/tool_manager.html", {
        "form": form,
        "offer_form": offer_form,
        "form_title": "Add a tool",
        "submit_label": "Add tool",
        "tools": ToolProduct.objects.select_related("supplier").order_by("name"),
        "supplier_offers": SupplierOffer.objects.select_related("supplier"),
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def edit_tool_product(request, tool_id):
    product = get_object_or_404(ToolProduct, pk=tool_id)
    if request.method == "POST":
        form = ToolProductForm(request.POST, request.FILES, instance=product)
        if form.is_valid():
            product = form.save()
            messages.success(request, f"{product.name} was updated.")
            return redirect("tool_product_manager")
    else:
        form = ToolProductForm(instance=product)

    return render(request, "marketplace/tool_manager.html", {
        "form": form,
        "offer_form": SupplierOfferCreateForm(),
        "form_title": f"Edit {product.name}",
        "submit_label": "Save changes",
        "editing_tool": product,
        "tools": ToolProduct.objects.select_related("supplier").order_by("name"),
        "supplier_offers": SupplierOffer.objects.select_related("supplier"),
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@require_POST
def update_supplier_offer(request, offer_id):
    offer = get_object_or_404(SupplierOffer, pk=offer_id)
    form = SupplierOfferForm(request.POST, instance=offer)
    if form.is_valid():
        offer = form.save()
        messages.success(request, f"{offer.name} listing was updated.")
    else:
        messages.error(request, f"Could not update listing: {form.errors.as_text()}")
    return redirect("tool_product_manager")


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def reseller_price_manager(request):
    if request.method == "POST":
        form = ResellerPriceForm(request.POST)
        if form.is_valid():
            price, _ = ResellerPrice.objects.update_or_create(
                reseller=form.cleaned_data["reseller"],
                product=form.cleaned_data["product"],
                defaults={
                    "rental_price_per_day": form.cleaned_data["rental_price_per_day"],
                    "credit_price": form.cleaned_data["credit_price"],
                },
            )
            messages.success(
                request,
                f"Prices for {price.product.name} were saved for {price.reseller.username}.",
            )
            return redirect("reseller_price_manager")
    else:
        form = ResellerPriceForm()

    return render(request, "marketplace/reseller_price_manager.html", {
        "form": form,
        "prices": ResellerPrice.objects.select_related(
            "reseller",
            "product",
        ),
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@require_POST
def delete_reseller_price(request, price_id):
    price = get_object_or_404(ResellerPrice, pk=price_id)
    price.delete()
    messages.success(request, "The reseller-specific price was removed.")
    return redirect("reseller_price_manager")


@user_passes_test(lambda user: user.is_active and user.is_superuser, login_url="login")
def supplier_manager(request):
    return _supplier_form_view(request)


@user_passes_test(lambda user: user.is_active and user.is_superuser, login_url="login")
def edit_supplier(request, supplier_id):
    supplier = get_object_or_404(Supplier, pk=supplier_id)
    return _supplier_form_view(request, supplier)


@user_passes_test(lambda user: user.is_active and user.is_superuser, login_url="login")
@require_POST
def test_supplier_connection(request, supplier_id):
    supplier = get_object_or_404(Supplier, pk=supplier_id)
    if not supplier.is_active:
        messages.error(request, "Activate this supplier before testing its connection.")
    elif supplier.integration_type != Supplier.IntegrationType.REST:
        messages.error(request, "Only REST API suppliers can be connection-tested.")
    else:
        try:
            test_flashx_connection(supplier)
        except (ImproperlyConfigured, SupplierConnectionError) as error:
            messages.error(request, f"Supplier connection failed: {error}")
        else:
            messages.success(
                request,
                "Supplier balance and catalog endpoints responded with valid JSON. "
                "No order was placed.",
            )
    return redirect("supplier_manager")


def _supplier_form_view(request, supplier=None):
    if request.method == "POST":
        form = SupplierForm(request.POST, instance=supplier)
        if form.is_valid():
            try:
                saved_supplier = form.save()
            except ImproperlyConfigured as error:
                form.add_error("api_credentials", str(error))
            else:
                action = "updated" if supplier else "added"
                messages.success(request, f"{saved_supplier.name} was {action} in suppliers.")
                return redirect("supplier_manager")
    else:
        form = SupplierForm(instance=supplier)

    return render(request, "marketplace/supplier_manager.html", {
        "form": form,
        "editing_supplier": supplier,
        "suppliers": Supplier.objects.prefetch_related("products"),
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
def supplier_order_manager(request):
    orders = SupplierOrder.objects.select_related(
        "transaction__wallet__user",
        "supplier",
        "offer",
        "reviewed_by",
    )
    return render(request, "marketplace/supplier_order_manager.html", {
        "open_orders": orders.filter(
            status__in=(
                SupplierOrder.Status.QUEUED,
                SupplierOrder.Status.SUBMITTING,
                SupplierOrder.Status.PROCESSING,
            ),
        ),
        "recent_orders": orders.filter(
            status__in=(
                SupplierOrder.Status.COMPLETED,
                SupplierOrder.Status.FAILED,
            ),
        )[:50],
    })


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@require_POST
def review_supplier_order(request, order_id):
    order = get_object_or_404(
        SupplierOrder.objects.select_related("offer"),
        pk=order_id,
    )
    action = request.POST.get("action")
    note = request.POST.get("review_note", "").strip()
    if action == "complete_activation":
        if order.offer.offer_type != SupplierOffer.OfferType.ACTIVATION:
            messages.error(request, "Manual completion is only available for activation orders.")
            return redirect("supplier_order_manager")
        changed = complete_supplier_order(
            order_id,
            request.user,
            note,
            allow_open=True,
        )
        if changed:
            messages.success(
                request,
                "Customer activation marked successful after distributor confirmation.",
            )
        else:
            messages.warning(request, "This activation order has already been resolved.")
    elif action == "complete":
        changed = complete_supplier_order(order_id, request.user, note)
        if changed:
            messages.success(request, "Supplier order marked successful.")
        else:
            messages.warning(request, "Only processing orders can be reviewed.")
    elif action == "fail":
        if order.offer.offer_type == SupplierOffer.OfferType.ACTIVATION and not note:
            messages.error(request, "Enter a reason before rejecting this activation.")
            return redirect("supplier_order_manager")
        changed = fail_supplier_order(
            order_id,
            request.user,
            note or "Marked failed after supplier review.",
        )
        if changed:
            if order.offer.offer_type == SupplierOffer.OfferType.ACTIVATION:
                messages.success(request, "Activation rejected and refunded.")
            else:
                messages.success(request, "Supplier order marked failed and refunded.")
        else:
            messages.warning(request, "Only processing orders can be reviewed.")
    else:
        messages.error(request, "Choose success or failure for this supplier order.")
    return redirect("supplier_order_manager")


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@require_POST
def toggle_tool_product(request, tool_id):
    product = get_object_or_404(ToolProduct, pk=tool_id)
    product.is_active = not product.is_active
    product.save(update_fields=["is_active"])
    status = "visible to customers" if product.is_active else "hidden from customers"
    messages.success(request, f"{product.name} is now {status}.")
    return redirect("tool_product_manager")


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@require_POST
def delete_tool_product(request, tool_id):
    product = get_object_or_404(ToolProduct, pk=tool_id)
    if (
        product.access_accounts.exists()
        or product.rentals.exists()
        or product.credit_balances.exists()
    ):
        messages.error(
            request,
            f"{product.name} has account, rental, or credit history and cannot be deleted. "
            "Hide it instead to keep those records intact.",
        )
        return redirect("tool_product_manager")

    name = product.name
    icon = product.icon
    product.delete()
    if icon:
        icon.delete(save=False)
    messages.success(request, f"{name} was deleted.")
    return redirect("tool_product_manager")


@user_passes_test(lambda user: user.is_active and user.is_staff, login_url="login")
@transaction.atomic
def tool_account_manager(request):
    expire_tool_accounts()
    account_form = ToolAccessAccountForm()

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_account":
            account_form = ToolAccessAccountForm(request.POST)
            if account_form.is_valid():
                tool = account_form.cleaned_data["tool"]
                access_account = ToolAccessAccount(
                    tool=tool,
                    username=account_form.cleaned_data["username"],
                )
                try:
                    access_account.set_access_password(account_form.cleaned_data["password"])
                    access_account.save()
                except ImproperlyConfigured as error:
                    account_form.add_error(None, str(error))
                else:
                    messages.success(request, f"Account added to the {tool.name} pool.")
                    return redirect("tool_account_manager")
        elif action == "assign_account":
            rental = Rental.objects.select_for_update().filter(
                pk=request.POST.get("rental_id"),
                status=Rental.Status.ACTIVE,
                process_status=Rental.ProcessStatus.SUCCESS,
                access_account__isnull=True,
            ).filter(unexpired_rental_query()).first()
            access_account = ToolAccessAccount.objects.select_for_update().filter(
                pk=request.POST.get("account_id"),
                status=ToolAccessAccount.Status.AVAILABLE,
            ).first()

            if rental is None or access_account is None or access_account.tool_id != rental.tool_id:
                messages.error(request, "That rental or tool account is no longer available to assign.")
            else:
                try:
                    access_account.get_access_password()
                except ImproperlyConfigured:
                    messages.error(request, "The account vault is unavailable. Check its encryption key.")
                else:
                    access_account.status = ToolAccessAccount.Status.ASSIGNED
                    access_account.rental = rental
                    access_account.expires_at = rental.end_date
                    access_account.expires_at_exact = rental.expires_at
                    access_account.save(update_fields=[
                        "status",
                        "rental",
                        "expires_at",
                        "expires_at_exact",
                    ])
                    messages.success(request, f"An account was assigned to rental #{rental.pk}.")
                    return redirect("tool_account_manager")
        elif action == "rotate_account":
            access_account = ToolAccessAccount.objects.select_for_update().filter(
                pk=request.POST.get("account_id"),
                status=ToolAccessAccount.Status.ROTATION_REQUIRED,
            ).first()
            new_password = request.POST.get("new_password", "")

            if access_account is None:
                messages.error(request, "That account is not waiting for password rotation.")
            elif not new_password:
                messages.error(request, "Enter the new password before releasing the account.")
            else:
                try:
                    access_account.set_access_password(new_password)
                except ImproperlyConfigured:
                    messages.error(request, "The account vault is unavailable. Check its encryption key.")
                else:
                    access_account.status = ToolAccessAccount.Status.AVAILABLE
                    access_account.rental = None
                    access_account.expires_at = None
                    access_account.expires_at_exact = None
                    access_account.save(update_fields=[
                        "encrypted_password",
                        "status",
                        "rental",
                        "expires_at",
                        "expires_at_exact",
                    ])
                    messages.success(request, f"{access_account.tool.name} account rotated and released.")
                    return redirect("tool_account_manager")
        else:
            messages.error(request, "Choose a valid account action.")

    unassigned_rentals = list(
        Rental.objects.filter(
            status=Rental.Status.ACTIVE,
            process_status=Rental.ProcessStatus.SUCCESS,
            access_account__isnull=True,
        ).filter(unexpired_rental_query()).select_related("tool", "client")
    )
    for rental in unassigned_rentals:
        rental.available_accounts = ToolAccessAccount.objects.filter(
            tool=rental.tool,
            status=ToolAccessAccount.Status.AVAILABLE,
        )

    context = {
        "account_form": account_form,
        "accounts": ToolAccessAccount.objects.select_related(
            "tool",
            "rental__client",
        ).order_by("tool", "status", "username"),
        "unassigned_rentals": unassigned_rentals,
        "rotation_accounts": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ROTATION_REQUIRED,
        ).select_related("tool", "rental__client"),
        "available_count": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.AVAILABLE,
        ).count(),
        "assigned_count": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ASSIGNED,
        ).count(),
        "rotation_count": ToolAccessAccount.objects.filter(
            status=ToolAccessAccount.Status.ROTATION_REQUIRED,
        ).count(),
    }
    return render(request, "marketplace/tool_account_manager.html", context)


@login_required
@require_POST
@transaction.atomic
def rent_tool(request, tool_id):
    expire_tool_accounts()
    tool = get_object_or_404(
        ToolProduct,
        pk=tool_id,
        is_active=True,
        is_rentable=True,
    )
    if tool.is_server_service:
        messages.error(
            request,
            "Server Services are activation or credit offers, not rental tools. No funds were charged.",
        )
        return _action_redirect(request)
    rental_price, _ = product_prices_for_user(request.user, tool)
    if rental_price < Decimal("0.01"):
        message = "Failed: the tool has an invalid rental price. No funds were charged."
        _record_rental_result(
            request.user,
            tool,
            Rental.ProcessStatus.FAILED,
            message,
        )
        messages.error(request, message)
        return _action_redirect(request)

    amount = rental_price.quantize(Decimal("0.01"))
    wallet, _ = Wallet.objects.select_for_update().get_or_create(user=request.user)
    if wallet.balance < amount:
        message = "Rejected: insufficient wallet balance. No funds were charged."
        _record_rental_result(
            request.user,
            tool,
            Rental.ProcessStatus.REJECTED,
            message,
            amount,
        )
        Transaction.objects.create(
            wallet=wallet,
            transaction_type=Transaction.Type.RENTAL,
            amount=amount,
            status=Transaction.Status.FAILED,
            description=f"Rejected {tool.name} rental: insufficient balance",
            reference=f"RNT-{secrets.token_hex(8).upper()}",
        )
        _prompt_for_wallet_top_up(request, tool.name, amount)
        return _action_redirect(request)

    access_account = ToolAccessAccount.objects.select_for_update().filter(
        tool=tool,
        status=ToolAccessAccount.Status.AVAILABLE,
    ).first()
    if access_account is None:
        message = "Rejected: no tool account is available right now. No funds were charged."
        _record_rental_result(
            request.user,
            tool,
            Rental.ProcessStatus.REJECTED,
            message,
            amount,
        )
        messages.error(request, message)
        return _action_redirect(request)

    try:
        access_account.get_access_password()
    except ImproperlyConfigured:
        message = "Failed: tool access is temporarily unavailable. No funds were charged."
        _record_rental_result(
            request.user,
            tool,
            Rental.ProcessStatus.FAILED,
            message,
            amount,
        )
        messages.error(request, message)
        return _action_redirect(request)

    starts_at = timezone.now()
    expires_at = starts_at + tool.rental_duration
    start_date = timezone.localtime(starts_at).date()
    end_date = timezone.localtime(expires_at).date()
    reference = f"RNT-{secrets.token_hex(8).upper()}"
    rental = Rental.objects.create(
        client=request.user,
        tool=tool,
        title=tool.name,
        item_name=tool.name,
        start_date=start_date,
        end_date=end_date,
        starts_at=starts_at,
        expires_at=expires_at,
        total_amount=amount,
        status=Rental.Status.ACTIVE,
        process_status=Rental.ProcessStatus.SUCCESS,
        process_message=(
            "Success: an individual tool account was assigned to this rental."
        ),
        order_reference=reference,
    )
    access_account.status = ToolAccessAccount.Status.ASSIGNED
    access_account.rental = rental
    access_account.expires_at = rental.end_date
    access_account.expires_at_exact = expires_at
    access_account.save(update_fields=[
        "status",
        "rental",
        "expires_at",
        "expires_at_exact",
    ])
    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    description = f"{tool.name} rental ({tool.rental_duration_display})"
    Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.Type.RENTAL,
        amount=amount,
        description=description,
        reference=reference,
    )
    record_platform_sale(amount, description, reference)
    messages.success(
        request,
        f"{tool.name} rental is active until "
        f"{timezone.localtime(expires_at):%b %d, %Y at %H:%M}.",
        extra_tags="order-success",
    )
    return _action_redirect(request)


@login_required
@never_cache
def rental_access(request, rental_id):
    expire_tool_accounts()
    rental = get_object_or_404(
        Rental.objects.select_related("tool"),
        pk=rental_id,
        client=request.user,
    )
    if rental.process_status != Rental.ProcessStatus.SUCCESS:
        return render(
            request,
            "marketplace/rental_access_unavailable.html",
            {"rental": rental, "reason": rental.process_message or rental.get_process_status_display()},
            status=409,
        )
    if not rental.is_current:
        return render(
            request,
            "marketplace/rental_access_unavailable.html",
            {"rental": rental, "reason": "This rental has expired. Its account is no longer available."},
            status=410,
        )

    account = ToolAccessAccount.objects.filter(
        rental=rental,
        status=ToolAccessAccount.Status.ASSIGNED,
    ).first()
    if account is None:
        return render(
            request,
            "marketplace/rental_access_unavailable.html",
            {
                "rental": rental,
                "reason": (
                    "No tool account is assigned to this rental yet. The administrator "
                    "needs to add an available account and attach it to this rental."
                ),
            },
            status=409,
        )

    try:
        account_password = account.get_access_password()
    except ImproperlyConfigured:
        return render(
            request,
            "marketplace/rental_access_unavailable.html",
            {
                "rental": rental,
                "reason": "The account vault is unavailable. Please contact the administrator.",
            },
            status=503,
        )

    return render(request, "marketplace/rental_access.html", {
        "rental": rental,
        "order_id": rental.order_reference or f"RENTAL-{rental.pk}",
        "account_username": account.username,
        "account_password": account_password,
    })


@login_required
@require_POST
@transaction.atomic
def buy_supplier_offer(request, offer_id):
    offer = get_object_or_404(
        SupplierOffer.objects.select_related("supplier"),
        pk=offer_id,
        is_active=True,
        supplier__is_active=True,
    )
    if offer.offer_type == SupplierOffer.OfferType.RENTAL:
        messages.error(
            request,
            "Supplier rentals are not available. Choose an owned tool with available rental credentials.",
        )
        return _action_redirect(request)
    email_form = CreditPurchaseForm(request.POST)
    if not email_form.is_valid():
        messages.error(request, "Enter a valid email registered with the service provider.")
        return _action_redirect(request)
    customer_email = email_form.cleaned_data["customer_email"]

    amount = offer.price.quantize(Decimal("0.01"))
    if amount < Decimal("0.01"):
        messages.error(request, "This supplier offer has an invalid price.")
        return _action_redirect(request)

    wallet, _ = Wallet.objects.select_for_update().get_or_create(user=request.user)
    if wallet.balance < amount:
        reference = f"SUP-{secrets.token_hex(8).upper()}"
        Transaction.objects.create(
            wallet=wallet,
            transaction_type=(
                Transaction.Type.ACTIVATION
                if offer.offer_type == SupplierOffer.OfferType.ACTIVATION
                else Transaction.Type.CREDITS
            ),
            amount=amount,
            status=Transaction.Status.FAILED,
            description=f"Rejected {offer.name}: insufficient balance",
            reference=reference,
            customer_email=customer_email,
        )
        _prompt_for_wallet_top_up(request, offer.name, amount)
        return _action_redirect(request)

    reference = f"SUP-{secrets.token_hex(8).upper()}"
    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    supplier_transaction = Transaction.objects.create(
        wallet=wallet,
        transaction_type=(
            Transaction.Type.ACTIVATION
            if offer.offer_type == SupplierOffer.OfferType.ACTIVATION
            else Transaction.Type.CREDITS
        ),
        amount=amount,
        status=Transaction.Status.PENDING,
        description=offer.name,
        reference=reference,
        customer_email=customer_email,
    )
    manual_fulfillment = (
        offer.supplier.integration_type == Supplier.IntegrationType.MANUAL
    )
    is_activation = offer.offer_type == SupplierOffer.OfferType.ACTIVATION
    SupplierOrder.objects.create(
        transaction=supplier_transaction,
        supplier=offer.supplier,
        offer=offer,
        status=(
            SupplierOrder.Status.PROCESSING
            if manual_fulfillment
            else SupplierOrder.Status.QUEUED
        ),
        scheduled_at=(
            timezone.now()
            if manual_fulfillment
            else timezone.now() + timedelta(seconds=random.randint(120, 295))
        ),
        status_message=(
            "Awaiting manual fulfillment by staff."
            if manual_fulfillment
            else ""
        ),
    )
    if manual_fulfillment and is_activation:
        message = (
            f"Your activation request for {customer_email} was sent for manual review. "
            "Staff will update your order after checking with the distributor."
        )
    elif manual_fulfillment:
        message = (
            f"Your credit order for {customer_email} was sent for manual review. "
            "Staff will update your order after checking with the distributor."
        )
    elif is_activation:
        message = (
            f"Your activation for {customer_email} has been queued. "
            "Please allow 2–5 minutes for processing. Refresh order history for updates."
        )
    else:
        message = (
            f"Your credit order for {customer_email} has been queued. "
            "Please allow 2–5 minutes for processing. Refresh order history for updates."
        )
    messages.info(
        request,
        message,
        extra_tags=" ".join((
            "order-success",
            "activation-order-success" if is_activation else "credit-order-success",
            "order-pending",
        )),
    )
    return _action_redirect(request)


@login_required
@require_POST
@transaction.atomic
def buy_credits(request, tool_id):
    tool = get_object_or_404(
        ToolProduct,
        pk=tool_id,
        is_active=True,
        supports_credits=True,
    )
    _, credit_price = product_prices_for_user(request.user, tool)
    email_form = CreditPurchaseForm(request.POST)
    if not email_form.is_valid():
        messages.error(request, "Enter a valid email registered with the service provider.")
        return _action_redirect(request)
    customer_email = email_form.cleaned_data["customer_email"]

    if credit_price < Decimal("1.00"):
        messages.error(request, "Credit prices must be at least 1.00 USDT each.")
        return _action_redirect(request)

    try:
        quantity = int(request.POST.get("quantity", "1"))
    except (TypeError, ValueError):
        quantity = 0

    if not 1 <= quantity <= 1000:
        messages.error(request, "Choose a credit amount from 1 to 1,000.")
        return _action_redirect(request)

    amount = (credit_price * quantity).quantize(Decimal("0.01"))
    wallet, _ = Wallet.objects.select_for_update().get_or_create(user=request.user)
    if wallet.balance < amount:
        _prompt_for_wallet_top_up(request, tool.name, amount)
        return _action_redirect(request)

    credit_balance, _ = CreditBalance.objects.select_for_update().get_or_create(
        user=request.user,
        product=tool,
    )
    credit_balance.balance += quantity
    credit_balance.save(update_fields=["balance"])
    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    reference = f"CRD-{secrets.token_hex(8).upper()}"
    Transaction.objects.create(
        wallet=wallet,
        transaction_type=Transaction.Type.CREDITS,
        amount=amount,
        description=f"{quantity} {tool.name} credit{'s' if quantity != 1 else ''}",
        reference=reference,
        customer_email=customer_email,
    )
    record_platform_sale(
        amount,
        f"{quantity} {tool.name} credit{'s' if quantity != 1 else ''}",
        reference,
    )
    messages.success(
        request,
        (
            f"{quantity} {tool.name} credit"
            f"{'' if quantity == 1 else 's'} added to your account."
        ),
        extra_tags="order-success credit-order-success internal-credit-order",
    )
    return _action_redirect(request)
