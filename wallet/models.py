from decimal import Decimal
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.core.validators import MinValueValidator


class Wallet(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="wallet",
    )
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=8, default="USDT")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} - {self.currency} {self.balance}"


class ExchangeRate(models.Model):
    class Currency(models.TextChoices):
        KES = "KES", "Kenyan shilling (KES)"
        USD = "USD", "US dollar (USD)"
        UGX = "UGX", "Ugandan shilling (UGX)"
        TZS = "TZS", "Tanzanian shilling (TZS)"

    currency = models.CharField(max_length=8, choices=Currency.choices, unique=True)
    units_per_usdt = models.DecimalField(
        max_digits=16,
        decimal_places=6,
        validators=[MinValueValidator(Decimal("0.000001"))],
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("currency",)

    def __str__(self):
        return f"1 USDT = {self.units_per_usdt} {self.currency}"


class Transaction(models.Model):
    class Type(models.TextChoices):
        DEPOSIT = "deposit", "Deposit"
        WITHDRAWAL = "withdrawal", "Withdrawal"
        RENTAL = "rental", "Rental payment"
        CREDITS = "credits", "Tool credits"
        ACTIVATION = "activation", "Supplier activation"
        LICENSE = "license", "Supplier license"
        REFUND = "refund", "Refund"
        SALE_INCOME = "sale_income", "Sale income"

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        PENDING = "pending", "Pending"
        FAILED = "failed", "Failed"

    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name="transactions")
    transaction_type = models.CharField(max_length=20, choices=Type.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    description = models.CharField(max_length=255)
    reference = models.CharField(max_length=64, unique=True)
    customer_email = models.EmailField(blank=True)
    api_idempotency_key_hash = models.CharField(max_length=64, blank=True)
    api_request_fingerprint = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=("wallet", "api_idempotency_key_hash"),
                condition=~models.Q(api_idempotency_key_hash=""),
                name="wallet_unique_api_idempotency_key",
            ),
        ]

    def __str__(self):
        return f"{self.transaction_type}: {self.amount}"


class Payment(models.Model):
    class Provider(models.TextChoices):
        MPESA_STK = "mpesa_stk", "M-Pesa STK Push"
        MPESA_PAYBILL = "mpesa_paybill", "M-Pesa Paybill"
        FLUTTERWAVE_CARD = "flutterwave_card", "Visa / Card"
        BINANCE_PAY = "binance_pay", "Binance Pay"
        PAYPAL = "paypal", "PayPal"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        VERIFYING = "verifying", "Verifying"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name="payments")
    reference = models.CharField(max_length=36, unique=True)
    account_reference = models.CharField(max_length=12, unique=True)
    provider = models.CharField(max_length=24, choices=Provider.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    charge_amount = models.DecimalField(max_digits=14, decimal_places=2)
    charge_currency = models.CharField(max_length=8)
    exchange_rate = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
    )
    phone_number = models.CharField(max_length=16, blank=True)
    provider_reference = models.CharField(max_length=128, blank=True, db_index=True)
    provider_transaction_id = models.CharField(
        max_length=128,
        null=True,
        blank=True,
    )
    checkout_url = models.URLField(max_length=1000, blank=True)
    qr_code_url = models.URLField(max_length=1000, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=("provider", "provider_transaction_id"),
                condition=models.Q(provider_transaction_id__isnull=False),
                name="wallet_unique_provider_transaction",
            ),
        ]

    def __str__(self):
        return f"{self.provider}: {self.reference} ({self.status})"


class PaymentInstructions(models.Model):
    bank_name = models.CharField(max_length=100, blank=True)
    bank_account_name = models.CharField(max_length=100, blank=True)
    bank_account_number = models.CharField(max_length=64, blank=True)
    bank_instructions = models.TextField(blank=True)
    mpesa_paybill_number = models.CharField(max_length=32, blank=True)
    mpesa_till_number = models.CharField(max_length=32, blank=True)
    mpesa_instructions = models.TextField(blank=True)
    paypal_email = models.EmailField(blank=True)
    paypal_instructions = models.TextField(blank=True)
    binance_pay_id = models.CharField(max_length=100, blank=True)
    binance_instructions = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "payment instructions"
        verbose_name_plural = "payment instructions"

    def __str__(self):
        return "Customer payment instructions"


class ManualDepositClaim(models.Model):
    class Method(models.TextChoices):
        BANK = "bank", "Bank transfer"
        MPESA = "mpesa", "M-Pesa"
        PAYPAL = "paypal", "PayPal"
        BINANCE_PAY = "binance_pay", "Binance Pay"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    wallet = models.ForeignKey(
        Wallet,
        on_delete=models.CASCADE,
        related_name="manual_deposit_claims",
    )
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    method = models.CharField(max_length=16, choices=Method.choices)
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("1.00"))],
    )
    transaction_reference = models.CharField(max_length=128)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_manual_deposit_claims",
    )
    review_note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=("method", "transaction_reference"),
                name="wallet_unique_manual_deposit_reference",
            ),
        ]

    def __str__(self):
        return f"{self.get_method_display()}: {self.amount} ({self.status})"
