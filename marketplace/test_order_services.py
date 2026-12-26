from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from marketplace.forms import SupplierOfferCreateForm
from marketplace.models import Supplier, SupplierOffer, SupplierOrder
from marketplace.order_services import process_due_supplier_orders
from marketplace.supplier_api import FlashXOrderResult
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
        place_order.return_value = FlashXOrderResult(
            provider_reference="FLASHX-123",
            status="success",
            message="Order completed",
            rental_username="rental-user",
            rental_password="rental-pass-01",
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
        self.assertEqual(result.rental_username, "rental-user")
        self.assertEqual(result.rental_password, "rental-pass-01")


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

        with patch("marketplace.views.submit_supplier_order_now") as submit_order:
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
