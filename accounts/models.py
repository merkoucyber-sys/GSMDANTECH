from django.conf import settings
from django.db import models
from django.contrib.auth.models import AbstractUser
from django.utils import timezone


class User(AbstractUser):
    class Role(models.TextChoices):
        CLIENT = "client", "Client"
        RESELLER = "reseller", "Reseller"
        STAFF = "staff", "Staff"
        ADMIN = "admin", "Admin"

    class DisplayCurrency(models.TextChoices):
        USDT = "USDT", "USDT"
        KES = "KES", "Kenyan shilling (KES)"
        USD = "USD", "US dollar (USD)"
        UGX = "UGX", "Ugandan shilling (UGX)"
        TZS = "TZS", "Tanzanian shilling (TZS)"

    email = models.EmailField(unique=True)

    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    role = models.CharField(
        max_length=10,
        choices=Role.choices,
        default=Role.RESELLER,
    )
    display_currency = models.CharField(
        max_length=8,
        choices=DisplayCurrency.choices,
        default=DisplayCurrency.USDT,
    )

    date_registered = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return self.username


class ResellerAPIKey(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_key",
    )
    key_hash = models.CharField(max_length=64, unique=True)
    key_prefix = models.CharField(max_length=16)
    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"API key for {self.user.username}"