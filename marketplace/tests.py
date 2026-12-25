from datetime import datetime, timedelta, timezone as datetime_timezone
from io import BytesIO
from decimal import Decimal
from importlib import import_module
import json
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from cryptography.fernet import Fernet
from PIL import Image

from accounts.forms import AccountForm
from marketplace.forms import ToolProductForm
from marketplace.order_services import process_due_supplier_orders
from marketplace.models import (
    CreditBalance,
    Rental,
    ResellerPrice,
    Supplier,
    SupplierOrder,
    SupplierOffer,
    ToolAccessAccount,
    ToolProduct,
)
from marketplace.supplier_api import SupplierConnectionError, place_flashx_order
from marketplace.suppliers import SupplierAdapterUnavailable, supplier_adapters
from wallet.models import ExchangeRate, Transaction


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
    PLATFORM_OWNER_EMAIL="platform-owner@example.com",
)
class ToolMarketplaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="repairer",
            email="repairer@example.com",
            password="Zebra!Safe432",
        )
        self.platform_owner = get_user_model().objects.create_superuser(
            username="platform-owner",
            email="platform-owner@example.com",
            password="Zebra!Safe432",
        )
        self.amt = ToolProduct.objects.get(name="AMT Tool")
        self.access_account = ToolAccessAccount(
            tool=self.amt,
            username="amt-rental-demo@example.test",
        )
        self.access_account.set_access_password("demo-password")
        self.access_account.save()
        self.wallet = self.user.wallet
        self.client.force_login(self.user)

    def test_seed_catalog_lists_repair_tools_and_credit_prices(self):
        self.assertEqual(ToolProduct.objects.count(), 3)
        self.assertEqual(self.amt.rental_price_per_day, Decimal("0.50"))
        self.assertEqual(self.amt.credit_price, Decimal("1.00"))
        self.assertNotEqual(self.access_account.encrypted_password, "demo-password")
        self.assertEqual(self.access_account.get_access_password(), "demo-password")

    def test_dashboard_shows_catalog_and_actual_wallet_balance(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "AMT Tool")
        self.assertContains(response, "0.50 USDT")
        self.assertContains(response, "0.00 USDT")
        self.assertContains(
            response,
            'class="dashboard-shell tool-marketplace-shell customer-portal"',
        )
        self.assertContains(response, "Place an order")
        self.assertContains(response, "Order History")
        self.assertContains(response, '<a href="/"><span>⌂</span> Home</a>', html=True)
        self.assertContains(response, "data-auth-theme-toggle")

    def test_tool_catalog_page_shows_rental_and_credit_prices(self):
        response = self.client.get(reverse("tool_catalog"))
        self.assertContains(response, "AMT Tool")
        self.assertContains(response, "0.50 USDT")
        self.assertContains(response, "1.00 USDT")
        self.assertContains(response, "1 account")
        self.assertContains(response, "Place an order")
        self.assertContains(response, 'option value="server-credits"')
        self.assertContains(response, 'option value="rentals"')
        self.assertContains(response, "Server &amp; Credits")
        self.assertContains(response, 'id="catalog-type-filter"')
        self.assertContains(response, 'id="tool-search"')
        self.assertNotContains(response, "Rent owned tools")
        self.assertContains(self.client.get(reverse("home")), "Order History")
        self.assertContains(response, "IMEI Service")
        self.assertContains(response, 'class="dashboard-shell tool-marketplace-shell"')
        self.assertContains(response, 'name="customer_email"')
        self.assertContains(response, "Registered service email")
        activation = SupplierOffer.objects.filter(
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            is_active=True,
        ).first()
        self.assertIsNotNone(activation)
        self.assertContains(
            response,
            f'data-order-dialog-open="catalog-offer-{activation.pk}"',
        )
        self.assertContains(
            response,
            f'action="{reverse("buy_supplier_offer", args=[activation.pk])}"',
        )
        self.assertContains(
            response,
            f'data-order-dialog-open="catalog-rental-{self.amt.pk}"',
        )
        self.assertContains(
            response,
            f'action="{reverse("rent_tool", args=[self.amt.pk])}"',
        )
        self.assertContains(response, "Fixed term · 1 day")
        self.assertContains(
            response,
            f'data-order-dialog-open="catalog-credit-{self.amt.pk}"',
        )
        self.assertContains(response, 'class="order-detail-dialog catalog-order-dialog"')

    def test_tool_library_requires_login_and_lists_only_active_official_links(self):
        self.amt.official_website = "https://official.example/tool"
        self.amt.save(update_fields=["official_website"])
        hidden_tool = ToolProduct.objects.exclude(pk=self.amt.pk).first()
        hidden_tool.official_website = "https://hidden.example/tool"
        hidden_tool.is_active = False
        hidden_tool.save(update_fields=["official_website", "is_active"])

        self.client.logout()
        response = self.client.get(reverse("tool_library"))
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('tool_library')}",
        )

        self.client.force_login(self.user)
        library = self.client.get(reverse("tool_library"))
        catalog = self.client.get(reverse("tool_catalog"))
        home = self.client.get(reverse("home"))

        self.assertContains(library, "Tools Library")
        self.assertContains(library, "https://official.example/tool")
        self.assertNotContains(library, "https://hidden.example/tool")
        self.assertContains(catalog, 'href="https://official.example/tool"')
        self.assertContains(catalog, "Open tool")
        self.assertContains(home, 'href="https://official.example/tool"')
        self.assertNotContains(home, "Tools Library")

    def test_staff_can_add_only_https_official_tool_websites(self):
        self.client.force_login(self.platform_owner)
        edit_url = reverse("edit_tool_product", args=[self.amt.pk])
        form_data = {
            "name": self.amt.name,
            "category": self.amt.category,
            "description": self.amt.description,
            "official_website": "http://official.example/tool",
            "rental_price_per_day": self.amt.rental_price_per_day,
            "rental_duration_value": self.amt.rental_duration_value,
            "rental_duration_unit": self.amt.rental_duration_unit,
            "is_rentable": "on",
            "supports_credits": "on",
            "credit_price": self.amt.credit_price,
            "supplier_cost": self.amt.supplier_cost,
            "is_active": "on",
        }

        rejected = self.client.post(edit_url, form_data)
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "Official tool websites must use HTTPS.")

        form_data["official_website"] = "https://official.example/tool"
        saved = self.client.post(edit_url, form_data)
        self.assertRedirects(saved, reverse("tool_product_manager"))
        self.amt.refresh_from_db()
        self.assertEqual(self.amt.official_website, "https://official.example/tool")

    def test_homepage_opens_order_dialogs_for_rent_credit_and_activation(self):
        response = self.client.get(reverse("home"))
        activation = SupplierOffer.objects.filter(
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            is_active=True,
        ).first()

        self.assertIsNotNone(activation)
        self.assertContains(response, "data-auth-theme-toggle")
        self.assertContains(
            response,
            f'action="{reverse("rent_tool", args=[self.amt.pk])}"',
        )
        self.assertContains(
            response,
            f'action="{reverse("buy_credits", args=[self.amt.pk])}"',
        )
        self.assertContains(
            response,
            f'action="{reverse("buy_supplier_offer", args=[activation.pk])}"',
        )
        self.assertContains(
            response,
            f'data-order-dialog-open="home-order-tool-featured-{self.amt.pk}"',
        )
        self.assertContains(
            response,
            f'id="home-order-tool-featured-{self.amt.pk}"',
        )
        self.assertContains(
            response,
            f'data-order-dialog-open="home-order-offer-activations-{activation.pk}"',
        )
        self.assertContains(response, 'class="order-detail-dialog home-order-dialog"')
        self.assertNotContains(response, "home-product-entry")
        self.assertContains(response, "Rent for")
        self.assertContains(response, "Buy credits")
        self.assertContains(response, "Activate")
        self.assertContains(response, 'name="next" value="/"')

        rent_response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"next": reverse("home")},
        )
        self.assertEqual(rent_response.status_code, 302)
        self.assertEqual(rent_response["Location"], reverse("home"))
        self.assertContains(
            self.client.get(reverse("home")),
            'data-low-balance-popup',
        )

    def test_reseller_specific_prices_are_displayed_and_charged(self):
        reseller = get_user_model().objects.create_user(
            username="reseller",
            email="reseller@example.com",
            password="Zebra!Safe432",
            role=get_user_model().Role.RESELLER,
        )
        reseller_wallet = reseller.wallet
        reseller_wallet.balance = Decimal("5.00")
        reseller_wallet.save(update_fields=["balance"])
        ResellerPrice.objects.create(
            reseller=reseller,
            product=self.amt,
            rental_price_per_day=Decimal("0.75"),
            credit_price=Decimal("1.50"),
        )
        self.client.force_login(reseller)

        catalog = self.client.get(reverse("tool_catalog"))

        self.assertContains(catalog, "0.75 USDT")
        self.assertContains(catalog, "1.50 USDT")
        rental_response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"days": "2", "next": reverse("tool_catalog")},
        )
        self.assertRedirects(rental_response, reverse("tool_catalog"))
        rental = Rental.objects.get(client=reseller)
        self.assertEqual(rental.total_amount, Decimal("0.75"))

        credit_response = self.client.post(
            reverse("buy_credits", args=[self.amt.pk]),
            {
                "quantity": "2",
                "customer_email": "flashx-user@example.com",
                "next": reverse("tool_catalog"),
            },
        )
        self.assertRedirects(credit_response, reverse("tool_catalog"))
        reseller_wallet.refresh_from_db()
        self.assertEqual(reseller_wallet.balance, Decimal("1.25"))
        self.assertEqual(
            CreditBalance.objects.get(user=reseller, product=self.amt).balance,
            2,
        )
        self.assertEqual(
            reseller_wallet.transactions.filter(
                transaction_type=Transaction.Type.CREDITS,
            ).get().amount,
            Decimal("3.00"),
        )

    def test_staff_can_create_and_update_reseller_price_lists(self):
        reseller = get_user_model().objects.create_user(
            username="managed-reseller",
            email="managed-reseller@example.com",
            password="Zebra!Safe432",
            role=get_user_model().Role.RESELLER,
        )
        administrator = get_user_model().objects.create_user(
            username="price-admin",
            email="price-admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)
        url = reverse("reseller_price_manager")
        form_data = {
            "reseller": reseller.pk,
            "product": self.amt.pk,
            "rental_price_per_day": "0.80",
            "credit_price": "1.60",
        }

        response = self.client.post(url, form_data)

        self.assertRedirects(response, url)
        price = ResellerPrice.objects.get(reseller=reseller, product=self.amt)
        self.assertEqual(price.rental_price_per_day, Decimal("0.80"))
        self.assertEqual(price.credit_price, Decimal("1.60"))

        form_data["rental_price_per_day"] = "0.90"
        response = self.client.post(url, form_data)
        self.assertRedirects(response, url)
        self.assertEqual(ResellerPrice.objects.filter(reseller=reseller).count(), 1)
        price.refresh_from_db()
        self.assertEqual(price.rental_price_per_day, Decimal("0.90"))

        form_data["reseller"] = "not-a-user-id"
        response = self.client.post(url, form_data)
        self.assertEqual(response.status_code, 200)

    def test_supplier_credentials_are_encrypted_and_missing_adapter_is_explicit(self):
        supplier = Supplier.objects.create(
            name="Example API supplier",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://supplier.example/api",
        )
        supplier.set_api_credentials('{"api_key":"do-not-store-plain"}')
        supplier.save(update_fields=["api_credentials_encrypted"])

        self.assertNotIn("do-not-store-plain", supplier.api_credentials_encrypted)
        self.assertEqual(
            supplier.get_api_credentials(),
            '{"api_key":"do-not-store-plain"}',
        )
        with self.assertRaises(SupplierAdapterUnavailable):
            supplier_adapters.for_supplier(supplier)

    def test_superuser_can_configure_supplier_and_map_catalog_product(self):
        self.client.force_login(self.platform_owner)
        supplier_response = self.client.post(
            reverse("supplier_manager"),
            {
                "name": "Mapped supplier",
                "integration_type": Supplier.IntegrationType.REST,
                "api_base_url": "https://supplier.example/api",
                "api_credentials": '{"token":"private-value"}',
                "is_active": "on",
            },
        )
        self.assertRedirects(supplier_response, reverse("supplier_manager"))
        supplier = Supplier.objects.get(name="Mapped supplier")
        self.assertNotIn("private-value", supplier.api_credentials_encrypted)

        product_response = self.client.post(
            reverse("edit_tool_product", args=[self.amt.pk]),
            {
                "name": self.amt.name,
                "category": self.amt.category,
                "description": self.amt.description,
                "rental_price_per_day": self.amt.rental_price_per_day,
                "rental_duration_value": self.amt.rental_duration_value,
                "rental_duration_unit": self.amt.rental_duration_unit,
                "is_rentable": "on",
                "supports_credits": "on",
                "credit_price": self.amt.credit_price,
                "supplier": supplier.pk,
                "supplier_product_code": "amt-service-001",
                "supplier_cost": "0.20",
                "is_active": "on",
            },
        )

        self.assertRedirects(product_response, reverse("tool_product_manager"))
        self.amt.refresh_from_db()
        self.assertEqual(self.amt.supplier, supplier)
        self.assertEqual(self.amt.supplier_product_code, "amt-service-001")
        self.assertContains(self.client.get(reverse("tool_catalog")), self.amt.name)
        self.assertNotContains(
            self.client.get(reverse("tool_catalog")),
            "Supplier: Mapped supplier",
        )
        encrypted_credentials = supplier.api_credentials_encrypted
        edit_response = self.client.post(
            reverse("edit_supplier", args=[supplier.pk]),
            {
                "name": "Mapped supplier updated",
                "integration_type": Supplier.IntegrationType.REST,
                "api_base_url": "https://supplier.example/v2",
                "api_credentials": "",
                "is_active": "on",
            },
        )
        self.assertRedirects(edit_response, reverse("supplier_manager"))
        supplier.refresh_from_db()
        self.assertEqual(supplier.name, "Mapped supplier updated")
        self.assertEqual(supplier.api_credentials_encrypted, encrypted_credentials)

    def test_api_supplier_rentals_are_shown_as_instant_api(self):
        response = self.client.get(reverse("tool_catalog"))

        self.assertContains(response, "Rentals, activations and credits")
        self.assertContains(response, "Activation · Instant")
        self.assertNotContains(response, "Supplier:")
        self.assertNotContains(response, "FlashX returns")
        self.assertContains(response, "FlashXPro Tool - 24-hour rental")
        self.assertContains(response, "Rental · Instant API")
        self.assertContains(response, "Rent for 24 hours")
        self.assertContains(response, "FlashXPro Tool - 3-month activation")
        self.assertContains(response, "25.00 USDT")
        self.assertContains(response, "Activate for 3 months")
        self.assertContains(response, "Available to order")
        self.assertNotContains(response, "Ordering soon")
        activation_offer = response.context["supplier_offers"].filter(
            offer_type=SupplierOffer.OfferType.ACTIVATION,
        ).first()
        self.assertTrue(activation_offer.requires_registered_email)
        rental_offer = response.context["supplier_offers"].get(
            offer_type=SupplierOffer.OfferType.RENTAL,
        )
        self.assertEqual(rental_offer.customer_delivery_label, "Instant API")
        rentals_page = self.client.get(reverse("tool_catalog"), {"service": "rentals"})
        self.assertContains(rentals_page, "FlashXPro Tool - 24-hour rental")
        self.assertContains(rentals_page, "Instant API")
        home_page = self.client.get(reverse("home"))
        self.assertContains(home_page, "FlashXPro Tool - 24-hour rental")
        self.assertContains(home_page, "Instant API")

    def test_flashx_supplier_migration_enables_rest_api(self):
        supplier = Supplier.objects.get(name="FlashXPro")
        supplier.name = "Flashxpro"
        supplier.save(update_fields=["name"])
        manual_supplier = Supplier.objects.create(
            name="manual tools",
            integration_type=Supplier.IntegrationType.MANUAL,
        )
        SupplierOffer.objects.filter(
            name__startswith="FlashXPro Tool -",
        ).update(supplier=manual_supplier, requires_registered_email=True)

        migration = import_module(
            "marketplace.migrations.0020_flashx_supplier_rest_api",
        )
        migration.configure_flashx_supplier(apps, None)

        supplier.refresh_from_db()
        self.assertEqual(supplier.integration_type, Supplier.IntegrationType.REST)
        self.assertEqual(
            supplier.api_base_url,
            "https://api.flashxpro.com/api/v1",
        )
        offers = SupplierOffer.objects.filter(name__startswith="FlashXPro Tool -")
        self.assertFalse(offers.exclude(supplier=supplier).exists())
        self.assertFalse(
            offers.filter(
                offer_type=SupplierOffer.OfferType.RENTAL,
                requires_registered_email=True,
            ).exists()
        )

    def test_staff_can_add_and_publish_supplier_activation_offers(self):
        supplier = Supplier.objects.get(name="FlashXPro")
        self.client.force_login(self.platform_owner)
        tool_manager_url = reverse("tool_product_manager")
        offer_data = {
            "form_type": "supplier_offer",
            "supplier": supplier.pk,
            "name": "New Phone Activation",
            "offer_type": SupplierOffer.OfferType.ACTIVATION,
            "duration": "1 year",
            "description": "Activation for a new phone model",
            "service_id": "100099",
            "price": "9.50",
            "is_active": "on",
        }

        rental_response = self.client.post(
            tool_manager_url,
            {
                **offer_data,
                "name": "New Phone Rental",
                "offer_type": SupplierOffer.OfferType.RENTAL,
                "duration": "30 days",
            },
            follow=True,
        )
        self.assertContains(
            rental_response,
            "New Phone Rental was added to the supplier listings.",
        )
        rental_offer = SupplierOffer.objects.get(name="New Phone Rental")
        self.assertEqual(rental_offer.offer_type, SupplierOffer.OfferType.RENTAL)
        self.assertFalse(rental_offer.requires_registered_email)

        response = self.client.post(tool_manager_url, offer_data, follow=True)

        self.assertContains(response, "New Phone Activation was added to the supplier listings.")
        offer = SupplierOffer.objects.get(name="New Phone Activation")
        self.assertEqual(offer.offer_type, SupplierOffer.OfferType.ACTIVATION)
        self.assertEqual(offer.duration, "1 year")
        self.assertEqual(offer.service_id, "100099")
        self.assertEqual(offer.price, Decimal("9.50"))
        self.assertTrue(offer.requires_registered_email)
        self.assertTrue(offer.is_active)
        self.assertContains(self.client.get(reverse("home")), "New Phone Activation")

    @patch("marketplace.catalog_sync.fetch_flashx_catalog")
    def test_staff_can_sync_flashx_catalog_without_changing_existing_prices(
        self,
        fetch_catalog,
    ):
        supplier = Supplier.objects.get(name="FlashXPro")
        existing_offer = SupplierOffer.objects.get(service_id="100020")
        existing_offer.price = Decimal("27.50")
        existing_offer.is_active = True
        existing_offer.save(update_fields=["price", "is_active"])
        fetch_catalog.return_value = {
            "data": [
                {
                    "Service ID": 100020,
                    "Type": "Activation",
                    "Service Name": "FlashXPro Tool",
                    "Duration": "3 Months",
                },
                {
                    "Service ID": 70001,
                    "Type": "Rental",
                    "Service Name": "FlashXPro Pro",
                    "Duration": "24 Hours",
                },
            ],
        }
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("sync_supplier_catalog", args=[supplier.pk]),
            follow=True,
        )

        self.assertContains(response, "1 new service hidden until priced")
        self.assertContains(response, "1 existing service updated")
        existing_offer.refresh_from_db()
        self.assertEqual(existing_offer.price, Decimal("27.50"))
        self.assertTrue(existing_offer.is_active)
        new_offer = SupplierOffer.objects.get(
            supplier=supplier,
            service_id="70001",
        )
        self.assertEqual(new_offer.offer_type, SupplierOffer.OfferType.RENTAL)
        self.assertEqual(new_offer.price, Decimal("0.01"))
        self.assertFalse(new_offer.is_active)
        self.assertFalse(new_offer.requires_registered_email)

    @patch("marketplace.catalog_sync.fetch_flashx_catalog")
    def test_catalog_sync_updates_changed_service_id_without_duplicate(
        self,
        fetch_catalog,
    ):
        supplier = Supplier.objects.get(name="FlashXPro")
        offer = SupplierOffer.objects.get(service_id="100020")
        offer.name = "External Tool - 3-month activation"
        offer.duration = "3 Months"
        offer.save(update_fields=["name", "duration"])
        tool = ToolProduct.objects.filter(supplier=supplier).first()
        if tool:
            tool.supplier_product_code = "100020"
            tool.save(update_fields=["supplier_product_code"])

        fetch_catalog.return_value = {
            "data": [{
                "Service ID": 100099,
                "Type": "Activation",
                "Service Name": "External Tool",
                "Duration": "3 Months",
            }],
        }
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("sync_supplier_catalog", args=[supplier.pk]),
            follow=True,
        )

        offer.refresh_from_db()
        self.assertContains(response, "existing service")
        self.assertEqual(offer.service_id, "100099")
        self.assertEqual(
            SupplierOffer.objects.filter(
                supplier=supplier,
                name=offer.name,
            ).count(),
            1,
        )
        if tool:
            tool.refresh_from_db()
            self.assertEqual(tool.supplier_product_code, "100099")

    @patch("marketplace.order_services.place_flashx_order")
    def test_manual_activation_can_be_rejected_with_reason_and_refunded(self, place_order):
        manual_supplier = Supplier.objects.create(
            name="Manual activation fulfillment",
            integration_type=Supplier.IntegrationType.MANUAL,
        )
        self.client.force_login(self.platform_owner)
        create_response = self.client.post(
            reverse("tool_product_manager"),
            {
                "form_type": "supplier_offer",
                "supplier": manual_supplier.pk,
                "name": "Manual Phone Activation",
                "offer_type": SupplierOffer.OfferType.ACTIVATION,
                "duration": "1 year",
                "description": "Manual phone activation request",
                "service_id": "",
                "price": "4.00",
                "is_active": "on",
            },
            follow=True,
        )
        self.assertContains(
            create_response,
            "Manual Phone Activation was added to the supplier listings.",
        )
        offer = SupplierOffer.objects.get(name="Manual Phone Activation")
        self.assertEqual(offer.service_id, "")

        self.wallet.balance = Decimal("10.00")
        self.wallet.save(update_fields=["balance"])
        self.client.force_login(self.user)
        order_response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "manual-customer@example.com",
                "next": reverse("tool_catalog"),
            },
            follow=True,
        )
        self.assertContains(order_response, "sent for manual review")
        activation = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        supplier_order = SupplierOrder.objects.get(transaction=activation)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertIn("manual fulfillment by staff", supplier_order.status_message)
        self.assertNotContains(
            self.client.get(reverse("tool_catalog")),
            "Manual Phone Activation",
        )
        self.assertNotContains(
            self.client.get(reverse("home")),
            "Manual Phone Activation",
        )
        customer_history = self.client.get(reverse("rental_history"))
        self.assertContains(customer_history, "awaiting manual review")
        process_due_supplier_orders()
        place_order.assert_not_called()

        self.client.force_login(self.platform_owner)
        manager_page = self.client.get(reverse("supplier_order_manager"))
        self.assertContains(manager_page, "Mark activation successful")
        self.assertContains(manager_page, "Reject and refund")
        self.assertContains(manager_page, "Required rejection reason")

        missing_reason = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "fail"},
            follow=True,
        )
        self.assertContains(missing_reason, "Enter a reason before rejecting this activation.")
        supplier_order.refresh_from_db()
        activation.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(activation.status, Transaction.Status.PENDING)

        reason = "The distributor could not verify this device."
        rejected = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "fail", "review_note": reason},
            follow=True,
        )
        self.assertContains(rejected, "Activation rejected and refunded.")
        supplier_order.refresh_from_db()
        activation.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.FAILED)
        self.assertEqual(supplier_order.review_note, reason)
        self.assertEqual(activation.status, Transaction.Status.FAILED)
        self.assertEqual(self.wallet.balance, Decimal("10.00"))

        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "Rejected")
        self.assertContains(history, reason)
        self.assertContains(history, "returned to your wallet")

    @patch("marketplace.order_services.place_flashx_order")
    def test_supplier_rental_order_completes_after_flashx_success(self, place_order):
        offer = SupplierOffer.objects.get(
            offer_type=SupplierOffer.OfferType.RENTAL,
        )
        self.wallet.balance = offer.price + Decimal("10.00")
        self.wallet.save(update_fields=["balance"])
        rental_expiry = timezone.now() + timedelta(days=1)
        place_order.return_value = MagicMock(
            status="success",
            provider_reference="FXP-RENTAL-123",
            message="Rental activated. Login: rental-user | Password: hidden-pass",
            rental_username="rental-user",
            rental_password="hidden-pass",
            rental_expires_at=rental_expiry,
        )

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            follow=True,
        )

        self.assertContains(response, "Your rental is ready")
        rental_payment = self.wallet.transactions.get(
            transaction_type=Transaction.Type.RENTAL,
        )
        self.assertEqual(rental_payment.customer_email, "")
        supplier_order = SupplierOrder.objects.get(transaction=rental_payment)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)

        place_order.assert_called_once_with(
            offer.supplier,
            SupplierOffer.OfferType.RENTAL,
            offer.service_id,
            "",
        )
        rental_payment.refresh_from_db()
        supplier_order.refresh_from_db()
        self.assertEqual(rental_payment.status, Transaction.Status.COMPLETED)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(supplier_order.provider_reference, "FXP-RENTAL-123")
        self.assertTrue(supplier_order.provider_login_password_encrypted)
        self.assertNotIn("hidden-pass", supplier_order.provider_login_password_encrypted)
        self.assertEqual(
            supplier_order.get_provider_login_password(),
            "hidden-pass",
        )
        self.assertEqual(supplier_order.provider_login_expires_at, rental_expiry)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))

        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "Supplier rental")
        self.assertContains(history, "Your supplier rental is ready.")
        self.assertContains(history, "rental-user")
        self.assertContains(history, "hidden-pass")
        self.assertContains(history, 'data-copy-value="rental-user"')
        self.assertContains(history, 'data-copy-value="hidden-pass"')
        self.assertNotContains(history, "rental-customer@example.com")
        self.client.force_login(self.platform_owner)
        staff_history = self.client.get(reverse("supplier_order_manager"))
        self.assertNotContains(staff_history, "rental-user")
        self.assertNotContains(staff_history, "hidden-pass")

    def test_staff_can_add_login_to_completed_supplier_rental(self):
        offer = SupplierOffer.objects.get(
            offer_type=SupplierOffer.OfferType.RENTAL,
        )
        payment = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.RENTAL,
            amount=offer.price,
            status=Transaction.Status.COMPLETED,
            description=offer.name,
            reference="SUP-RENTAL-LOGIN-UPDATE",
        )
        supplier_order = SupplierOrder.objects.create(
            transaction=payment,
            supplier=offer.supplier,
            offer=offer,
            status=SupplierOrder.Status.COMPLETED,
            scheduled_at=timezone.now(),
        )
        self.client.force_login(self.platform_owner)
        manager_page = self.client.get(reverse("supplier_order_manager"))
        self.assertContains(manager_page, 'value="save_rental_login"')

        response = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {
                "action": "save_rental_login",
                "rental_username": "flashx-login",
                "rental_password": "flashx-secret",
                "rental_expires_at": "2026-12-26T15:55",
            },
            follow=True,
        )

        self.assertContains(response, "Supplier rental login details saved.")
        supplier_order.refresh_from_db()
        self.assertEqual(supplier_order.provider_login_username, "flashx-login")
        self.assertNotIn("flashx-secret", supplier_order.provider_login_password_encrypted)
        self.assertEqual(
            supplier_order.get_provider_login_password(),
            "flashx-secret",
        )
        self.assertEqual(
            supplier_order.provider_login_expires_at,
            datetime(2026, 12, 26, 15, 55, tzinfo=datetime_timezone.utc),
        )

        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "flashx-login")
        self.assertContains(history, "flashx-secret")
        self.assertContains(history, "Valid until:")

        self.client.force_login(self.platform_owner)
        staff_history = self.client.get(reverse("supplier_order_manager"))
        self.assertNotContains(staff_history, "flashx-login")
        self.assertNotContains(staff_history, "flashx-secret")

    def test_manual_supplier_rental_completion_requires_and_saves_login(self):
        offer = SupplierOffer.objects.get(
            offer_type=SupplierOffer.OfferType.RENTAL,
        )
        payment = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.RENTAL,
            amount=offer.price,
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-MANUAL-RENTAL-LOGIN",
        )
        supplier_order = SupplierOrder.objects.create(
            transaction=payment,
            supplier=offer.supplier,
            offer=offer,
            status=SupplierOrder.Status.PROCESSING,
            scheduled_at=timezone.now(),
        )
        self.client.force_login(self.platform_owner)
        missing_login = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "complete"},
            follow=True,
        )
        self.assertContains(
            missing_login,
            "Enter the supplier rental username and password before marking it successful.",
        )
        supplier_order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(payment.status, Transaction.Status.PENDING)

        completed = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {
                "action": "complete",
                "rental_username": "manual-login",
                "rental_password": "manual-secret",
            },
            follow=True,
        )
        self.assertContains(completed, "Supplier order marked successful.")
        supplier_order.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(supplier_order.provider_login_username, "manual-login")
        self.assertEqual(
            supplier_order.get_provider_login_password(),
            "manual-secret",
        )

    def test_reseller_currency_converts_catalog_offers_and_wallet_balance(self):
        self.user.role = get_user_model().Role.RESELLER
        self.user.display_currency = "KES"
        self.user.save(update_fields=["role", "display_currency"])
        ExchangeRate.objects.create(
            currency=ExchangeRate.Currency.KES,
            units_per_usdt=Decimal("150.000000"),
        )
        self.wallet.balance = Decimal("10.00")
        self.wallet.save(update_fields=["balance"])

        response = self.client.get(reverse("tool_catalog"))

        self.assertContains(response, "75.00 KES")
        self.assertContains(response, "150.00 KES")
        self.assertContains(response, "3750.00 KES")
        self.assertContains(response, "1500.00 KES")
        self.assertEqual(response.context["display_currency"], "KES")

    def test_reseller_can_change_to_an_admin_configured_display_currency(self):
        self.user.role = get_user_model().Role.RESELLER
        self.user.save(update_fields=["role"])
        ExchangeRate.objects.create(
            currency=ExchangeRate.Currency.UGX,
            units_per_usdt=Decimal("3700.000000"),
        )

        form = AccountForm(
            data={
                "first_name": "",
                "last_name": "",
                "email": self.user.email,
                "phone_number": "",
                "display_currency": "UGX",
            },
            instance=self.user,
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.user.refresh_from_db()
        self.assertEqual(self.user.display_currency, "UGX")

    def test_client_currency_preference_converts_prices_and_wallet_balance(self):
        ExchangeRate.objects.create(
            currency=ExchangeRate.Currency.KES,
            units_per_usdt=Decimal("150.000000"),
        )
        self.wallet.balance = Decimal("10.00")
        self.wallet.save(update_fields=["balance"])

        profile = self.client.get(reverse("account"))
        self.assertContains(profile, "Display currency")
        response = self.client.post(
            reverse("account"),
            {
                "first_name": "",
                "last_name": "",
                "email": self.user.email,
                "phone_number": "",
                "display_currency": "KES",
            },
        )

        self.assertRedirects(response, reverse("account"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.display_currency, "KES")

        home = self.client.get(reverse("home"))
        self.assertContains(home, "75.00 KES")
        self.assertContains(home, "1500.00 KES")

        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, "1500.00 KES")
        self.assertContains(dashboard, "75.00 KES")

        catalog = self.client.get(reverse("tool_catalog"))
        self.assertContains(catalog, "75.00 KES")
        self.assertEqual(catalog.context["display_currency"], "KES")

        wallet = self.client.get(reverse("wallet"))
        self.assertContains(wallet, "1500.00")
        self.assertContains(wallet, "<small>KES</small>")
        self.assertEqual(wallet.context["display_balance"], Decimal("1500.00"))

    def test_staff_can_update_exchange_rate_in_admin_panel(self):
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("exchange_rate_manager"),
            {"currency": "TZS", "units_per_usdt": "2650.000000"},
            follow=True,
        )

        self.assertContains(response, "1 USDT = 2650.000000 TZS")
        self.assertEqual(
            ExchangeRate.objects.get(currency=ExchangeRate.Currency.TZS).units_per_usdt,
            Decimal("2650.000000"),
        )

    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_activation_checkout_submits_order_and_charges_wallet(self, build_opener):
        supplier = Supplier.objects.get(name="FlashXPro")
        supplier.set_api_credentials("fxp_live_test_key")
        supplier.save(update_fields=["api_credentials_encrypted"])
        offer = SupplierOffer.objects.get(service_id="100020")
        self.wallet.balance = Decimal("30.00")
        self.wallet.save(update_fields=["balance"])

        opener = MagicMock()
        build_opener.return_value = opener
        order_response = MagicMock()
        order_response.__enter__.return_value = order_response
        order_response.getcode.return_value = 200
        order_response.read.return_value = b'{"order_id":"FXP-123","status":"success"}'
        opener.open.return_value = order_response

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "flashx-user@example.com",
                "next": reverse("tool_catalog"),
            },
            follow=True,
        )

        self.assertEqual(response.redirect_chain, [(reverse("tool_catalog"), 302)])
        self.assertContains(response, "flashx-user@example.com")
        self.assertContains(response, "was completed by FlashX")
        self.assertTrue(opener.open.called)

        order = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        supplier_order = SupplierOrder.objects.get(transaction=order)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))

        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.flashxpro.com/api/v1/orders")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {
                "type": "activation",
                "item_id": 100020,
                "for_email": "flashx-user@example.com",
            },
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))
        order.refresh_from_db()
        self.assertEqual(order.status, Transaction.Status.COMPLETED)
        self.assertEqual(order.amount, Decimal("25.00"))
        self.assertEqual(order.customer_email, "flashx-user@example.com")
        supplier_order.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(supplier_order.provider_reference, "FXP-123")
        self.assertIn("Automatically completed", supplier_order.status_message)
        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "The account for flashx-user@example.com was activated successfully.")

    @patch("marketplace.order_services.place_flashx_order")
    def test_flashx_failed_response_refunds_without_staff_review(self, place_order):
        offer = SupplierOffer.objects.get(service_id="100020")
        self.wallet.balance = Decimal("30.00")
        self.wallet.save(update_fields=["balance"])
        place_order.return_value = MagicMock(
            status="failed",
            provider_reference="FXP-FAIL-123",
            message="The supplier rejected the activation.",
        )

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {"customer_email": "failed-customer@example.com"},
            follow=True,
        )
        self.assertContains(response, "the payment was refunded")
        self.assertNotContains(response, ">Success</h2>")
        activation = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        supplier_order = SupplierOrder.objects.get(transaction=activation)
        place_order.assert_called_once()

        activation.refresh_from_db()
        supplier_order.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(activation.status, Transaction.Status.FAILED)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.FAILED)
        self.assertEqual(supplier_order.provider_reference, "FXP-FAIL-123")
        self.assertEqual(supplier_order.status_message, "The supplier rejected the activation.")
        self.assertEqual(
            self.wallet.balance,
            Decimal("30.00"),
        )
        self.assertTrue(
            self.wallet.transactions.filter(
                transaction_type=Transaction.Type.REFUND,
                status=Transaction.Status.COMPLETED,
            ).exists(),
        )

    @patch("marketplace.order_services.place_flashx_order")
    def test_supplier_balance_error_waits_notifies_admin_and_retries_without_recharge(
        self,
        place_order,
    ):
        offer = SupplierOffer.objects.get(service_id="100020")
        self.wallet.balance = Decimal("30.00")
        self.wallet.save(update_fields=["balance"])
        place_order.side_effect = SupplierConnectionError(
            "Supplier order failed with HTTP 400: insufficient balance."
        )

        self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "waiting-customer@example.com",
                "next": reverse("tool_catalog"),
            },
        )
        activation = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        supplier_order = SupplierOrder.objects.get(transaction=activation)
        supplier_order.refresh_from_db()
        activation.refresh_from_db()
        self.assertTrue(supplier_order.supplier_balance_insufficient)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(activation.status, Transaction.Status.PENDING)
        place_order.assert_called_once()

        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "Processing")
        self.assertContains(history, "You do not need to order again")

        self.client.force_login(self.platform_owner)
        manager_page = self.client.get(reverse("supplier_order_manager"))
        self.assertContains(manager_page, "supplier account balance is insufficient")
        self.assertContains(manager_page, "Retry after top-up")
        self.assertContains(manager_page, "If FlashX has enough funds")
        self.assertContains(manager_page, "add funds to your FlashX supplier account")
        retry_response = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "retry"},
            follow=True,
        )
        self.assertContains(
            retry_response,
            "Supplier API retry queued. The customer will not be charged again.",
        )
        supplier_order.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.QUEUED)
        self.assertEqual(self.wallet.balance, Decimal("5.00"))

        place_order.side_effect = None
        place_order.return_value = MagicMock(
            status="success",
            provider_reference="FXP-RETRY-123",
            message="",
        )
        process_due_supplier_orders()
        supplier_order.refresh_from_db()
        activation.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(activation.status, Transaction.Status.COMPLETED)
        self.assertEqual(place_order.call_count, 2)

        self.assertEqual(
            supplier_order.provider_reference,
            "FXP-RETRY-123",
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))

    def test_admin_is_warned_when_queued_order_is_past_submit_time(self):
        offer = SupplierOffer.objects.get(service_id="100020")
        activation = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.ACTIVATION,
            amount=Decimal("25.00"),
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-OVERDUE-TEST",
        )
        SupplierOrder.objects.create(
            transaction=activation,
            supplier=offer.supplier,
            offer=offer,
            scheduled_at=timezone.now() - timedelta(minutes=6),
        )
        self.client.force_login(self.platform_owner)

        response = self.client.get(reverse("supplier_order_manager"))

        self.assertContains(response, "There are 1 queued order past the scheduled submit time")
        self.assertContains(response, "Overdue — worker has not submitted this order.")
        self.assertContains(response, "Check the worker is running against this database.")

    def test_admin_can_reject_queued_order_and_refund_customer(self):
        offer = SupplierOffer.objects.get(service_id="100020")
        initial_balance = self.wallet.balance
        order_amount = Decimal("1.00")
        self.wallet.balance -= order_amount
        self.wallet.save(update_fields=["balance"])
        activation = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.ACTIVATION,
            amount=order_amount,
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-QUEUED-REJECT-TEST",
        )
        order = SupplierOrder.objects.create(
            transaction=activation,
            supplier=offer.supplier,
            offer=offer,
            status=SupplierOrder.Status.QUEUED,
            scheduled_at=timezone.now() + timedelta(minutes=5),
        )
        self.client.force_login(self.platform_owner)

        manager_page = self.client.get(reverse("supplier_order_manager"))
        self.assertContains(manager_page, 'value="reject_queued"')
        response = self.client.post(
            reverse("review_supplier_order", args=[order.pk]),
            {"action": "reject_queued", "review_note": "Cancel request"},
            follow=True,
        )

        order.refresh_from_db()
        activation.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertContains(
            response,
            "Queued order rejected and customer refunded.",
        )
        self.assertEqual(order.status, SupplierOrder.Status.FAILED)
        self.assertEqual(activation.status, Transaction.Status.FAILED)
        self.assertEqual(self.wallet.balance, initial_balance)
        self.assertTrue(
            self.wallet.transactions.filter(
                transaction_type=Transaction.Type.REFUND,
                reference=f"REF-{activation.reference}",
            ).exists()
        )

    def test_customer_cannot_cancel_processing_supplier_order(self):
        offer = SupplierOffer.objects.get(service_id="100020")
        order_amount = Decimal("2.00")
        self.wallet.balance = Decimal("10.00")
        self.wallet.save(update_fields=["balance"])
        wallet_before = self.wallet.balance - order_amount
        activation = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.ACTIVATION,
            amount=order_amount,
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-CUSTOMER-CANCEL-TEST",
        )
        supplier_order = SupplierOrder.objects.create(
            transaction=activation,
            supplier=offer.supplier,
            offer=offer,
            status=SupplierOrder.Status.PROCESSING,
            scheduled_at=timezone.now(),
        )

        history = self.client.get(reverse("rental_history"))
        self.assertNotContains(history, "Cancel order")

        self.wallet.balance = wallet_before
        self.wallet.save(update_fields=["balance"])
        response = self.client.post(
            reverse("cancel_supplier_order", args=[supplier_order.pk]),
            follow=True,
        )

        supplier_order.refresh_from_db()
        activation.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(activation.status, Transaction.Status.PENDING)
        self.assertEqual(self.wallet.balance, wallet_before)

    def test_admin_can_manually_complete_any_open_activation(self):
        offer = SupplierOffer.objects.get(service_id="100020")
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.client.force_login(self.platform_owner)
        orders = []
        for index, status in enumerate((
            SupplierOrder.Status.QUEUED,
            SupplierOrder.Status.SUBMITTING,
            SupplierOrder.Status.PROCESSING,
        ), start=1):
            note = f"Manual distributor confirmation {index}."
            activation = Transaction.objects.create(
                wallet=self.wallet,
                transaction_type=Transaction.Type.ACTIVATION,
                amount=Decimal("25.00"),
                status=Transaction.Status.PENDING,
                description=offer.name,
                reference=f"ACT-MANUAL-00{index}",
                customer_email=self.user.email,
            )
            supplier_order = SupplierOrder.objects.create(
                transaction=activation,
                supplier=offer.supplier,
                offer=offer,
                status=status,
                scheduled_at=timezone.now() + timedelta(days=1),
            )
            orders.append((activation, supplier_order, note))

        manager_page = self.client.get(reverse("supplier_order_manager"))
        self.assertContains(manager_page, "Mark activation successful")
        self.assertContains(manager_page, 'value="complete_activation"')

        for activation, supplier_order, note in orders:
            response = self.client.post(
                reverse("review_supplier_order", args=[supplier_order.pk]),
                {"action": "complete_activation", "review_note": note},
                follow=True,
            )

            self.assertContains(
                response,
                "Customer activation marked successful after distributor confirmation.",
            )
            supplier_order.refresh_from_db()
            activation.refresh_from_db()
            self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
            self.assertEqual(supplier_order.reviewed_by, self.platform_owner)
            self.assertEqual(supplier_order.review_note, note)
            self.assertEqual(
                supplier_order.status_message,
                "Manually confirmed with the distributor.",
            )
            self.assertEqual(activation.status, Transaction.Status.COMPLETED)

        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)

    def test_manual_activation_action_cannot_complete_a_credit_order(self):
        offer = SupplierOffer.objects.create(
            supplier=Supplier.objects.get(name="FlashXPro"),
            name="Manual Guard Credit Pack",
            offer_type=SupplierOffer.OfferType.CREDITS,
            duration="10 credits",
            description="Credit top-up",
            service_id="manual-guard-credit",
            price=Decimal("2.00"),
        )
        credit_transaction = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.CREDITS,
            amount=Decimal("2.00"),
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="CRD-MANUAL-GUARD",
            customer_email=self.user.email,
        )
        supplier_order = SupplierOrder.objects.create(
            transaction=credit_transaction,
            supplier=offer.supplier,
            offer=offer,
            status=SupplierOrder.Status.QUEUED,
            scheduled_at=timezone.now() + timedelta(days=1),
        )
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "complete_activation"},
            follow=True,
        )

        self.assertContains(
            response,
            "Manual completion is only available for activation orders.",
        )
        supplier_order.refresh_from_db()
        credit_transaction.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.QUEUED)
        self.assertEqual(credit_transaction.status, Transaction.Status.PENDING)

    @patch("marketplace.order_services.place_flashx_order")
    def test_supplier_credit_recharge_confirms_email_and_history_link(self, place_order):
        offer = SupplierOffer.objects.create(
            supplier=Supplier.objects.get(name="FlashXPro"),
            name="FlashXPro Credit Pack",
            offer_type=SupplierOffer.OfferType.CREDITS,
            duration="100 credits",
            description="Credit top-up",
            service_id="100021",
            price=Decimal("2.00"),
        )
        self.wallet.balance = Decimal("10.00")
        self.wallet.save(update_fields=["balance"])
        place_order.return_value = MagicMock(
            status="success",
            provider_reference="FXP-CREDIT-123",
            message="",
        )

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "credit-user@example.com",
                "next": reverse("tool_catalog"),
            },
            follow=True,
        )

        self.assertContains(response, ">Success</h2>")
        self.assertContains(
            response,
            "credit-user@example.com",
        )
        order = self.wallet.transactions.get(transaction_type=Transaction.Type.CREDITS)
        supplier_order = SupplierOrder.objects.get(transaction=order)
        order.refresh_from_db()
        supplier_order.refresh_from_db()
        self.assertEqual(order.status, Transaction.Status.COMPLETED)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(order.customer_email, "credit-user@example.com")
        place_order.assert_called_once_with(
            offer.supplier,
            SupplierOffer.OfferType.CREDITS,
            offer.service_id,
            "credit-user@example.com",
        )
        history = self.client.get(reverse("rental_history"))
        self.assertContains(
            history,
            "Credits were added to credit-user@example.com. Please check your account.",
        )

    @patch("marketplace.order_services.place_flashx_order")
    def test_pending_supplier_activation_popup_does_not_claim_success(self, place_order):
        offer = SupplierOffer.objects.get(service_id="100020")
        self.wallet.balance = Decimal("30.00")
        self.wallet.save(update_fields=["balance"])
        place_order.return_value = MagicMock(
            status="pending",
            provider_reference="FXP-PENDING-123",
            message="",
        )

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "pending-user@example.com",
                "next": reverse("tool_catalog"),
            },
            follow=True,
        )

        self.assertContains(response, ">Processing</h2>")
        self.assertContains(response, "is-pending")
        self.assertContains(response, "pending-user@example.com")
        self.assertNotContains(response, "Activation successful")
        order = self.wallet.transactions.get(transaction_type=Transaction.Type.ACTIVATION)
        supplier_order = SupplierOrder.objects.get(transaction=order)
        supplier_order.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(supplier_order.provider_reference, "FXP-PENDING-123")
        self.assertEqual(order.status, Transaction.Status.PENDING)
        place_order.assert_called_once_with(
            offer.supplier,
            SupplierOffer.OfferType.ACTIVATION,
            offer.service_id,
            "pending-user@example.com",
        )
        self.client.force_login(self.platform_owner)
        review_response = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "complete", "review_note": "Verified with supplier."},
            follow=True,
        )
        self.assertContains(review_response, "Supplier order marked successful.")
        order.refresh_from_db()
        supplier_order.refresh_from_db()
        self.assertEqual(order.status, Transaction.Status.COMPLETED)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(supplier_order.review_note, "Verified with supplier.")
        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "The account for pending-user@example.com was activated successfully.")

    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_activation_http_error_stays_processing_for_review(self, build_opener):
        supplier = Supplier.objects.get(name="FlashXPro")
        supplier.set_api_credentials("fxp_live_test_key")
        supplier.save(update_fields=["api_credentials_encrypted"])
        offer = SupplierOffer.objects.get(service_id="100020")
        self.wallet.balance = Decimal("30.00")
        self.wallet.save(update_fields=["balance"])

        opener = MagicMock()
        build_opener.return_value = opener
        opener.open.side_effect = HTTPError(
            "https://api.flashxpro.com/api/v1/orders",
            400,
            "Bad Request",
            {},
            None,
        )

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "flashx-user@example.com",
                "next": reverse("tool_catalog"),
            },
            follow=True,
        )

        self.assertContains(response, ">Processing</h2>")
        order = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        supplier_order = SupplierOrder.objects.get(transaction=order)
        opener.open.assert_called_once()

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))
        order.refresh_from_db()
        self.assertEqual(order.status, Transaction.Status.PENDING)
        supplier_order.refresh_from_db()
        self.assertEqual(supplier_order.status, SupplierOrder.Status.PROCESSING)
        self.assertIn("HTTP 400", supplier_order.status_message)
        self.client.force_login(self.platform_owner)
        review_response = self.client.post(
            reverse("review_supplier_order", args=[supplier_order.pk]),
            {"action": "fail", "review_note": "Supplier confirmed rejection."},
            follow=True,
        )
        self.assertContains(review_response, "Activation rejected and refunded.")
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("30.00"))
        order.refresh_from_db()
        supplier_order.refresh_from_db()
        self.assertEqual(order.status, Transaction.Status.FAILED)
        self.assertEqual(supplier_order.status, SupplierOrder.Status.FAILED)
        self.assertTrue(
            self.wallet.transactions.filter(
                transaction_type=Transaction.Type.REFUND,
                reference=f"REF-{order.reference}",
            ).exists()
        )

    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_order_without_explicit_status_stays_pending(self, build_opener):
        supplier = Supplier.objects.get(name="FlashXPro")
        supplier.set_api_credentials("fxp_live_test_key")
        supplier.save(update_fields=["api_credentials_encrypted"])
        opener = MagicMock()
        build_opener.return_value = opener
        response = MagicMock()
        response.__enter__.return_value = response
        response.getcode.return_value = 200
        response.read.return_value = b'{"order_id":"FXP-UNKNOWN-STATUS"}'
        opener.open.return_value = response

        result = place_flashx_order(
            supplier,
            SupplierOffer.OfferType.CREDITS,
            "100021",
            "credit-user@example.com",
        )

        self.assertEqual(result.status, "pending")
        self.assertEqual(result.provider_reference, "FXP-UNKNOWN-STATUS")

    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_rental_needs_no_email_and_parses_returned_login(self, build_opener):
        supplier = Supplier.objects.get(name="FlashXPro")
        supplier.set_api_credentials("fxp_live_test_key")
        supplier.save(update_fields=["api_credentials_encrypted"])
        opener = MagicMock()
        build_opener.return_value = opener
        response = MagicMock()
        response.__enter__.return_value = response
        response.getcode.return_value = 200
        response.read.return_value = json.dumps({
            "order": {
                "order_id": "FXP-RENTAL-LOGIN",
                "status": "replied",
                "reply": (
                    "Login: rental-user | Password: rental-pass\n"
                    "FlashXPro Tool login\n"
                    "Valid until: 2027-01-01T10:00:00+00:00 (UTC)"
                ),
            },
        }).encode("utf-8")
        opener.open.return_value = response

        result = place_flashx_order(
            supplier,
            SupplierOffer.OfferType.RENTAL,
            "15",
            "",
        )

        request = opener.open.call_args.args[0]
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {"type": "rental", "item_id": 15},
        )
        self.assertEqual(result.status, "success")
        self.assertEqual(result.rental_username, "rental-user")
        self.assertEqual(result.rental_password, "rental-pass")
        self.assertEqual(
            result.rental_expires_at,
            datetime(2027, 1, 1, 10, 0, tzinfo=datetime_timezone.utc),
        )

    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_rental_parses_login_from_nested_creation_response(self, build_opener):
        supplier = Supplier.objects.get(name="FlashXPro")
        supplier.set_api_credentials("fxp_live_test_key")
        supplier.save(update_fields=["api_credentials_encrypted"])
        opener = MagicMock()
        build_opener.return_value = opener
        response = MagicMock()
        response.__enter__.return_value = response
        response.getcode.return_value = 200
        response.read.return_value = json.dumps({
            "data": {
                "order_id": "FXP-NESTED-REPLY",
                "status": "replied",
                "reply": (
                    "Login: nested-user | Password: nested-pass\n"
                    "Valid until: 2027-01-01T10:00:00+00:00 (UTC)"
                ),
            },
        }).encode("utf-8")
        opener.open.return_value = response

        result = place_flashx_order(
            supplier,
            SupplierOffer.OfferType.RENTAL,
            "15",
            "",
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.provider_reference, "FXP-NESTED-REPLY")
        self.assertEqual(result.rental_username, "nested-user")
        self.assertEqual(result.rental_password, "nested-pass")
        self.assertEqual(
            result.rental_expires_at,
            datetime(2027, 1, 1, 10, 0, tzinfo=datetime_timezone.utc),
        )

    def test_rental_filter_loads_both_modes_for_instant_filtering(self):
        ToolProduct.objects.create(
            name="Activation Only Tool",
            category="Server Services",
            description="Not rentable",
            rental_price_per_day=Decimal("3.00"),
            credit_price=Decimal("2.00"),
            is_rentable=False,
            supports_credits=True,
        )

        response = self.client.get(f"{reverse('tool_catalog')}?service=rentals")

        listed_tools = [
            tool
            for group in response.context["category_groups"]
            for tool in group["tools"]
        ]
        self.assertTrue(listed_tools)
        self.assertEqual(response.context["selected_service"], "rentals")
        self.assertTrue(any(tool.name == "Activation Only Tool" for tool in listed_tools))
        self.assertTrue(
            response.context["supplier_offers"].filter(
                offer_type=SupplierOffer.OfferType.RENTAL,
            ).exists()
        )
        self.assertContains(response, 'value="rentals" selected')
        self.assertContains(response, 'data-rentals="true"')
        self.assertContains(response, 'data-server-credits="true"')
        self.assertNotContains(response, "Rent owned tools")
        self.assertContains(response, "FlashXPro Tool - 24-hour rental")

    def test_server_service_cannot_be_configured_as_a_rental_tool(self):
        form = ToolProductForm(data={
            "name": "Server Activation",
            "category": "Server Services",
            "description": "Activation service",
            "rental_price_per_day": "2.00",
            "rental_duration_value": "1",
            "rental_duration_unit": ToolProduct.RentalDurationUnit.DAYS,
            "is_rentable": "on",
            "supports_credits": "on",
            "credit_price": "1.00",
            "supplier_cost": "0.00",
            "is_active": "on",
        })

        self.assertFalse(form.is_valid())
        self.assertIn(
            "Server Services are activation/credit offers, not rental tools.",
            form.errors["is_rentable"],
        )

    def test_rental_duration_form_offers_hours_days_and_months(self):
        form = ToolProductForm()
        choices = dict(form.fields["rental_duration_unit"].choices)

        self.assertEqual(form.fields["rental_duration_unit"].widget.input_type, "select")
        self.assertEqual(
            {unit: choices[unit] for unit in ("hours", "days", "months")},
            {"hours": "Hours", "days": "Days", "months": "Months"},
        )
        self.assertEqual(
            form.fields["rental_duration_value"].label,
            "Rental duration amount",
        )
        self.assertEqual(
            form.fields["rental_duration_unit"].label,
            "Rental duration unit",
        )
        self.assertIn(
            "One month is calculated as 30 days",
            form.fields["rental_duration_unit"].help_text,
        )

    def test_server_credits_filter_includes_local_and_supplier_offers(self):
        SupplierOffer.objects.create(
            supplier=Supplier.objects.first(),
            name="FlashXPro Credit Pack",
            offer_type=SupplierOffer.OfferType.CREDITS,
            duration="100 credits",
            description="Credit top-up",
            service_id="test-credit-pack",
            price=Decimal("2.00"),
        )
        ToolProduct.objects.create(
            name="Manual Server Activation",
            category="Server Services",
            description="Server activation managed by the platform",
            rental_price_per_day=Decimal("3.00"),
            credit_price=Decimal("2.00"),
            is_rentable=False,
            supports_credits=True,
        )

        response = self.client.get(
            f"{reverse('tool_catalog')}?service=activations",
        )

        listed_tools = [
            tool
            for group in response.context["category_groups"]
            for tool in group["tools"]
        ]
        self.assertIn("Manual Server Activation", [tool.name for tool in listed_tools])
        self.assertEqual(
            {offer.offer_type for offer in response.context["supplier_offers"]},
            {
                SupplierOffer.OfferType.ACTIVATION,
                SupplierOffer.OfferType.CREDITS,
            },
        )
        self.assertEqual(response.context["selected_service"], "server-credits")
        self.assertContains(response, "Manual Server Activation")
        self.assertContains(response, "FlashXPro Tool - 3-month activation")
        self.assertContains(response, "FlashXPro Credit Pack")
        self.assertContains(response, "Buy credits")
        self.assertContains(response, "AMT Tool")
        self.assertNotContains(response, "FlashXPro Tool - 24-hour rental")

    def test_legacy_server_services_filter_maps_to_combined_catalog(self):
        response = self.client.get(
            f"{reverse('tool_catalog')}?category=server-services",
        )

        self.assertEqual(response.context["selected_service"], "server-credits")
        self.assertContains(response, "FlashXPro Tool - 3-month activation")
        self.assertNotContains(response, "FlashXPro Tool - 24-hour rental")

    def test_short_rentals_and_manual_frequently_bought_badge(self):
        self.amt.rental_duration_value = 24
        self.amt.rental_duration_unit = ToolProduct.RentalDurationUnit.HOURS
        self.amt.is_frequently_bought = True
        self.amt.save()

        self.assertTrue(self.amt.is_hot_sale)
        response = self.client.get(reverse("tool_catalog"))
        self.assertContains(response, "Hot Sale")
        self.assertContains(response, "Frequently Bought")

        self.amt.rental_duration_value = 25
        self.amt.save()
        self.assertFalse(self.amt.is_hot_sale)

    def test_staff_can_update_supplier_offer_price_and_visibility(self):
        offer = SupplierOffer.objects.get(service_id="100020")
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("update_supplier_offer", args=[offer.pk]),
            {"price": "27.50", "is_active": ""},
        )

        self.assertRedirects(response, reverse("tool_product_manager"))
        offer.refresh_from_db()
        self.assertEqual(offer.price, Decimal("27.50"))
        self.assertFalse(offer.is_active)
        self.assertNotContains(self.client.get(reverse("tool_catalog")), offer.name)

    @patch("marketplace.supplier_api.build_opener")
    def test_superuser_can_test_supplier_balance_and_catalog_without_order(self, build_opener):
        supplier = Supplier.objects.create(
            name="FlashXPro test supplier",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://api.flashxpro.com/api/v1",
        )
        supplier.set_api_credentials("flashx-test-key")
        supplier.save(update_fields=["api_credentials_encrypted"])

        opener = MagicMock()
        build_opener.return_value = opener
        balance_response = MagicMock()
        balance_response.__enter__.return_value = balance_response
        balance_response.getcode.return_value = 200
        balance_response.read.return_value = b'{"balance":10}'
        catalog_response = MagicMock()
        catalog_response.__enter__.return_value = catalog_response
        catalog_response.getcode.return_value = 200
        catalog_response.read.return_value = b'{"services":[]}'
        opener.open.side_effect = [
            balance_response,
            catalog_response,
            balance_response,
        ]
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("test_supplier_connection", args=[supplier.pk]),
            follow=True,
        )

        self.assertEqual(response.redirect_chain[-1][0], reverse("supplier_manager"))
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual(
            opener.open.call_args_list[0].args[0].full_url,
            "https://api.flashxpro.com/api/v1/balance",
        )
        self.assertEqual(
            opener.open.call_args_list[1].args[0].full_url,
            "https://api.flashxpro.com/api/v1/catalog",
        )
        self.assertEqual(
            opener.open.call_args_list[0].args[0].get_header("X-api-key"),
            "flashx-test-key",
        )
        self.assertContains(response, "No order was placed.")
        self.assertContains(response, "<th>Supplier balance</th>")
        self.assertNotContains(response, "<th>FlashX balance</th>")

    @patch("marketplace.supplier_api.build_opener")
    def test_supplier_connection_reports_http_failure(self, build_opener):
        supplier = Supplier.objects.create(
            name="FlashXPro failure test supplier",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://api.flashxpro.com/api/v1",
        )
        supplier.set_api_credentials("flashx-test-key")
        supplier.save(update_fields=["api_credentials_encrypted"])
        opener = MagicMock()
        build_opener.return_value = opener
        opener.open.side_effect = HTTPError(
            "https://api.flashxpro.com/api/v1/balance",
            401,
            "Unauthorized",
            {},
            None,
        )
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("test_supplier_connection", args=[supplier.pk]),
            follow=True,
        )

        self.assertContains(response, "Supplier connection failed: Supplier endpoint returned HTTP 401.")
        self.assertEqual(opener.open.call_count, 1)

    def test_public_header_lists_active_tools_and_hides_inactive_tools(self):
        ToolProduct.objects.create(
            name="Visible Header Tool",
            category="Android tools",
            description="Visible listing",
            rental_price_per_day=Decimal("3.25"),
            credit_price=Decimal("2.50"),
            is_active=True,
        )
        ToolProduct.objects.create(
            name="Hidden Header Tool",
            description="Inactive listing",
            rental_price_per_day=Decimal("4.00"),
            credit_price=Decimal("3.00"),
            is_active=False,
        )

        self.client.logout()
        response = self.client.get(reverse("home"))

        self.assertContains(response, "Visible Header Tool")
        self.assertContains(response, "3.25 USDT")
        self.assertContains(response, "1 day")
        self.assertContains(response, "2.50 USDT")
        self.assertContains(response, "BEST SELLING")
        self.assertContains(response, "Unavailable")
        self.assertNotContains(response, "Hidden Header Tool")

    def test_customer_catalog_requires_an_account(self):
        self.client.logout()

        response = self.client.get(reverse("tool_catalog"))

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('tool_catalog')}",
        )

    def test_staff_can_add_tool_and_control_customer_visibility(self):
        administrator = get_user_model().objects.create_user(
            username="tool-admin",
            email="tool-admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)
        image_buffer = BytesIO()
        Image.new("RGB", (2, 2), color="blue").save(image_buffer, format="PNG")

        response = self.client.post(
            reverse("tool_product_manager"),
            {
                "name": "New Catalog Tool",
                "category": "Android tools",
                "description": "A manually added tool",
                "icon": SimpleUploadedFile(
                    "new-tool.png",
                    image_buffer.getvalue(),
                    content_type="image/png",
                ),
                "rental_price_per_day": "7.50",
                "rental_duration_value": "1",
                "rental_duration_unit": ToolProduct.RentalDurationUnit.DAYS,
                "is_frequently_bought": "on",
                "is_rentable": "on",
                "supports_credits": "on",
                "credit_price": "2.25",
                "supplier_cost": "0.00",
                "is_active": "on",
            },
        )

        self.assertRedirects(response, reverse("tool_product_manager"))
        product = ToolProduct.objects.get(name="New Catalog Tool")
        self.addCleanup(product.icon.delete, save=False)
        self.assertTrue(product.is_active)
        self.assertTrue(product.is_frequently_bought)
        self.assertEqual(product.icon.name, "tool_icons/new-tool.png")

        self.client.post(reverse("toggle_tool_product", args=[product.pk]))
        product.refresh_from_db()
        self.assertFalse(product.is_active)
        self.client.force_login(self.user)
        self.assertNotContains(
            self.client.get(reverse("tool_catalog")),
            "<h3>New Catalog Tool</h3>",
        )

        self.client.force_login(administrator)
        self.client.post(reverse("toggle_tool_product", args=[product.pk]))
        product.refresh_from_db()
        self.assertTrue(product.is_active)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("tool_catalog")), "New Catalog Tool")

    def test_customers_cannot_manage_tools(self):
        response = self.client.get(reverse("tool_product_manager"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            f"{reverse('login')}?next={reverse('tool_product_manager')}",
        )

    def test_staff_can_edit_tool_details_and_prices(self):
        administrator = get_user_model().objects.create_user(
            username="tool-editor",
            email="tool-editor@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)

        response = self.client.post(
            reverse("edit_tool_product", args=[self.amt.pk]),
            {
                "name": self.amt.name,
                "category": "Android services",
                "description": "Updated tool description",
                "rental_price_per_day": "4.25",
                "rental_duration_value": "1",
                "rental_duration_unit": ToolProduct.RentalDurationUnit.DAYS,
                "is_rentable": "on",
                "supports_credits": "on",
                "credit_price": "1.75",
                "supplier_cost": "0.00",
                "is_active": "on",
            },
        )

        self.assertRedirects(response, reverse("tool_product_manager"))
        self.amt.refresh_from_db()
        self.assertEqual(self.amt.category, "Android services")
        self.assertEqual(self.amt.description, "Updated tool description")
        self.assertEqual(self.amt.rental_price_per_day, Decimal("4.25"))
        self.assertEqual(self.amt.credit_price, Decimal("1.75"))

    def test_staff_can_delete_unused_tool(self):
        product = ToolProduct.objects.create(
            name="Unused Tool",
            description="No customer history",
            rental_price_per_day=Decimal("3.00"),
            credit_price=Decimal("1.00"),
        )
        administrator = get_user_model().objects.create_user(
            username="tool-deleter",
            email="tool-deleter@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)

        response = self.client.post(reverse("delete_tool_product", args=[product.pk]))

        self.assertRedirects(response, reverse("tool_product_manager"))
        self.assertFalse(ToolProduct.objects.filter(pk=product.pk).exists())

    def test_tool_with_existing_accounts_cannot_be_deleted(self):
        administrator = get_user_model().objects.create_user(
            username="tool-deleter",
            email="tool-deleter@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)

        response = self.client.post(
            reverse("delete_tool_product", args=[self.amt.pk]),
            follow=True,
        )

        self.assertContains(response, "cannot be deleted")
        self.assertTrue(ToolProduct.objects.filter(pk=self.amt.pk).exists())

    def test_catalog_marks_tool_out_of_stock_when_no_account_is_free(self):
        self.access_account.delete()

        response = self.client.get(reverse("tool_catalog"))

        self.assertContains(response, "Out of stock")
        self.assertContains(response, "disabled")

    def test_renting_amt_debits_wallet_and_creates_history(self):
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()

        response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"days": "1", "next": reverse("dashboard")},
        )

        self.assertRedirects(response, reverse("dashboard"))
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("1.50"))
        self.platform_owner.wallet.refresh_from_db()
        self.assertEqual(self.platform_owner.wallet.balance, Decimal("0.50"))
        sale_income = self.platform_owner.wallet.transactions.get(
            transaction_type=Transaction.Type.SALE_INCOME,
        )
        self.assertEqual(sale_income.amount, Decimal("0.50"))
        self.assertEqual(sale_income.status, Transaction.Status.COMPLETED)
        rental = Rental.objects.get(client=self.user, tool=self.amt)
        self.assertEqual(rental.total_amount, Decimal("0.50"))
        self.assertEqual(rental.status, Rental.Status.ACTIVE)
        self.assertEqual(rental.process_status, Rental.ProcessStatus.SUCCESS)
        transaction = self.wallet.transactions.get(transaction_type=Transaction.Type.RENTAL)
        self.assertEqual(transaction.amount, Decimal("0.50"))
        self.assertEqual(rental.order_reference, transaction.reference)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "AMT Tool")
        self.assertContains(history, rental.order_reference)
        self.assertContains(
            history,
            f'data-copy-value="{rental.order_reference}"',
        )
        self.assertContains(history, "Success")
        self.assertContains(history, self.user.email)
        self.assertContains(history, "View account")
        access = self.client.get(reverse("rental_access", args=[rental.pk]))
        self.assertContains(access, "amt-rental-demo@example.test")
        self.assertContains(
            access,
            'data-copy-value="amt-rental-demo@example.test"',
        )
        self.assertContains(access, "demo-password")
        self.assertContains(access, f'data-copy-value="{transaction.reference}"')
        self.assertIn("no-store", access.headers["Cache-Control"])

    def test_successful_rental_shows_order_success_popup(self):
        self.wallet.balance = Decimal("2.00")
        self.wallet.save(update_fields=["balance"])

        response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"days": "1", "next": reverse("home")},
            follow=True,
        )

        self.assertContains(response, "AMT Tool rental is active until")
        self.assertContains(response, 'data-order-success-popup')
        self.assertContains(response, ">Success</h2>")
        self.assertContains(response, "View order history")

    def test_renting_with_multiple_superusers_credits_configured_owner(self):
        other_admin = get_user_model().objects.create_superuser(
            username="secondary-admin",
            email="secondary-admin@example.com",
            password="Zebra!Safe432",
        )
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()

        response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"days": "1", "next": reverse("dashboard")},
        )

        self.assertRedirects(response, reverse("dashboard"))
        self.platform_owner.wallet.refresh_from_db()
        other_admin.wallet.refresh_from_db()
        self.assertEqual(self.platform_owner.wallet.balance, Decimal("0.50"))
        self.assertEqual(other_admin.wallet.balance, Decimal("0.00"))

    def test_rental_duration_controls_price_and_expiration(self):
        from datetime import timedelta

        from django.utils import timezone

        self.amt.rental_price_per_day = Decimal("1.25")
        self.amt.rental_duration_value = 38
        self.amt.rental_duration_unit = ToolProduct.RentalDurationUnit.HOURS
        self.amt.save()
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "81"})

        rental = Rental.objects.get(client=self.user, tool=self.amt)
        self.assertEqual(rental.total_amount, Decimal("1.25"))
        self.assertEqual(rental.expires_at - rental.starts_at, timedelta(hours=38))
        self.access_account.refresh_from_db()
        self.assertEqual(
            self.access_account.expires_at_exact,
            rental.expires_at,
        )
        self.assertEqual(rental.end_date, timezone.localtime(rental.expires_at).date())
        catalog = self.client.get(reverse("tool_catalog"))
        self.assertContains(catalog, "Fixed rental: 1.25 USDT / 38 hours")
        self.assertNotContains(catalog, "rental-days-")

    def test_month_rentals_use_thirty_day_terms(self):
        self.amt.rental_duration_value = 2
        self.amt.rental_duration_unit = ToolProduct.RentalDurationUnit.MONTHS
        self.amt.save()
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()

        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})

        rental = Rental.objects.get(client=self.user, tool=self.amt)
        self.assertEqual(rental.expires_at - rental.starts_at, timedelta(days=60))
        catalog = self.client.get(reverse("tool_catalog"))
        self.assertContains(catalog, "Fixed rental: 0.50 USDT / 2 months")

    def test_rental_credentials_are_private_to_the_renter(self):
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})
        rental = Rental.objects.get(client=self.user, tool=self.amt)

        other_user = get_user_model().objects.create_user(
            username="other",
            email="other@example.com",
            password="Zebra!Safe432",
        )
        self.client.force_login(other_user)
        response = self.client.get(reverse("rental_access", args=[rental.pk]))
        self.assertEqual(response.status_code, 404)

    def test_assigned_account_is_not_reused_for_another_renter(self):
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})

        other_user = get_user_model().objects.create_user(
            username="next-renter",
            email="next@example.com",
            password="Zebra!Safe432",
        )
        other_wallet = other_user.wallet
        other_wallet.balance = Decimal("2.00")
        other_wallet.save()
        self.client.force_login(other_user)
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})

        other_rental = Rental.objects.get(client=other_user)
        self.assertEqual(other_rental.process_status, Rental.ProcessStatus.REJECTED)
        self.assertFalse(ToolAccessAccount.objects.filter(rental=other_rental).exists())
        self.access_account.refresh_from_db()
        self.assertEqual(self.access_account.status, ToolAccessAccount.Status.ASSIGNED)
        self.assertEqual(self.access_account.rental.client, self.user)

    def test_expired_rental_requires_account_rotation_and_hides_credentials(self):
        from datetime import timedelta

        from django.utils import timezone

        self.wallet.balance = Decimal("2.00")
        self.wallet.save()
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})
        rental = Rental.objects.get(client=self.user, tool=self.amt)
        expired_at = timezone.now() - timedelta(days=1)
        rental.end_date = timezone.localdate() - timedelta(days=1)
        rental.expires_at = expired_at
        rental.save(update_fields=["end_date", "expires_at"])
        self.access_account.expires_at = timezone.localdate() - timedelta(days=1)
        self.access_account.expires_at_exact = expired_at
        self.access_account.save(update_fields=["expires_at", "expires_at_exact"])

        response = self.client.get(reverse("rental_access", args=[rental.pk]))
        self.assertEqual(response.status_code, 410)
        self.assertNotIn(self.access_account.username, response.content.decode())
        self.assertNotIn("demo-password", response.content.decode())
        rental.refresh_from_db()
        self.assertEqual(rental.status, Rental.Status.COMPLETED)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "Completed")
        self.assertNotContains(history, "View account")
        self.assertNotContains(history, self.access_account.username)
        self.assertNotContains(history, self.user.email)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, "Completed")
        self.assertNotContains(dashboard, "View account")
        self.assertNotContains(dashboard, self.user.email)
        self.access_account.refresh_from_db()
        self.assertEqual(
            self.access_account.status,
            ToolAccessAccount.Status.ROTATION_REQUIRED,
        )

    def test_account_cannot_be_released_without_rotating_password(self):
        self.access_account.status = ToolAccessAccount.Status.ROTATION_REQUIRED
        self.access_account.save(update_fields=["status"])
        administrator = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)
        response = self.client.post(
            reverse("tool_account_manager"),
            {
                "action": "rotate_account",
                "account_id": self.access_account.pk,
                "new_password": "",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter the new password")
        self.access_account.refresh_from_db()
        self.assertEqual(self.access_account.status, ToolAccessAccount.Status.ROTATION_REQUIRED)

    def test_account_can_be_released_with_new_rotated_password(self):
        self.access_account.status = ToolAccessAccount.Status.ROTATION_REQUIRED
        self.access_account.save(update_fields=["status"])
        administrator = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)
        response = self.client.post(
            reverse("tool_account_manager"),
            {
                "action": "rotate_account",
                "account_id": self.access_account.pk,
                "new_password": "rotated-demo-password",
            },
        )

        self.assertRedirects(response, reverse("tool_account_manager"))
        self.access_account.refresh_from_db()
        self.assertEqual(self.access_account.status, ToolAccessAccount.Status.AVAILABLE)
        self.assertEqual(self.access_account.username, "amt-rental-demo@example.test")
        self.assertEqual(self.access_account.get_access_password(), "rotated-demo-password")

    def test_staff_can_add_an_encrypted_login_from_html_form(self):
        administrator = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)

        page = self.client.get(reverse("tool_account_manager"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Add a tool login")

        response = self.client.post(
            reverse("tool_account_manager"),
            {
                "action": "add_account",
                "tool": self.amt.pk,
                "username": "new-amt@example.test",
                "password": "new-demo-password",
            },
        )

        self.assertRedirects(response, reverse("tool_account_manager"))
        account = ToolAccessAccount.objects.get(username="new-amt@example.test")
        self.assertNotEqual(account.encrypted_password, "new-demo-password")
        self.assertEqual(account.get_access_password(), "new-demo-password")

    def test_admin_dashboard_has_public_home_link(self):
        self.client.force_login(self.platform_owner)

        response = self.client.get(reverse("admin_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<a href="/"><span>⌂</span> Home</a>', html=True)
        self.assertContains(response, "data-auth-theme-toggle")

    def test_admin_dashboard_lists_expired_accounts_for_rotation(self):
        from datetime import timedelta

        from django.utils import timezone

        rental = Rental.objects.create(
            client=self.user,
            tool=self.amt,
            title=self.amt.name,
            item_name=self.amt.name,
            start_date=timezone.localdate() - timedelta(days=2),
            end_date=timezone.localdate() - timedelta(days=1),
            total_amount=Decimal("0.50"),
        )
        self.access_account.status = ToolAccessAccount.Status.ASSIGNED
        self.access_account.rental = rental
        self.access_account.expires_at = rental.end_date
        self.access_account.save(update_fields=["status", "rental", "expires_at"])
        administrator = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)

        response = self.client.get(reverse("admin_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="dashboard-shell admin-shell tool-marketplace-shell"')
        self.assertContains(response, "Place an order")
        self.assertContains(response, "Change password")
        self.assertContains(response, self.access_account.username)
        self.access_account.refresh_from_db()
        self.assertEqual(self.access_account.status, ToolAccessAccount.Status.ROTATION_REQUIRED)

    def test_admin_dashboard_lists_currently_rented_accounts(self):
        from datetime import timedelta

        from django.utils import timezone

        rental = Rental.objects.create(
            client=self.user,
            tool=self.amt,
            title=self.amt.name,
            item_name=self.amt.name,
            start_date=timezone.localdate(),
            end_date=timezone.localdate() + timedelta(days=2),
            total_amount=Decimal("1.00"),
        )
        self.access_account.status = ToolAccessAccount.Status.ASSIGNED
        self.access_account.rental = rental
        self.access_account.expires_at = rental.end_date
        self.access_account.save(update_fields=["status", "rental", "expires_at"])
        administrator = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)

        response = self.client.get(reverse("admin_dashboard"))

        self.assertContains(response, "Accounts currently rented")
        self.assertContains(response, self.access_account.username)
        self.assertContains(response, self.user.email)

    def test_superuser_dashboard_shows_the_sales_wallet_balance(self):
        self.platform_owner.wallet.balance = Decimal("12.50")
        self.platform_owner.wallet.save(update_fields=["balance"])
        self.client.force_login(self.platform_owner)

        response = self.client.get(reverse("admin_dashboard"))

        self.assertContains(response, "Superuser sales wallet")
        self.assertContains(response, "<strong>12.50 <small>USDT</small></strong>", html=False)

    def test_admin_can_assign_an_available_account_to_a_paid_rental(self):
        starts_at = timezone.now()
        expires_at = starts_at + timedelta(days=1)
        rental = Rental.objects.create(
            client=self.user,
            tool=self.amt,
            title=self.amt.name,
            item_name=self.amt.name,
            start_date=timezone.localtime(starts_at).date(),
            end_date=timezone.localtime(expires_at).date(),
            starts_at=starts_at,
            expires_at=expires_at,
            total_amount=Decimal("0.50"),
        )
        administrator = get_user_model().objects.create_user(
            username="admin",
            email="admin@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(administrator)
        response = self.client.post(
            reverse("tool_account_manager"),
            {
                "action": "assign_account",
                "rental_id": rental.pk,
                "account_id": self.access_account.pk,
            },
        )

        self.assertRedirects(response, reverse("tool_account_manager"))
        self.access_account.refresh_from_db()
        self.assertEqual(self.access_account.rental, rental)
        self.assertEqual(self.access_account.status, ToolAccessAccount.Status.ASSIGNED)

    def test_buying_credits_debits_wallet_and_updates_tool_balance(self):
        self.wallet.balance = Decimal("3.00")
        self.wallet.save()

        response = self.client.post(
            reverse("buy_credits", args=[self.amt.pk]),
            {
                "quantity": "2",
                "customer_email": "customer@example.com",
                "next": reverse("tool_catalog"),
            },
        )

        self.assertRedirects(response, reverse("tool_catalog"))
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("1.00"))
        self.assertEqual(
            CreditBalance.objects.get(user=self.user, product=self.amt).balance,
            2,
        )
        self.platform_owner.wallet.refresh_from_db()
        self.assertEqual(self.platform_owner.wallet.balance, Decimal("2.00"))
        sale_income = self.platform_owner.wallet.transactions.get(
            transaction_type=Transaction.Type.SALE_INCOME,
        )
        self.assertEqual(sale_income.amount, Decimal("2.00"))
        transaction = self.wallet.transactions.get(transaction_type=Transaction.Type.CREDITS)
        self.assertEqual(transaction.amount, Decimal("2.00"))
        self.assertEqual(transaction.customer_email, "customer@example.com")
        self.assertContains(
            self.client.get(reverse("rental_history")),
            "customer@example.com",
        )
        self.client.force_login(self.platform_owner)
        owner_wallet_page = self.client.get(reverse("wallet"))
        self.assertContains(owner_wallet_page, "Sale income")
        self.assertContains(owner_wallet_page, "+2.00 USDT")

    def test_insufficient_balance_does_not_create_order_history_or_debit(self):
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})
        self.client.post(
            reverse("buy_credits", args=[self.amt.pk]),
            {"quantity": "1", "customer_email": "customer@example.com"},
        )

        self.assertFalse(Rental.objects.filter(client=self.user).exists())
        self.assertFalse(CreditBalance.objects.filter(user=self.user).exists())
        self.assertFalse(self.wallet.transactions.exists())
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        self.platform_owner.wallet.refresh_from_db()
        self.assertEqual(self.platform_owner.wallet.balance, Decimal("0.00"))

    @patch("marketplace.order_services.place_flashx_order")
    def test_insufficient_wallet_does_not_create_flashx_order_or_history(
        self,
        place_order,
    ):
        offer = SupplierOffer.objects.get(service_id="100020")
        self.wallet.balance = Decimal("5.00")
        self.wallet.save(update_fields=["balance"])

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {
                "customer_email": "customer@example.com",
                "next": reverse("tool_catalog"),
            },
            follow=True,
        )

        self.assertContains(response, 'data-low-balance-popup')
        self.assertContains(response, "No order was placed and no funds were charged.")
        self.assertContains(response, offer.name)
        self.assertContains(response, "20.00 USDT")
        self.assertFalse(self.wallet.transactions.exists())
        self.assertFalse(SupplierOrder.objects.exists())
        place_order.assert_not_called()
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))

    def test_low_balance_prompt_tracks_the_selected_order_and_shortfall(self):
        self.wallet.balance = Decimal("0.25")
        self.wallet.save(update_fields=["balance"])

        rental_response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"next": reverse("tool_catalog")},
        )
        self.assertRedirects(
            rental_response,
            reverse("tool_catalog"),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            self.client.session.get("low_balance_purchase"),
            {"name": self.amt.name, "price": "0.50"},
        )
        rental_page = self.client.get(reverse("tool_catalog"))
        self.assertContains(rental_page, 'data-low-balance-popup')
        self.assertContains(rental_page, "No order was placed and no funds were charged.")
        self.assertContains(rental_page, "AMT Tool")
        self.assertContains(rental_page, "0.25 USDT</dd>")
        self.assertContains(rental_page, "Minimum deposit")
        self.assertContains(rental_page, 'min="1.00"')
        self.assertContains(rental_page, 'value="1.00"')

        self.wallet.balance = Decimal("1.25")
        self.wallet.save(update_fields=["balance"])
        credit_response = self.client.post(
            reverse("buy_credits", args=[self.amt.pk]),
            {
                "quantity": "3",
                "customer_email": "customer@example.com",
                "next": reverse("tool_catalog"),
            },
        )
        self.assertRedirects(
            credit_response,
            reverse("tool_catalog"),
            fetch_redirect_response=False,
        )
        credit_page = self.client.get(reverse("tool_catalog"))
        self.assertContains(credit_page, "3.00 USDT")
        self.assertContains(credit_page, "1.75 USDT</dd>")
        self.assertContains(credit_page, 'min="1.75"')
        self.assertContains(credit_page, 'value="1.75"')

    def test_credit_purchase_requires_a_valid_service_email(self):
        self.wallet.balance = Decimal("5.00")
        self.wallet.save(update_fields=["balance"])

        for customer_email in ("", "not-an-email"):
            response = self.client.post(
                reverse("buy_credits", args=[self.amt.pk]),
                {
                    "quantity": "1",
                    "customer_email": customer_email,
                    "next": reverse("tool_catalog"),
                },
                follow=True,
            )
            self.assertContains(response, "Enter a valid email registered with the service provider.")

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))
        self.assertFalse(CreditBalance.objects.filter(user=self.user).exists())
        self.assertFalse(
            self.wallet.transactions.filter(transaction_type=Transaction.Type.CREDITS).exists()
        )

    def test_customer_wallet_deposit_is_not_recorded_as_admin_sale_income(self):
        response = self.client.post(reverse("add_funds"), {"amount": "10.00"})

        self.assertRedirects(response, reverse("wallet"))
        self.platform_owner.wallet.refresh_from_db()
        self.assertEqual(self.platform_owner.wallet.balance, Decimal("0.00"))
        self.assertFalse(
            self.platform_owner.wallet.transactions.filter(
                transaction_type=Transaction.Type.SALE_INCOME,
            ).exists()
        )

    def test_non_rentable_product_cannot_be_rented(self):
        self.amt.is_rentable = False
        self.amt.save(update_fields=["is_rentable"])

        response = self.client.post(
            reverse("rent_tool", args=[self.amt.pk]),
            {"days": "31"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Rental.objects.filter(client=self.user).exists())
        self.assertEqual(self.wallet.balance, Decimal("0.00"))

    def test_server_service_cannot_be_rented_even_if_flagged_rentable(self):
        server_service = ToolProduct.objects.create(
            name="Server Activation Rental Attempt",
            category="Server Services",
            description="Activation service",
            rental_price_per_day=Decimal("2.00"),
            credit_price=Decimal("1.00"),
            is_rentable=True,
            supports_credits=True,
        )
        self.wallet.balance = Decimal("5.00")
        self.wallet.save(update_fields=["balance"])

        response = self.client.post(
            reverse("rent_tool", args=[server_service.pk]),
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Rental.objects.filter(client=self.user).exists())
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("5.00"))

    def test_no_available_account_rejects_rental_without_charging(self):
        self.wallet.balance = Decimal("2.00")
        self.wallet.save()
        self.access_account.delete()

        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})

        rental = Rental.objects.get(client=self.user)
        self.assertEqual(rental.process_status, Rental.ProcessStatus.REJECTED)
        self.assertIn("no tool account is available", rental.process_message)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("2.00"))

    def test_invalid_tool_price_is_recorded_as_failed(self):
        ToolProduct.objects.filter(pk=self.amt.pk).update(rental_price_per_day=Decimal("0.00"))
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})
        rental = Rental.objects.get(client=self.user)
        self.assertEqual(rental.process_status, Rental.ProcessStatus.FAILED)
        self.assertIn("invalid rental price", rental.process_message)

    def test_rental_history_is_limited_to_signed_in_user(self):
        other_user = get_user_model().objects.create_user(
            username="another",
            email="another@example.com",
            password="Zebra!Safe432",
        )
        Rental.objects.create(
            client=other_user,
            tool=self.amt,
            title=self.amt.name,
            item_name=self.amt.name,
            start_date="2026-11-24",
            end_date="2026-11-25",
            total_amount=Decimal("0.50"),
        )

        response = self.client.get(reverse("rental_history"))
        self.assertContains(response, "Your order and activity history will appear here.")
        self.assertNotContains(response, self.amt.name)

    def test_order_history_shows_rentals_and_credit_orders_with_statuses(self):
        today = timezone.localdate()
        Rental.objects.create(
            client=self.user,
            tool=self.amt,
            title="Pending tool request",
            item_name=self.amt.name,
            start_date=today,
            end_date=today,
            total_amount=Decimal("0.50"),
            process_status=Rental.ProcessStatus.PENDING,
        )
        Rental.objects.create(
            client=self.user,
            tool=self.amt,
            title="Admin-cancelled request",
            item_name=self.amt.name,
            start_date=today,
            end_date=today,
            total_amount=Decimal("0.50"),
            process_status=Rental.ProcessStatus.CANCELLED,
            process_message="Cancelled by an administrator.",
        )
        Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.CREDITS,
            amount=Decimal("2.00"),
            status=Transaction.Status.PENDING,
            description="Two AMT Tool credits",
            reference="CRD-PENDING-TEST",
        )
        Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.CREDITS,
            amount=Decimal("1.00"),
            status=Transaction.Status.FAILED,
            description="One AMT Tool credit",
            reference="CRD-FAILED-TEST",
        )

        response = self.client.get(reverse("rental_history"))

        self.assertContains(response, "Two AMT Tool credits")
        self.assertContains(response, "class=\"order-status-pill process-pending\">In progress")
        self.assertContains(response, "class=\"order-status-pill process-cancelled\">Cancelled")
        self.assertContains(response, "class=\"order-status-pill process-failed\">Failed")
        self.assertContains(response, 'id="order-history-search"')
        self.assertContains(response, 'class="order-detail-dialog"')
        self.assertContains(response, "Cancelled by an administrator.")

    def test_successful_credit_order_message_links_to_activity_history(self):
        self.wallet.balance = Decimal("5.00")
        self.wallet.save(update_fields=["balance"])

        response = self.client.post(
            reverse("buy_credits", args=[self.amt.pk]),
            {
                "quantity": "1",
                "customer_email": "flashx-user@example.com",
                "next": reverse("home"),
            },
            follow=True,
        )

        self.assertContains(response, "1 AMT Tool credit added to your account.")
        self.assertContains(response, ">Success</h2>")
        self.assertContains(response, "data-order-success-popup")
        self.assertContains(response, "View order history")
        self.assertContains(response, reverse("rental_history"))

    def test_paid_rental_without_account_shows_helpful_access_page(self):
        starts_at = timezone.now()
        expires_at = starts_at + timedelta(days=1)
        rental = Rental.objects.create(
            client=self.user,
            tool=self.amt,
            title=self.amt.name,
            item_name=self.amt.name,
            start_date=timezone.localtime(starts_at).date(),
            end_date=timezone.localtime(expires_at).date(),
            starts_at=starts_at,
            expires_at=expires_at,
            total_amount=Decimal("0.50"),
            process_status=Rental.ProcessStatus.SUCCESS,
        )

        response = self.client.get(reverse("rental_access", args=[rental.pk]))

        self.assertEqual(response.status_code, 409)
        self.assertTemplateUsed(response, "marketplace/rental_access_unavailable.html")
        self.assertContains(response, "No tool account is assigned", status_code=409)
