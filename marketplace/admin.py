from django.contrib import admin
from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.contrib import messages
from django.db.models import Q
from django.utils import timezone

from .models import CreditBalance, Rental, ToolAccessAccount, ToolProduct
from .credentials import encrypt_secret
from .services import unexpired_rental_query


@admin.register(ToolProduct)
class ToolProductAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "rental_duration_display",
        "rental_price_per_day",
        "credit_price",
        "is_frequently_bought",
        "is_active",
    )
    list_filter = ("is_active", "is_frequently_bought")
    search_fields = ("name",)


@admin.register(CreditBalance)
class CreditBalanceAdmin(admin.ModelAdmin):
    list_display = ("user", "product", "balance")
    search_fields = ("user__username", "product__name")


class ToolAccessAccountAdminForm(forms.ModelForm):
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput,
        help_text="Enter a new password when adding an account or releasing one after rotation.",
    )

    class Meta:
        model = ToolAccessAccount
        fields = ("tool", "username", "status", "rental")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        eligible_rentals = Rental.objects.filter(
            status=Rental.Status.ACTIVE,
            process_status=Rental.ProcessStatus.SUCCESS,
        ).filter(
            unexpired_rental_query(),
            Q(access_account__isnull=True),
        )
        if self.instance.pk:
            eligible_rentals = eligible_rentals | Rental.objects.filter(
                access_account=self.instance,
            )
        self.fields["rental"].queryset = eligible_rentals.distinct()
        self.fields["rental"].required = False

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        status = cleaned_data.get("status")
        tool = cleaned_data.get("tool")
        rental = cleaned_data.get("rental")

        if not self.instance.pk and not password:
            self.add_error("password", "A password is required for a new tool account.")
        if (
            self.instance.pk
            and self.instance.status != ToolAccessAccount.Status.AVAILABLE
            and status == ToolAccessAccount.Status.AVAILABLE
            and not password
        ):
            self.add_error("password", "Enter the rotated password before releasing this account.")
        if (
            self.instance.pk
            and self.instance.status == ToolAccessAccount.Status.ASSIGNED
            and status != ToolAccessAccount.Status.ASSIGNED
        ):
            self.add_error("status", "This account is assigned until its rental expires.")
        if (
            self.instance.pk
            and self.instance.status != ToolAccessAccount.Status.AVAILABLE
            and tool != self.instance.tool
        ):
            self.add_error("tool", "An assigned or rotating account cannot be moved to another tool.")
        if (
            status == ToolAccessAccount.Status.AVAILABLE
            and self.instance.pk
            and self.instance.status not in (
                ToolAccessAccount.Status.AVAILABLE,
                ToolAccessAccount.Status.ROTATION_REQUIRED,
            )
        ):
            self.add_error("status", "Only a rotation-required account can be released.")
        if (
            self.instance.pk
            and self.instance.status == ToolAccessAccount.Status.ASSIGNED
            and (
                self.instance.expires_at_exact
                and self.instance.expires_at_exact >= timezone.now()
                or not self.instance.expires_at_exact
                and self.instance.expires_at
                and self.instance.expires_at >= timezone.localdate()
            )
            and status == ToolAccessAccount.Status.ROTATION_REQUIRED
        ):
            self.add_error("status", "This account cannot be rotated before its rental expires.")
        if status == ToolAccessAccount.Status.ASSIGNED and not rental:
            self.add_error("rental", "Choose the paid rental this account will fulfill.")
        if status == ToolAccessAccount.Status.AVAILABLE and rental:
            self.add_error("rental", "Remove the rental before making this account available.")
        if rental:
            if rental.tool_id != getattr(tool, "pk", None):
                self.add_error("rental", "The rental must be for the selected tool.")
            if (
                rental.status != Rental.Status.ACTIVE
                or rental.process_status != Rental.ProcessStatus.SUCCESS
                or not rental.is_current
            ):
                self.add_error("rental", "Only a current successful rental can receive an account.")

        if password:
            try:
                self.encrypted_password = encrypt_secret(password)
            except ImproperlyConfigured as error:
                raise ValidationError(str(error)) from error
        return cleaned_data


@admin.register(ToolAccessAccount)
class ToolAccessAccountAdmin(admin.ModelAdmin):
    form = ToolAccessAccountAdminForm
    list_display = (
        "tool",
        "username",
        "status",
        "rental",
        "expires_at",
        "expires_at_exact",
    )
    list_filter = ("tool", "status")
    search_fields = ("username", "rental__client__email")
    readonly_fields = ("expires_at", "expires_at_exact", "created_at")
    fields = (
        "tool",
        "username",
        "password",
        "status",
        "rental",
        "expires_at",
        "expires_at_exact",
        "created_at",
    )

    def get_queryset(self, request):
        from .services import expire_tool_accounts

        expire_tool_accounts()
        return super().get_queryset(request)

    def save_model(self, request, obj, form, change):
        if hasattr(form, "encrypted_password"):
            obj.encrypted_password = form.encrypted_password
        if obj.status == ToolAccessAccount.Status.AVAILABLE:
            obj.rental = None
            obj.expires_at = None
            obj.expires_at_exact = None
        elif obj.status == ToolAccessAccount.Status.ASSIGNED and obj.rental:
            obj.expires_at = obj.rental.end_date
            obj.expires_at_exact = obj.rental.expires_at
        super().save_model(request, obj, form, change)


@admin.register(Rental)
class RentalAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "client",
        "tool",
        "start_date",
        "end_date",
        "expires_at",
        "total_amount",
        "status",
        "process_status",
    )
    list_filter = ("status", "process_status", "start_date")
    search_fields = ("title", "item_name", "client__username", "client__email")
    actions = ("cancel_pending_requests",)

    @admin.action(description="Cancel selected pending requests")
    def cancel_pending_requests(self, request, queryset):
        pending = queryset.filter(process_status=Rental.ProcessStatus.PENDING)
        cancelled_count = 0
        for rental in pending:
            rental.process_status = Rental.ProcessStatus.CANCELLED
            rental.process_message = "Cancelled by an administrator."
            rental.save(update_fields=("process_status", "process_message"))
            cancelled_count += 1

        if cancelled_count:
            messages.success(request, f"{cancelled_count} pending request(s) cancelled.")
        else:
            messages.warning(request, "No selected requests were pending, so none were cancelled.")
