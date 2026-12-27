import json
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.api_keys import hash_api_key, issue_reseller_api_key
from accounts.models import ResellerAPIKey
from marketplace.models import (
    ResellerAPISettings,
    Supplier,
    SupplierOffer,
    SupplierOrder,
)
from marketplace.supplier_api import SupplierOrderResult
from wallet.models import Transaction, Wallet


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
)
class ResellerApiTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="api-reseller",
            email="api-reseller@example.com",
            password="test-password",
        )
        self.other_user = user_model.objects.create_user(
            username="other-api-reseller",
            email="other-api-reseller@example.com",
            password="test-password",
        )
        self.wallet = Wallet.objects.get(user=self.user)
        self.wallet.balance = Decimal("50.00")
        self.wallet.save(update_fields=("balance", "updated_at"))
        self.api_key = issue_reseller_api_key(self.user)
        self.supplier = Supplier.objects.create(
            name="API Dhru Supplier",
            integration_type=Supplier.IntegrationType.DHRU_FUSION,
            api_base_url="https://supplier.example/distributor-api.html",
            api_username="supplier@example.com",
        )
        self.offer = SupplierOffer.objects.create(
            supplier=self.supplier,
            name="Account activation - 12 hours",
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            duration="12 hours",
            description="Activate an account for 12 hours.",
            service_id="1",
            price=Decimal("2.00"),
            is_active=True,
        )

    def test_public_api_docs_show_endpoints_and_key_management(self):
        response = self.client.get(reverse("api_docs"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "GSMDANTECH Reseller API")
        self.assertContains(response, "Connect your application")
        self.assertContains(response, "GET /api/v1/catalog/")
        self.assertContains(response, "POST /api/v1/orders/")
        self.assertContains(response, "Sign in to generate an API key")
        self.assertContains(self.client.get(reverse("home")), "API Docs")

    def test_public_api_docs_have_documentation_alias(self):
        response = self.client.get(reverse("api_documentation"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Connect your application")

    def test_reseller_dashboard_exposes_api_key_and_supplier_connection_details(self):
        self.client.force_login(self.user)

        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, "API access")

        access_page = self.client.get(reverse("api_access"))
        self.assertContains(access_page, "GSMDANTECH supplier API")
        self.assertContains(access_page, "https://gsmdantech.up.railway.app/api/v1/")
        self.assertContains(access_page, "GET /catalog/")
        self.assertContains(access_page, "POST /orders/")
        self.assertContains(access_page, self.user.email)
        self.assertContains(access_page, "charged to your GSMDANTECH wallet")

    def api_get(self, url, key=None, **extra):
        return self.client.get(
            url,
            HTTP_AUTHORIZATION=f"Bearer {key or self.api_key}",
            **extra,
        )

    def api_post(self, url, payload, key=None, idempotency_key="activation-001"):
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {key or self.api_key}",
            HTTP_IDEMPOTENCY_KEY=idempotency_key,
        )

    def test_api_requires_valid_reseller_bearer_key(self):
        url = reverse("api_catalog")

        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.api_get(url, key="gsmd_invalid").status_code, 401)

        response = self.api_get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"][0]["type"], "activation")

    def test_staff_account_is_not_allowed_to_use_reseller_api(self):
        staff_user = get_user_model().objects.create_user(
            username="api-staff",
            email="api-staff@example.com",
            password="test-password",
            is_staff=True,
        )
        staff_key = issue_reseller_api_key(staff_user)

        response = self.api_get(reverse("api_catalog"), key=staff_key)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json()["error"]["code"],
            "reseller_access_required",
        )

    def test_catalog_and_wallet_return_only_published_offer_and_usdt_balance(self):
        hidden_offer = SupplierOffer.objects.create(
            supplier=self.supplier,
            name="Hidden offer",
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            duration="3 months",
            description="Hidden",
            service_id="2",
            price=Decimal("18.00"),
            is_active=False,
        )

        catalog = self.api_get(reverse("api_catalog")).json()["data"]
        wallet = self.api_get(reverse("api_wallet")).json()["data"]
        visible_offer_ids = {offer["id"] for offer in catalog}

        self.assertIn(self.offer.pk, visible_offer_ids)
        self.assertNotIn(hidden_offer.pk, visible_offer_ids)
        visible_offer = next(
            offer for offer in catalog if offer["id"] == self.offer.pk
        )
        self.assertEqual(visible_offer["price"], "2.00")
        self.assertTrue(visible_offer["requires_customer_email"])
        self.assertEqual(wallet["balance"], "50.00")
        self.assertEqual(wallet["currency"], "USDT")

    @patch("marketplace.order_services.place_dhru_fusion_order")
    @patch("marketplace.order_services.record_platform_sale")
    def test_api_activation_debits_wallet_and_retries_are_idempotent(
        self,
        record_sale,
        place_order,
    ):
        place_order.return_value = SupplierOrderResult(
            provider_reference="DHRU-1001",
            status="success",
            message="Activation completed.",
            login_username="api-customer@example.com",
            login_password="activation-password",
        )
        payload = {
            "offer_id": self.offer.pk,
            "customer_email": "api-customer@example.com",
        }
        url = reverse("api_orders")

        first = self.api_post(url, payload)
        replay = self.api_post(url, payload)

        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertFalse(first.json()["replayed"])
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(
            first.json()["data"]["credentials"]["password"],
            "activation-password",
        )
        self.assertEqual(
            first.json()["data"]["status"],
            SupplierOrder.Status.COMPLETED,
        )
        history = self.api_get(url)
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.json()["total"], 1)
        self.assertEqual(
            history.json()["data"][0]["credentials"]["password"],
            "activation-password",
        )
        place_order.assert_called_once_with(
            self.supplier,
            self.offer.service_id,
            "api-customer@example.com",
        )
        record_sale.assert_called_once()
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("48.00"))
        self.assertEqual(
            Transaction.objects.filter(wallet=self.wallet).count(),
            1,
        )

    @patch("marketplace.order_services.place_dhru_fusion_order")
    def test_idempotency_key_cannot_be_reused_for_a_different_order(
        self,
        place_order,
    ):
        place_order.return_value = SupplierOrderResult(
            provider_reference="DHRU-1001",
            status="pending",
            message="Waiting for provider.",
        )
        first_payload = {
            "offer_id": self.offer.pk,
            "customer_email": "api-customer@example.com",
        }
        first = self.api_post(reverse("api_orders"), first_payload)
        other_offer = SupplierOffer.objects.create(
            supplier=self.supplier,
            name="Account activation - 3 months",
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            duration="3 months",
            description="Activate an account for 3 months.",
            service_id="2",
            price=Decimal("18.00"),
            is_active=True,
        )
        conflict = self.api_post(
            reverse("api_orders"),
            {
                "offer_id": other_offer.pk,
                "customer_email": "api-customer@example.com",
            },
        )

        self.assertEqual(first.status_code, 201)
        self.assertEqual(conflict.status_code, 409)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("48.00"))

    @patch("marketplace.order_services.place_dhru_fusion_order")
    def test_orders_are_private_to_authenticated_reseller(self, place_order):
        place_order.return_value = SupplierOrderResult(
            provider_reference="DHRU-1001",
            status="pending",
            message="Waiting for provider.",
        )
        order = self.api_post(
            reverse("api_orders"),
            {
                "offer_id": self.offer.pk,
                "customer_email": "api-customer@example.com",
            },
        )
        order_id = order.json()["data"]["id"]
        other_key = issue_reseller_api_key(self.other_user)

        response = self.api_get(
            reverse("api_order_detail", args=(order_id,)),
            key=other_key,
        )

        self.assertEqual(response.status_code, 404)

    def test_wallet_shortfall_returns_payment_required_without_creating_order(self):
        self.wallet.balance = Decimal("1.00")
        self.wallet.save(update_fields=("balance", "updated_at"))

        response = self.api_post(
            reverse("api_orders"),
            {
                "offer_id": self.offer.pk,
                "customer_email": "api-customer@example.com",
            },
        )

        self.assertEqual(response.status_code, 402)
        self.assertEqual(
            response.json()["error"]["code"],
            "insufficient_wallet_balance",
        )
        self.assertFalse(SupplierOrder.objects.filter(transaction__wallet=self.wallet).exists())

    def test_reseller_can_generate_and_revoke_key_without_showing_saved_key(self):
        ResellerAPIKey.objects.filter(user=self.user).delete()
        self.client.force_login(self.user)
        access_url = reverse("api_access")

        generated = self.client.post(access_url, {"action": "generate"})
        self.assertEqual(generated.status_code, 200)
        self.assertContains(generated, "Copy this API key now")
        self.assertContains(generated, "gsmd_")
        saved_key = ResellerAPIKey.objects.get(user=self.user)
        self.assertEqual(saved_key.key_hash, hash_api_key(
            generated.context["generated_api_key"],
        ))

        later_page = self.client.get(access_url)
        self.assertNotContains(
            later_page,
            generated.context["generated_api_key"],
        )
        self.assertContains(later_page, saved_key.key_prefix)

        revoked = self.client.post(access_url, {"action": "revoke"})
        self.assertEqual(revoked.status_code, 302)
        self.assertFalse(ResellerAPIKey.objects.filter(user=self.user).exists())

    def test_superuser_can_configure_api_url_and_disable_api(self):
        admin = get_user_model().objects.create_superuser(
            username="api-admin",
            email="api-admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin)
        manager_url = reverse("reseller_api_manager")

        page = self.client.get(manager_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Connection settings")
        self.assertContains(page, self.user.email)
        self.assertContains(
            self.client.get(reverse("admin_dashboard")),
            manager_url,
        )

        saved = self.client.post(
            manager_url,
            {
                "action": "save_settings",
                "public_site_url": "https://api.gsmdantech.example/",
            },
        )

        self.assertRedirects(saved, manager_url)
        api_settings = ResellerAPISettings.objects.get(pk=1)
        self.assertEqual(api_settings.public_site_url, "https://api.gsmdantech.example")
        self.assertFalse(api_settings.is_enabled)

        docs = self.client.get(reverse("api_docs"))
        self.assertContains(docs, "https://api.gsmdantech.example/api/v1/")
        self.assertContains(docs, "temporarily disabled")
        disabled_response = self.api_get(reverse("api_catalog"))
        self.assertEqual(disabled_response.status_code, 503)
        self.assertEqual(disabled_response.json()["error"]["code"], "api_disabled")

    def test_superuser_can_rotate_and_revoke_reseller_key(self):
        admin = get_user_model().objects.create_superuser(
            username="key-admin",
            email="key-admin@example.com",
            password="test-password",
        )
        previous_key = self.api_key
        self.client.force_login(admin)
        manager_url = reverse("reseller_api_manager")

        generated = self.client.post(
            manager_url,
            {"action": "generate_key", "user_id": self.user.pk},
        )

        self.assertEqual(generated.status_code, 200)
        self.assertContains(generated, "Copy this API key now")
        new_token = generated.context["generated_api_key"]
        self.assertNotEqual(new_token, previous_key)
        saved_key = ResellerAPIKey.objects.get(user=self.user)
        self.assertEqual(saved_key.key_hash, hash_api_key(new_token))
        self.assertNotEqual(saved_key.key_hash, hash_api_key(previous_key))

        revoked = self.client.post(
            manager_url,
            {"action": "revoke_key", "user_id": self.user.pk},
        )
        self.assertRedirects(revoked, manager_url)
        self.assertFalse(ResellerAPIKey.objects.filter(user=self.user).exists())

    def test_non_superuser_cannot_manage_reseller_api(self):
        staff_user = get_user_model().objects.create_user(
            username="api-manager-staff",
            email="api-manager-staff@example.com",
            password="test-password",
            is_staff=True,
        )
        self.client.force_login(staff_user)

        response = self.client.get(reverse("reseller_api_manager"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])
