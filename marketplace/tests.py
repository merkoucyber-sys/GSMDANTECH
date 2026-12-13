from datetime import timedelta
from io import BytesIO
from decimal import Decimal
import json
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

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
from marketplace.models import (
    CreditBalance,
    Rental,
    ResellerPrice,
    Supplier,
    SupplierOffer,
    ToolAccessAccount,
    ToolProduct,
)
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
        self.assertContains(response, 'class="dashboard-shell tool-marketplace-shell"')
        self.assertContains(response, "Place an order")

    def test_tool_catalog_page_shows_rental_and_credit_prices(self):
        response = self.client.get(reverse("tool_catalog"))
        self.assertContains(response, "AMT Tool")
        self.assertContains(response, "0.50 USDT")
        self.assertContains(response, "1.00 USDT")
        self.assertContains(response, "1 account")
        self.assertContains(response, "Place an order")
        self.assertContains(response, "service=server-credits")
        self.assertContains(response, "service=rentals")
        self.assertContains(response, "Server &amp; Credits")
        self.assertContains(response, 'id="catalog-type-filter"')
        self.assertContains(response, 'id="tool-search"')
        self.assertNotContains(response, "Rent owned tools")
        self.assertContains(response, "IMEI Service")
        self.assertContains(response, 'class="dashboard-shell tool-marketplace-shell"')
        self.assertContains(response, 'name="customer_email"')
        self.assertContains(response, "Registered service email")

    def test_homepage_opens_order_dialogs_for_rent_credit_and_activation(self):
        response = self.client.get(reverse("home"))
        activation = SupplierOffer.objects.filter(
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            is_active=True,
        ).first()

        self.assertIsNotNone(activation)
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
            "insufficient wallet balance",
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
        self.assertContains(self.client.get(reverse("tool_catalog")), "Supplier: Mapped supplier")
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

    def test_activation_offers_are_listed_without_supplier_rentals(self):
        response = self.client.get(reverse("tool_catalog"))

        self.assertEqual(response.context["supplier_offers"].count(), 3)
        self.assertContains(response, "Server services and credits")
        self.assertNotContains(response, "FlashXPro Tool - 24-hour rental")
        self.assertContains(response, "FlashXPro Tool - 3-month activation")
        self.assertContains(response, "25.00 USDT")
        self.assertContains(response, "Activate for 3 months")
        self.assertContains(response, "Available to order")
        self.assertNotContains(response, "Ordering soon")
        activation_offer = response.context["supplier_offers"].filter(
            offer_type=SupplierOffer.OfferType.ACTIVATION,
        ).first()
        self.assertTrue(activation_offer.requires_registered_email)

    def test_supplier_rental_offer_cannot_be_purchased(self):
        offer = SupplierOffer.objects.get(
            offer_type=SupplierOffer.OfferType.RENTAL,
        )
        self.wallet.balance = Decimal("10.00")
        self.wallet.save(update_fields=["balance"])

        response = self.client.post(
            reverse("buy_supplier_offer", args=[offer.pk]),
            {"customer_email": "user@example.com"},
            follow=True,
        )

        self.assertContains(response, "Supplier rentals are not available")
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))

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
        )

        self.assertRedirects(response, reverse("tool_catalog"))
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
        order = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        self.assertEqual(order.status, Transaction.Status.COMPLETED)
        self.assertEqual(order.amount, Decimal("25.00"))
        self.assertEqual(order.customer_email, "flashx-user@example.com")
        self.assertIn("FXP-123", order.description)

    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_activation_failure_does_not_charge_wallet(self, build_opener):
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

        self.assertContains(response, "FlashX order failed")
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("30.00"))
        order = self.wallet.transactions.get(
            transaction_type=Transaction.Type.ACTIVATION,
        )
        self.assertEqual(order.status, Transaction.Status.FAILED)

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
        self.assertTrue(response.context["supplier_offers"].exists())
        self.assertContains(response, 'value="rentals" selected')
        self.assertContains(response, 'data-rentals="true"')
        self.assertContains(response, 'data-server-credits="true"')
        self.assertNotContains(response, "Rent owned tools")
        self.assertNotContains(response, "FlashXPro Tool - 24-hour rental")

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
            {SupplierOffer.OfferType.ACTIVATION, SupplierOffer.OfferType.CREDITS},
        )
        self.assertEqual(response.context["selected_service"], "server-credits")
        self.assertContains(response, "Manual Server Activation")
        self.assertContains(response, "FlashXPro Tool - 3-month activation")
        self.assertContains(response, "FlashXPro Credit Pack")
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
        opener.open.side_effect = [balance_response, catalog_response]
        self.client.force_login(self.platform_owner)

        response = self.client.post(
            reverse("test_supplier_connection", args=[supplier.pk]),
            follow=True,
        )

        self.assertEqual(response.redirect_chain[-1][0], reverse("supplier_manager"))
        self.assertEqual(opener.open.call_count, 2)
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
        self.assertContains(response, "12.50 USDT")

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

    def test_insufficient_balance_is_recorded_as_rejected_without_debit(self):
        self.client.post(reverse("rent_tool", args=[self.amt.pk]), {"days": "1"})
        self.client.post(
            reverse("buy_credits", args=[self.amt.pk]),
            {"quantity": "1", "customer_email": "customer@example.com"},
        )

        rental = Rental.objects.get(client=self.user)
        self.assertEqual(rental.process_status, Rental.ProcessStatus.REJECTED)
        self.assertIn("insufficient wallet balance", rental.process_message)
        self.assertFalse(CreditBalance.objects.filter(user=self.user).exists())
        self.assertEqual(self.wallet.transactions.count(), 1)
        failed_transaction = self.wallet.transactions.get()
        self.assertEqual(failed_transaction.status, Transaction.Status.FAILED)
        self.assertEqual(failed_transaction.amount, Decimal("0.50"))
        self.assertEqual(failed_transaction.description.find("Rejected"), 0)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        self.platform_owner.wallet.refresh_from_db()
        self.assertEqual(self.platform_owner.wallet.balance, Decimal("0.00"))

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
                "next": reverse("dashboard"),
            },
            follow=True,
        )

        self.assertContains(response, "1 credits added for AMT Tool.")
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
