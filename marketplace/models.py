from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from .credentials import decrypt_secret, encrypt_secret


class Supplier(models.Model):
    class IntegrationType(models.TextChoices):
        MANUAL = "manual", "Manual fulfillment"
        REST = "rest", "REST API"
        DHRU_FUSION = "dhru_fusion", "Dhru Fusion"

    name = models.CharField(max_length=120, unique=True)
    integration_type = models.CharField(
        max_length=12,
        choices=IntegrationType.choices,
        default=IntegrationType.MANUAL,
    )
    api_base_url = models.URLField(blank=True)
    api_username = models.CharField(max_length=254, blank=True)
    api_credentials_encrypted = models.TextField(blank=True, editable=False)
    api_config = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name

    @property
    def has_api_credentials(self):
        return bool(self.api_credentials_encrypted)

    @property
    def uses_api(self):
        return self.integration_type in (
            self.IntegrationType.REST,
            self.IntegrationType.DHRU_FUSION,
        )

    @property
    def has_configured_order_status_api(self):
        return bool(
            self.integration_type == self.IntegrationType.REST
            and isinstance(self.api_config, dict)
            and self.api_config.get("status")
        )

    def set_api_credentials(self, credentials):
        self.api_credentials_encrypted = encrypt_secret(credentials)

    def get_api_credentials(self):
        return decrypt_secret(self.api_credentials_encrypted)


class ResellerAPISettings(models.Model):
    id = models.PositiveSmallIntegerField(
        primary_key=True,
        default=1,
        editable=False,
    )
    public_site_url = models.URLField(
        default="https://gsmdantech.up.railway.app",
    )
    is_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return "Reseller API settings"


class ToolProduct(models.Model):
    class RentalDurationUnit(models.TextChoices):
        HOURS = "hours", "Hours"
        DAYS = "days", "Days"
        MONTHS = "months", "Months"

    name = models.CharField(max_length=120, unique=True)
    category = models.CharField(max_length=80, default="Other")
    description = models.CharField(max_length=255)
    official_website = models.URLField(max_length=500, blank=True)
    icon = models.ImageField(upload_to="tool_icons/", blank=True)
    rental_price_per_day = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    rental_duration_value = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
    )
    rental_duration_unit = models.CharField(
        max_length=8,
        choices=RentalDurationUnit.choices,
        default=RentalDurationUnit.DAYS,
    )
    is_frequently_bought = models.BooleanField(default=False)
    is_rentable = models.BooleanField(default=True)
    supports_credits = models.BooleanField(default=True)
    credit_price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(1.00)],
    )
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
    )
    supplier_product_code = models.CharField(max_length=128, blank=True)
    supplier_cost = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name

    @property
    def is_server_service(self):
        return slugify(self.category) == "server-services"

    @property
    def rental_duration(self):
        if self.rental_duration_unit == self.RentalDurationUnit.HOURS:
            return timedelta(hours=self.rental_duration_value)
        if self.rental_duration_unit == self.RentalDurationUnit.MONTHS:
            return timedelta(days=self.rental_duration_value * 30)
        return timedelta(days=self.rental_duration_value)

    @property
    def rental_duration_display(self):
        unit = self.rental_duration_unit[:-1]
        if self.rental_duration_value != 1:
            unit += "s"
        return f"{self.rental_duration_value} {unit}"

    @property
    def is_hot_sale(self):
        return (
            self.is_rentable
            and not self.is_server_service
            and self.rental_duration <= timedelta(hours=24)
        )


class SupplierOffer(models.Model):
    class OfferType(models.TextChoices):
        RENTAL = "rental", "Rental"
        ACTIVATION = "activation", "Activation"
        LICENSE = "license", "License"
        CREDITS = "credits", "Credits"

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="offers",
    )
    name = models.CharField(max_length=120, unique=True)
    offer_type = models.CharField(max_length=12, choices=OfferType.choices)
    duration = models.CharField(max_length=40)
    description = models.CharField(max_length=255)
    service_id = models.CharField(max_length=128, blank=True)
    requires_registered_email = models.BooleanField(default=False)
    price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("offer_type", "duration")

    def save(self, *args, **kwargs):
        self.requires_registered_email = self.offer_type in (
            self.OfferType.ACTIVATION,
            self.OfferType.LICENSE,
            self.OfferType.CREDITS,
        )
        if (
            self.offer_type == self.OfferType.RENTAL
            and self.supplier_id
            and self.supplier.integration_type == Supplier.IntegrationType.MANUAL
        ):
            self.requires_registered_email = True
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {
                "requires_registered_email",
            }
        super().save(*args, **kwargs)

    @property
    def customer_delivery_label(self):
        if (
            self.supplier.integration_type == Supplier.IntegrationType.MANUAL
            and self.offer_type in (
                self.OfferType.ACTIVATION,
                self.OfferType.CREDITS,
            )
        ):
            return "Manual processing"
        if (
            self.offer_type == self.OfferType.RENTAL
            and self.supplier.integration_type == Supplier.IntegrationType.REST
        ):
            return "Instant API"
        if self.offer_type == self.OfferType.ACTIVATION:
            if self.supplier.uses_api:
                return "Instant"
            return "Manual processing"
        if self.offer_type == self.OfferType.LICENSE:
            return "Instant API" if self.supplier.uses_api else "Manual processing"
        if self.offer_type == self.OfferType.CREDITS:
            if "phoenix" in self.name.casefold():
                return "Instant · 5–15 minutes"
            return "5–15 minutes"
        return self.duration

    def __str__(self):
        return f"{self.name} ({self.duration})"


class SupplierOrder(models.Model):
    SUPPLIER_BALANCE_INSUFFICIENT_PREFIX = "Supplier account balance insufficient:"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SUBMITTING = "submitting", "Submitting"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    transaction = models.OneToOneField(
        "wallet.Transaction",
        on_delete=models.CASCADE,
        related_name="supplier_order",
    )
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="orders",
    )
    offer = models.ForeignKey(
        SupplierOffer,
        on_delete=models.PROTECT,
        related_name="orders",
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.QUEUED,
    )
    scheduled_at = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    provider_reference = models.CharField(max_length=128, blank=True, db_index=True)
    status_message = models.CharField(max_length=255, blank=True)
    provider_login_username = models.CharField(max_length=254, blank=True)
    provider_login_password_encrypted = models.TextField(blank=True, editable=False)
    provider_login_expires_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_supplier_orders",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.offer.name} for {self.transaction.customer_email} ({self.status})"

    @property
    def supplier_balance_insufficient(self):
        return self.status_message.startswith(
            self.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX,
        )

    @property
    def has_provider_login(self):
        return bool(
            self.provider_login_username
            and self.provider_login_password_encrypted
        )

    def set_provider_login(self, username, password, expires_at=None):
        self.provider_login_username = username[:254]
        self.provider_login_password_encrypted = encrypt_secret(password)
        self.provider_login_expires_at = expires_at

    def get_provider_login_password(self):
        return decrypt_secret(self.provider_login_password_encrypted)


class ResellerPrice(models.Model):
    reseller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reseller_prices",
    )
    product = models.ForeignKey(
        ToolProduct,
        on_delete=models.CASCADE,
        related_name="reseller_prices",
    )
    rental_price_per_day = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    credit_price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(1.00)],
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("reseller__username", "product__name")
        constraints = [
            models.UniqueConstraint(
                fields=("reseller", "product"),
                name="unique_reseller_product_price",
            ),
        ]

    def clean(self):
        super().clean()
        if self.reseller_id and self.reseller.role != "reseller":
            raise ValidationError({
                "reseller": "Custom prices can only be assigned to reseller accounts."
            })

    def __str__(self):
        return f"{self.reseller.username}: {self.product.name}"


class CreditBalance(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tool_credit_balances",
    )
    product = models.ForeignKey(
        ToolProduct,
        on_delete=models.CASCADE,
        related_name="credit_balances",
    )
    balance = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "product"), name="unique_user_tool_credits"),
        ]

    def __str__(self):
        return f"{self.user.username}: {self.product.name} ({self.balance} credits)"


class ToolAccessAccount(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        ASSIGNED = "assigned", "Assigned"
        ROTATION_REQUIRED = "rotation_required", "Rotation required"
        DISABLED = "disabled", "Disabled"

    tool = models.ForeignKey(
        ToolProduct,
        on_delete=models.PROTECT,
        related_name="access_accounts",
    )
    username = models.CharField(max_length=254)
    encrypted_password = models.TextField(editable=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.AVAILABLE)
    rental = models.OneToOneField(
        "Rental",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="access_account",
    )
    expires_at = models.DateField(null=True, blank=True)
    expires_at_exact = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("tool", "id")
        constraints = [
            models.UniqueConstraint(fields=("tool", "username"), name="unique_tool_access_login"),
        ]

    def __str__(self):
        return f"{self.tool.name}: {self.username} ({self.get_status_display()})"

    def set_access_password(self, password):
        self.encrypted_password = encrypt_secret(password)

    def get_access_password(self):
        return decrypt_secret(self.encrypted_password)


class Rental(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    class ProcessStatus(models.TextChoices):
        PENDING = "pending", "In progress"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="rentals",
    )
    tool = models.ForeignKey(
        ToolProduct,
        on_delete=models.PROTECT,
        related_name="rentals",
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=160)
    item_name = models.CharField(max_length=160)
    start_date = models.DateField()
    end_date = models.DateField()
    starts_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    process_status = models.CharField(
        max_length=10,
        choices=ProcessStatus.choices,
        default=ProcessStatus.SUCCESS,
    )
    process_message = models.CharField(max_length=255, blank=True)
    order_reference = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.title} - {self.client.username}"

    @property
    def is_current(self):
        if self.status != self.Status.ACTIVE:
            return False
        if self.expires_at:
            return self.expires_at > timezone.now()
        return self.end_date >= timezone.localdate()
