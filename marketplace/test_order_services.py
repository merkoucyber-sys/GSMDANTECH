import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from marketplace.forms import SupplierForm, SupplierOfferCreateForm
from marketplace.models import Supplier, SupplierOffer, SupplierOrder
from marketplace.order_services import create_supplier_order, process_due_supplier_orders
from marketplace.supplier_api import SupplierOrderResult
from marketplace.supplier_api import SupplierConnectionError
from wallet.models import Transaction, Wallet


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
)
class SupplierBalanceRetryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="customer",
            email="customer@example.com",
            password="test-password",
        )
        wallet = Wallet.objects.get(user=self.user)
        wallet.balance = Decimal("90.00")
        wallet.save(update_fields=("balance", "updated_at"))
        supplier = Supplier.objects.create(
            name="FlashX",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://supplier.example",
        )
        offer = SupplierOffer.objects.create(
            supplier=supplier,
            name="Tool rental",
            offer_type=SupplierOffer.OfferType.RENTAL,
            duration="1 month",
            description="Rental",
            service_id="123",
            price=Decimal("10.00"),
        )
        self.transaction = Transaction.objects.create(
            wallet=wallet,
            transaction_type=Transaction.Type.RENTAL,
            amount=Decimal("10.00"),
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-RETRY-TEST",
        )
        self.order = SupplierOrder.objects.create(
            transaction=self.transaction,
            supplier=supplier,
            offer=offer,
            status=SupplierOrder.Status.PROCESSING,
            scheduled_at=timezone.now() - timedelta(seconds=6),
            submitted_at=timezone.now() - timedelta(seconds=6),
            updated_at=timezone.now() - timedelta(seconds=6),
            status_message=(
                SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX
                + " insufficient balance"
            ),
        )
        SupplierOrder.objects.filter(pk=self.order.pk).update(
            updated_at=timezone.now() - timedelta(seconds=6),
        )

    @patch("marketplace.order_services.record_platform_sale")
    @patch("marketplace.order_services.place_flashx_order")
    def test_retries_insufficient_balance_order_after_wait(
        self,
        place_order,
        record_sale,
    ):
        place_order.return_value = SupplierOrderResult(
            provider_reference="FLASHX-123",
            status="success",
            message="Order completed",
            login_username="rental-user",
            login_password="rental-pass-01",
        )

        process_due_supplier_orders()

        place_order.assert_called_once()
        record_sale.assert_called_once()
        self.order.refresh_from_db()
        self.transaction.refresh_from_db()
        self.assertEqual(self.order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(self.transaction.status, Transaction.Status.COMPLETED)
        self.assertEqual(self.order.get_provider_login_password(), "rental-pass-01")

        self.client.force_login(self.user)
        response = self.client.get(reverse("rental_history"))
        self.assertContains(response, "rental-user")
        self.assertContains(response, "rental-pass-01")

        other_user = get_user_model().objects.create_user(
            username="other-customer",
            email="other@example.com",
            password="test-password",
        )
        self.client.force_login(other_user)
        other_response = self.client.get(reverse("rental_history"))
        self.assertNotContains(other_response, "rental-pass-01")

    @patch("marketplace.order_services.place_flashx_order")
    def test_does_not_retry_insufficient_balance_order_before_wait(
        self,
        place_order,
    ):
        SupplierOrder.objects.filter(pk=self.order.pk).update(
            updated_at=timezone.now() - timedelta(seconds=4),
        )

        process_due_supplier_orders()

        place_order.assert_not_called()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, SupplierOrder.Status.PROCESSING)

    def test_customer_can_view_their_order_but_not_another_customers(self):
        other_user = get_user_model().objects.create_user(
            username="other-customer",
            email="other@example.com",
            password="test-password",
        )
        other_wallet = Wallet.objects.get(user=other_user)
        other_transaction = Transaction.objects.create(
            wallet=other_wallet,
            transaction_type=Transaction.Type.CREDITS,
            amount=Decimal("10.00"),
            status=Transaction.Status.PENDING,
            description="Tool credits",
            reference="SUP-OTHER-CUSTOMER",
        )
        SupplierOrder.objects.create(
            transaction=other_transaction,
            supplier=self.order.supplier,
            offer=self.order.offer,
            status=SupplierOrder.Status.PROCESSING,
            scheduled_at=timezone.now(),
        )

        self.client.force_login(self.user)
        response = self.client.get(reverse("rental_history"))

        self.assertContains(response, self.transaction.reference)
        self.assertNotContains(response, other_transaction.reference)


class FlashXRentalReplyTests(TestCase):
    @patch("marketplace.supplier_api.build_opener")
    @patch.object(Supplier, "get_api_credentials", return_value="test-api-key")
    def test_replied_rental_extracts_login_details(self, get_credentials, build_opener):
        from marketplace.supplier_api import place_flashx_order

        response = build_opener.return_value.open.return_value.__enter__.return_value
        response.getcode.return_value = 200
        response.read.return_value = (
            b'{"order":{"id":"FX-90","status":"replied",'
            b'"reply":"Login: rental-user Password: rental-pass-01"}}'
        )
        supplier = Supplier(
            name="FlashX",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://supplier.example",
        )

        result = place_flashx_order(supplier, "rental", "123", "")

        self.assertEqual(result.status, "success")
        self.assertEqual(result.provider_reference, "FX-90")
        self.assertEqual(result.login_username, "rental-user")
        self.assertEqual(result.login_password, "rental-pass-01")


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
)
class FlashXDelayedReplyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="flashx-reply-customer",
            email="flashx-reply@example.com",
            password="test-password",
        )
        self.wallet = Wallet.objects.get(user=self.user)
        self.supplier = Supplier.objects.create(
            name="FlashX delayed replies",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://supplier.example/api/v1",
        )
        self.supplier.set_api_credentials("flashx-api-key")
        self.supplier.save(update_fields=("api_credentials_encrypted",))
        self.offer = SupplierOffer.objects.create(
            supplier=self.supplier,
            name="FlashX rental",
            offer_type=SupplierOffer.OfferType.RENTAL,
            duration="1 month",
            description="FlashX rental",
            service_id="15",
            price=Decimal("10.00"),
        )
        self.transaction = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.RENTAL,
            amount=Decimal("10.00"),
            status=Transaction.Status.PENDING,
            description=self.offer.name,
            reference="FLASHX-DELAYED-REPLY",
        )
        self.order = SupplierOrder.objects.create(
            transaction=self.transaction,
            supplier=self.supplier,
            offer=self.offer,
            status=SupplierOrder.Status.PROCESSING,
            provider_reference="FX-REPLY-100",
            status_message="Waiting for FlashX reply.",
            scheduled_at=timezone.now() - timedelta(minutes=1),
        )
        SupplierOrder.objects.filter(pk=self.order.pk).update(
            updated_at=timezone.now() - timedelta(minutes=1),
        )

    @patch("marketplace.order_services.record_platform_sale")
    @patch("marketplace.supplier_api.build_opener")
    def test_flashx_reply_poll_completes_rental_and_saves_expiry(
        self,
        build_opener,
        record_sale,
    ):
        response = MagicMock()
        response.__enter__.return_value = response
        response.getcode.return_value = 200
        response.read.return_value = json.dumps({
            "orders": [{
                "id": "FX-REPLY-100",
                "status": "Replied",
                "admin_message": (
                    "Login: fxp-sample | Password: sample-password\n"
                    "FlashXPro Tool login\n"
                    "Valid until: 2026-12-31T18:17:39.226513+00:00 (UTC)"
                ),
                "rental_login": {
                    "username": "fxp-sample",
                    "password": "sample-password",
                    "expires_at": "2026-12-31T18:17:39.226513+00:00",
                },
            }],
        }).encode("utf-8")
        build_opener.return_value.open.return_value = response

        process_due_supplier_orders()

        self.order.refresh_from_db()
        self.transaction.refresh_from_db()
        self.assertEqual(self.order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(self.transaction.status, Transaction.Status.COMPLETED)
        self.assertEqual(self.order.provider_login_username, "fxp-sample")
        self.assertEqual(self.order.get_provider_login_password(), "sample-password")
        self.assertEqual(
            self.order.provider_login_expires_at,
            datetime.fromisoformat("2026-12-31T18:17:39.226513+00:00"),
        )
        record_sale.assert_called_once()
        request = build_opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(
            request.full_url,
            "https://supplier.example/api/v1/orders",
        )
        self.assertEqual(request.get_header("X-api-key"), "flashx-api-key")

        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "fxp-sample")
        self.assertContains(history, "sample-password")

    @patch("marketplace.order_services.record_platform_sale")
    @patch("marketplace.supplier_api.build_opener")
    def test_unmatched_flashx_order_is_not_completed(
        self,
        build_opener,
        record_sale,
    ):
        response = MagicMock()
        response.__enter__.return_value = response
        response.getcode.return_value = 200
        response.read.return_value = json.dumps({
            "orders": [{
                "order_id": "A-DIFFERENT-ORDER",
                "status": "Replied",
                "reply": "Login: another-user | Password: another-password",
            }],
        }).encode("utf-8")
        build_opener.return_value.open.return_value = response

        process_due_supplier_orders()

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(self.order.provider_login_username, "")
        self.assertEqual(self.order.provider_login_password_encrypted, "")
        record_sale.assert_not_called()


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
)
class ConfigurableRestSupplierTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="rest-customer",
            email="rest-customer@example.com",
            password="test-password",
        )
        self.wallet = Wallet.objects.get(user=self.user)
        self.wallet.balance = Decimal("50.00")
        self.wallet.save(update_fields=("balance", "updated_at"))
        self.api_config = {
            "auth": {"type": "api_key_header", "header": "X-API-Key"},
            "submit": {
                "method": "POST",
                "path": "/orders",
                "fields": {"provider_reference": "data.id"},
                "body": {
                    "service_id": "{{service_id}}",
                    "email": "{{customer_email}}",
                    "client_reference": "{{client_reference}}",
                },
            },
            "status": {
                "method": "GET",
                "path": "/orders/{{provider_reference}}",
                "fields": {
                    "status": "order.status",
                    "provider_reference": "order.id",
                    "message": "order.reply",
                },
                "status_values": {
                    "success": ["replied"],
                    "failed": ["failed", "rejected"],
                },
            },
        }
        self.supplier = Supplier.objects.create(
            name="Configurable REST",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://supplier.example/api/v1",
            api_config=self.api_config,
        )
        self.supplier.set_api_credentials("private-api-token")
        self.supplier.save(update_fields=("api_credentials_encrypted",))
        self.offer = SupplierOffer.objects.create(
            supplier=self.supplier,
            name="Configured rental",
            offer_type=SupplierOffer.OfferType.RENTAL,
            duration="24 hours",
            description="Configured REST rental",
            service_id="service-42",
            price=Decimal("10.00"),
        )

    def test_supplier_form_saves_rest_configuration_and_rejects_absolute_paths(self):
        valid_config = json.dumps(self.api_config)
        form = SupplierForm(data={
            "name": "Configured supplier",
            "fulfillment_method": "api",
            "api_protocol": "rest",
            "api_base_url": "https://supplier.example/api",
            "api_username": "",
            "api_credentials": "supplier-token",
            "api_config_json": valid_config,
            "is_active": "on",
        })
        self.assertTrue(form.is_valid(), form.errors)
        supplier = form.save()
        self.assertEqual(supplier.api_config, self.api_config)
        self.assertNotIn("supplier-token", supplier.api_credentials_encrypted)

        unsafe_config = json.loads(valid_config)
        unsafe_config["status"]["path"] = "https://other.example/orders/{{provider_reference}}"
        unsafe_form = SupplierForm(data={
            "name": "Unsafe supplier",
            "fulfillment_method": "api",
            "api_protocol": "rest",
            "api_base_url": "https://supplier.example/api",
            "api_credentials": "supplier-token",
            "api_config_json": json.dumps(unsafe_config),
            "is_active": "on",
        })
        self.assertFalse(unsafe_form.is_valid())
        self.assertIn("api_config_json", unsafe_form.errors)

    def test_supplier_form_maps_simple_choices_to_existing_integrations(self):
        form = SupplierForm(data={
            "name": "Manual supplier",
            "fulfillment_method": "manual",
            "api_protocol": "rest",
            "is_active": "on",
        })
        self.assertTrue(form.is_valid(), form.errors)
        manual_supplier = form.save()
        self.assertEqual(
            manual_supplier.integration_type,
            Supplier.IntegrationType.MANUAL,
        )

        for protocol, expected_type in (
            ("flashx", Supplier.IntegrationType.REST),
            ("dhru_fusion", Supplier.IntegrationType.DHRU_FUSION),
        ):
            api_form = SupplierForm(data={
                "name": f"{protocol} supplier",
                "fulfillment_method": "api",
                "api_protocol": protocol,
                "api_base_url": "https://supplier.example/api",
                "api_username": (
                    "supplier@example.com" if protocol == "dhru_fusion" else ""
                ),
                "api_credentials": "supplier-token",
                "is_active": "on",
            })
            self.assertTrue(api_form.is_valid(), api_form.errors)
            self.assertEqual(api_form.save().integration_type, expected_type)

    def test_changing_api_protocol_ignores_hidden_rest_configuration(self):
        form = SupplierForm(data={
            "name": self.supplier.name,
            "fulfillment_method": "api",
            "api_protocol": "dhru_fusion",
            "api_base_url": "https://supplier.example/distributor-api.html",
            "api_username": "supplier@example.com",
            "api_credentials": "new-supplier-token",
            "is_active": "on",
        }, instance=self.supplier)
        self.assertTrue(form.is_valid(), form.errors)
        supplier = form.save()
        self.assertEqual(
            supplier.integration_type,
            Supplier.IntegrationType.DHRU_FUSION,
        )
        self.assertEqual(supplier.api_config, {})

    def test_supplier_manager_renders_the_rest_configuration_example(self):
        admin = get_user_model().objects.create_superuser(
            username="rest-admin",
            email="rest-admin@example.com",
            password="test-password",
        )
        self.client.force_login(admin)

        response = self.client.get(reverse("supplier_manager"))

        self.assertContains(response, "Fulfillment method")
        self.assertContains(response, ">Manual</option>")
        self.assertContains(response, ">API</option>")
        self.assertContains(response, "API protocol")
        self.assertContains(response, "REST order configuration (JSON)")
        self.assertContains(response, "provider_reference")

    @patch("marketplace.order_services.record_platform_sale")
    @patch("marketplace.supplier_api.build_opener")
    def test_later_status_reply_is_saved_to_the_customers_history(
        self,
        build_opener,
        record_sale,
    ):
        def response_for(payload):
            response = MagicMock()
            response.__enter__.return_value = response
            response.getcode.return_value = 200
            response.read.return_value = json.dumps(payload).encode("utf-8")
            return response

        opener = build_opener.return_value
        opener.open.side_effect = [
            response_for({
                "data": {"id": "DIST-9001"},
            }),
            response_for({
                "order": {
                    "id": "DIST-9001",
                    "status": "replied",
                    "reply": (
                        "Login: rental-user | Password: rental-pass\n"
                        "Valid until: 2027-01-01T10:00:00+00:00 (UTC)"
                    ),
                },
            }),
        ]

        order, created = create_supplier_order(self.user, self.offer)
        self.assertTrue(created)
        self.assertEqual(order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(order.provider_reference, "DIST-9001")
        submit_request = opener.open.call_args_list[0].args[0]
        self.assertEqual(submit_request.get_method(), "POST")
        self.assertEqual(
            json.loads(submit_request.data.decode("utf-8")),
            {
                "service_id": "service-42",
                "email": "",
                "client_reference": order.transaction.reference,
            },
        )
        self.assertEqual(
            submit_request.get_header("X-api-key"),
            "private-api-token",
        )

        SupplierOrder.objects.filter(pk=order.pk).update(
            updated_at=timezone.now() - timedelta(minutes=1),
        )
        process_due_supplier_orders()

        order.refresh_from_db()
        order.transaction.refresh_from_db()
        self.assertEqual(order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(order.transaction.status, Transaction.Status.COMPLETED)
        self.assertEqual(order.provider_login_username, "rental-user")
        self.assertEqual(order.get_provider_login_password(), "rental-pass")
        self.assertNotIn("rental-pass", order.provider_login_password_encrypted)
        self.assertEqual(record_sale.call_count, 1)
        status_request = opener.open.call_args_list[1].args[0]
        self.assertEqual(
            status_request.full_url,
            "https://supplier.example/api/v1/orders/DIST-9001",
        )

        self.client.force_login(self.user)
        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "rental-user")
        self.assertContains(history, "rental-pass")


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
)
class DhruFusionActivationOrderTests(TestCase):
    def test_customer_receives_activation_login_after_successful_order(self):
        user = get_user_model().objects.create_user(
            username="activation-customer",
            email="customer@example.com",
            password="test-password",
        )
        wallet = Wallet.objects.get(user=user)
        wallet.balance = Decimal("25.00")
        wallet.save(update_fields=("balance", "updated_at"))
        supplier = Supplier.objects.create(
            name="PureUnlockerPro",
            integration_type=Supplier.IntegrationType.DHRU_FUSION,
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )
        offer = SupplierOffer.objects.create(
            supplier=supplier,
            name="PureUnlockerPro 3 Months activation",
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            duration="3 months",
            description="Account activation login is delivered after checkout.",
            service_id="2",
            price=Decimal("20.00"),
            is_active=True,
        )
        self.client.force_login(user)

        with (
            patch(
                "marketplace.order_services.place_dhru_fusion_order",
                return_value=SupplierOrderResult(
                    provider_reference="10045",
                    status="success",
                    message="Account activation completed.",
                    login_username="customer@example.com",
                    login_password="generated-activation-pass",
                ),
            ) as place_order,
            patch("marketplace.order_services.record_platform_sale"),
        ):
            response = self.client.post(
                reverse("buy_supplier_offer", args=(offer.pk,)),
                {
                    "customer_email": "customer@example.com",
                    "next": "/",
                },
            )

        self.assertRedirects(response, "/")
        place_order.assert_called_once_with(
            supplier,
            offer.service_id,
            "customer@example.com",
        )
        order = SupplierOrder.objects.get(offer=offer)
        self.assertEqual(order.transaction.transaction_type, Transaction.Type.ACTIVATION)
        self.assertEqual(order.status, SupplierOrder.Status.COMPLETED)
        self.assertEqual(
            order.get_provider_login_password(),
            "generated-activation-pass",
        )

        history = self.client.get(reverse("rental_history"))
        self.assertContains(history, "generated-activation-pass")

        other_user = get_user_model().objects.create_user(
            username="other-activation-customer",
            email="other@example.com",
            password="test-password",
        )
        self.client.force_login(other_user)
        other_history = self.client.get(reverse("rental_history"))
        self.assertNotContains(other_history, "generated-activation-pass")

    @patch("marketplace.order_services.place_dhru_fusion_order")
    def test_insufficient_dhru_credits_are_retried_without_refunding(
        self,
        place_order,
    ):
        user = get_user_model().objects.create_user(
            username="credit-retry-customer",
            email="customer@example.com",
            password="test-password",
        )
        wallet = Wallet.objects.get(user=user)
        supplier = Supplier.objects.create(
            name="PureUnlockerPro credit retry",
            integration_type=Supplier.IntegrationType.DHRU_FUSION,
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )
        offer = SupplierOffer.objects.create(
            supplier=supplier,
            name="PureUnlockerPro retry license",
            offer_type=SupplierOffer.OfferType.LICENSE,
            duration="3 months",
            description="License",
            service_id="2",
            price=Decimal("20.00"),
        )
        transaction = Transaction.objects.create(
            wallet=wallet,
            transaction_type=Transaction.Type.LICENSE,
            amount=Decimal("20.00"),
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-DHRU-RETRY",
            customer_email="customer@example.com",
        )
        order = SupplierOrder.objects.create(
            transaction=transaction,
            supplier=supplier,
            offer=offer,
            status=SupplierOrder.Status.SUBMITTING,
            scheduled_at=timezone.now(),
            submitted_at=timezone.now(),
        )
        place_order.side_effect = SupplierConnectionError(
            "Insufficient credits: balance is 0."
        )

        from marketplace.order_services import _process_claimed_supplier_order

        _process_claimed_supplier_order(order.pk)
        order.refresh_from_db()
        self.assertTrue(order.supplier_balance_insufficient)
        self.assertEqual(order.status, SupplierOrder.Status.PROCESSING)

        SupplierOrder.objects.filter(pk=order.pk).update(
            updated_at=timezone.now() - timedelta(seconds=6),
        )
        process_due_supplier_orders()

        self.assertEqual(place_order.call_count, 2)
        order.refresh_from_db()
        transaction.refresh_from_db()
        self.assertEqual(order.status, SupplierOrder.Status.PROCESSING)
        self.assertEqual(transaction.status, Transaction.Status.PENDING)
        self.assertFalse(
            Transaction.objects.filter(
                reference=f"REF-{transaction.reference}",
            ).exists(),
        )


class ManualSupplierCheckoutTests(TestCase):
    def test_manual_activations_and_credits_are_not_sent_to_flashx(self):
        user = get_user_model().objects.create_user(
            username="manual-customer",
            email="manual-customer@example.com",
            password="test-password",
        )
        wallet = Wallet.objects.get(user=user)
        wallet.balance = Decimal("50.00")
        wallet.save(update_fields=("balance", "updated_at"))
        supplier = Supplier.objects.create(
            name="Other supplier",
            integration_type=Supplier.IntegrationType.MANUAL,
        )
        self.client.force_login(user)

        with patch("marketplace.order_services.submit_supplier_order_now") as submit_order:
            for offer_type, name in (
                (SupplierOffer.OfferType.ACTIVATION, "Other activation"),
                (SupplierOffer.OfferType.CREDITS, "Other credits"),
            ):
                offer_form = SupplierOfferCreateForm(data={
                    "supplier": supplier.pk,
                    "name": name,
                    "offer_type": offer_type,
                    "duration": "1 month",
                    "description": name,
                    "service_id": "",
                    "price": "10.00",
                    "is_active": "on",
                })
                self.assertTrue(offer_form.is_valid(), offer_form.errors)
                offer = offer_form.save()
                response = self.client.post(
                    reverse("buy_supplier_offer", args=(offer.pk,)),
                    {
                        "customer_email": "service@example.com",
                        "next": "/",
                    },
                )

                self.assertRedirects(response, "/")
                order = SupplierOrder.objects.get(offer=offer)
                self.assertEqual(order.status, SupplierOrder.Status.PROCESSING)
                self.assertEqual(order.transaction.status, Transaction.Status.PENDING)
                self.assertIn("Awaiting manual fulfillment", order.status_message)
                self.assertEqual(offer.customer_delivery_label, "Manual processing")

        submit_order.assert_not_called()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, Decimal("30.00"))
