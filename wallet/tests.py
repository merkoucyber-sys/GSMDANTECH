import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.contrib.messages import get_messages
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    ExchangeRate,
    ManualDepositClaim,
    Payment,
    PaymentInstructions,
    Transaction,
    Wallet,
)
from .forms import AddFundsForm
from .payments import (
    PaymentProviderError,
    PaymentSetupError,
    _create_payment,
    start_payment,
    verify_binance,
)
from .services import record_platform_sale
from marketplace.models import Supplier, SupplierOffer, SupplierOrder


class PlatformSaleAccountingTests(TestCase):
    def create_superuser(self, username, email):
        return get_user_model().objects.create_superuser(
            username=username,
            email=email,
            password="Zebra!Safe432",
        )

    @override_settings(PLATFORM_OWNER_EMAIL="")
    def test_single_superuser_receives_sales_without_explicit_configuration(self):
        owner = self.create_superuser("sales-owner", "sales-owner@example.com")

        sale = record_platform_sale(
            Decimal("12.50"),
            "Tool rental",
            "rental-123",
        )

        owner.wallet.refresh_from_db()
        self.assertEqual(owner.wallet.balance, Decimal("12.50"))
        self.assertEqual(sale.wallet_id, owner.wallet.pk)

    @override_settings(PLATFORM_OWNER_EMAIL="sales-owner@example.com")
    def test_configured_superuser_receives_sales_with_multiple_admins(self):
        owner = self.create_superuser("sales-owner", "sales-owner@example.com")
        self.create_superuser("other-admin", "other-admin@example.com")

        sale = record_platform_sale(
            Decimal("12.50"),
            "Tool rental",
            "rental-456",
        )

        self.assertEqual(sale.wallet_id, owner.wallet.pk)

    @override_settings(PLATFORM_OWNER_EMAIL="")
    def test_multiple_superusers_require_an_explicit_sales_recipient(self):
        self.create_superuser("sales-owner", "sales-owner@example.com")
        self.create_superuser("other-admin", "other-admin@example.com")

        with self.assertRaisesMessage(
            ImproperlyConfigured,
            "DANTECH_PLATFORM_OWNER_EMAIL",
        ):
            record_platform_sale(
                Decimal("12.50"),
                "Tool rental",
                "rental-789",
            )

    @override_settings(PLATFORM_OWNER_EMAIL="missing@example.com")
    def test_configured_sales_recipient_must_be_an_active_superuser(self):
        self.create_superuser("sales-owner", "sales-owner@example.com")

        with self.assertRaisesMessage(
            ImproperlyConfigured,
            "must match an active superuser",
        ):
            record_platform_sale(
                Decimal("12.50"),
                "Tool rental",
                "rental-999",
            )


class PaymentConfirmationTests(TestCase):
    def setUp(self):
        cache.delete("mpesa-c2b-urls-registered")
        self.user = get_user_model().objects.create_user(
            username="walletuser",
            email="wallet@example.com",
            password="Zebra!Safe432",
        )
        self.wallet = Wallet.objects.get_or_create(user=self.user)[0]
        self.payment = Payment.objects.create(
            wallet=self.wallet,
            reference="24f71eb4-6a95-45e0-8c3a-a9fb431e61c1",
            account_reference="DCH1234ABCD",
            provider=Payment.Provider.MPESA_PAYBILL,
            amount=Decimal("10.00"),
            charge_amount=Decimal("1300.00"),
            charge_currency="KES",
            exchange_rate=Decimal("130.000000"),
        )

    @override_settings(BINANCE_PAY_MERCHANT_API_ENABLED=False)
    def test_wallet_page_shows_manual_normal_binance_option(self):
        PaymentInstructions.objects.create(binance_pay_id="987654321")
        self.client.force_login(self.user)
        response = self.client.get(reverse("wallet"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'class="dashboard-shell tool-marketplace-shell customer-portal"',
        )
        self.assertContains(response, 'class="wallet-header-balance"')
        self.assertNotContains(response, 'class="balance-card"')
        self.assertContains(response, "Place an order")
        self.assertContains(response, "M-Pesa STK Push")
        self.assertContains(response, "payment-brand-mpesa_stk")
        self.assertContains(response, "Approve the secure prompt on your phone")
        self.assertContains(response, "M-Pesa Paybill")
        self.assertContains(response, "Visa / Card")
        self.assertContains(response, "Binance Pay")
        self.assertContains(response, "987654321")
        self.assertContains(response, "normal Binance account")
        self.assertNotContains(response, "Binance Pay checkout (Merchant API)")
        self.assertContains(response, "PayPal")
        self.assertContains(response, "Amount (USDT)")
        self.assertContains(response, "USDT")
        self.assertContains(response, 'id="payment-method-dialog"')
        self.assertContains(response, "Choose payment method")
        self.assertContains(response, 'data-copy-value="DCH1234ABCD"')
        Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.DEPOSIT,
            amount=Decimal("2.00"),
            description="Test deposit",
            reference="TXN-COPY-TEST",
        )
        response = self.client.get(reverse("wallet"))
        self.assertContains(response, 'data-copy-value="TXN-COPY-TEST"')
        self.assertEqual(
            response.content.decode().count('type="radio"'),
            len(AddFundsForm().fields["provider"].choices),
        )
        self.assertContains(response, "aria-disabled=\"true\"")
        self.assertContains(response, "data-mpesa-phone-field hidden")

    @override_settings(BINANCE_PAY_MERCHANT_API_ENABLED=True)
    @patch(
        "wallet.views.start_payment",
        side_effect=PaymentProviderError(
            "The payment provider rejected the request. Please try again."
        ),
    )
    def test_binance_checkout_rejection_explains_manual_transfer(self, start_payment):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("add_funds"),
            {
                "amount": "10.00",
                "provider": Payment.Provider.BINANCE_PAY,
            },
        )

        self.assertRedirects(
            response,
            reverse("wallet"),
            fetch_redirect_response=False,
        )
        wallet_response = self.client.get(reverse("wallet"))
        self.assertContains(
            wallet_response,
            "Automatic Binance Pay checkout requires Merchant API credentials.",
        )
        self.assertContains(
            wallet_response,
            "staff must verify and approve the transfer.",
        )

    @override_settings(BINANCE_PAY_MERCHANT_API_ENABLED=False)
    def test_normal_binance_account_cannot_start_merchant_checkout(self):
        with self.assertRaisesMessage(
            PaymentSetupError,
            "Use the manual Binance Pay transfer option",
        ):
            start_payment(
                self.wallet,
                Payment.Provider.BINANCE_PAY,
                Decimal("10.00"),
            )
        self.assertFalse(
            Payment.objects.filter(provider=Payment.Provider.BINANCE_PAY).exists()
        )

    def test_wallet_hides_exchange_rates_until_a_payment_method_is_selected(self):
        ExchangeRate.objects.create(
            currency=ExchangeRate.Currency.KES,
            units_per_usdt=Decimal("150.000000"),
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("wallet"))

        self.assertContains(response, "data-deposit-conversion hidden")
        self.assertNotContains(response, "Recharge rates")
        self.assertContains(response, 'data-currency="KES" data-rate="150.000000"')

    def test_admin_exchange_rate_is_used_for_paybill_charge_and_saved(self):
        ExchangeRate.objects.create(
            currency=ExchangeRate.Currency.KES,
            units_per_usdt=Decimal("155.000000"),
        )

        payment = _create_payment(
            self.wallet,
            Payment.Provider.MPESA_PAYBILL,
            Decimal("10.00"),
        )

        self.assertEqual(payment.charge_amount, Decimal("1550"))
        self.assertEqual(payment.exchange_rate, Decimal("155.000000"))

    @override_settings(
        PAYMENT_KES_PER_USDT="130",
        PAYMENT_PUBLIC_URL="https://dantech.example",
        MPESA_CALLBACK_TOKEN="callback-secret",
        MPESA_CONSUMER_KEY="consumer-key",
        MPESA_CONSUMER_SECRET="consumer-secret",
        MPESA_SHORTCODE="123456",
    )
    @patch(
        "wallet.payments._request_json",
        side_effect=[
            {"access_token": "oauth-token"},
            {"ResponseCode": "0", "ResponseDescription": "Success"},
        ],
    )
    def test_paybill_start_registers_callbacks_and_creates_pending_deposit(
        self,
        request_json,
    ):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("add_funds"),
            {
                "amount": "10.00",
                "provider": Payment.Provider.MPESA_PAYBILL,
            },
        )

        payment = Payment.objects.filter(
            provider=Payment.Provider.MPESA_PAYBILL
        ).exclude(pk=self.payment.pk).get()
        self.assertRedirects(
            response,
            f"{reverse('wallet')}?paybill={payment.reference}",
        )
        self.wallet.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.charge_amount, Decimal("1300"))
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        registration_payload = request_json.call_args_list[1].kwargs["data"]
        self.assertEqual(registration_payload["ResponseType"], "Cancelled")
        self.assertIn("validate", registration_payload["ValidationURL"])
        self.assertIn("callback-secret", registration_payload["ConfirmationURL"])

    @override_settings(MPESA_SHORTCODE="603123")
    def test_paybill_instruction_dialog_shows_business_and_account_numbers(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("wallet"),
            {"paybill": self.payment.reference},
        )

        self.assertContains(response, 'id="paybill-instructions-dialog"')
        self.assertContains(response, 'data-open-on-load')
        self.assertContains(response, "Business number")
        self.assertContains(response, 'data-copy-value="603123"')
        self.assertContains(response, "Account number")
        self.assertContains(response, 'data-copy-value="DCH1234ABCD"')
        self.assertContains(response, "KES 1300")

    @override_settings(
        PAYMENT_KES_PER_USDT="130",
        PAYMENT_PUBLIC_URL="https://dantech.example",
        MPESA_CALLBACK_TOKEN="callback-secret",
        MPESA_CONSUMER_KEY="consumer-key",
        MPESA_CONSUMER_SECRET="consumer-secret",
        MPESA_SHORTCODE="123456",
        MPESA_PASSKEY="test-passkey",
    )
    @patch(
        "wallet.payments._request_json",
        side_effect=[
            {"access_token": "oauth-token"},
            {
                "ResponseCode": "0",
                "CheckoutRequestID": "ws_CO_123",
                "MerchantRequestID": "merchant-123",
            },
        ],
    )
    def test_stk_push_starts_pending_and_does_not_credit_before_callback(
        self,
        request_json,
    ):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("add_funds"),
            {
                "amount": "10.00",
                "provider": Payment.Provider.MPESA_STK,
                "phone_number": "0712345678",
            },
        )

        payment = Payment.objects.get(provider=Payment.Provider.MPESA_STK)
        self.assertRedirects(
            response,
            reverse("payment_detail", args=(payment.reference,)),
        )
        checkout = self.client.get(
            reverse("payment_detail", args=(payment.reference,)),
        )
        self.assertContains(checkout, "M-Pesa STK Push")
        self.assertContains(checkout, "254712345678")
        self.assertContains(checkout, "KES 1300")
        self.wallet.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.charge_amount, Decimal("1300"))
        self.assertEqual(payment.phone_number, "254712345678")
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        self.assertEqual(request_json.call_count, 2)

    def test_stk_status_endpoint_reports_callback_status(self):
        payment = Payment.objects.create(
            wallet=self.wallet,
            reference="24f71eb4-6a95-45e0-8c3a-a9fb431e61c2",
            account_reference="STK1234ABCD",
            provider=Payment.Provider.MPESA_STK,
            amount=Decimal("10.00"),
            charge_amount=Decimal("1300.00"),
            charge_currency="KES",
            phone_number="254712345678",
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("payment_status", args=(payment.reference,)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": Payment.Status.PENDING})

    @override_settings(MPESA_CALLBACK_TOKEN="callback-secret", MPESA_SHORTCODE="123456")
    def test_paybill_callback_credits_once(self):
        callback_url = f"{reverse('mpesa_c2b_callback')}?token=callback-secret"
        payload = {
            "BusinessShortCode": "123456",
            "TransID": "QK123ABC",
            "TransAmount": "1300.00",
            "BillRefNumber": "DCH1234ABCD",
        }

        first_response = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        second_response = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.wallet.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))
        self.assertEqual(self.payment.status, Payment.Status.COMPLETED)


        self.assertEqual(
            Transaction.objects.filter(
                wallet=self.wallet,
                transaction_type=Transaction.Type.DEPOSIT,
            ).count(),
            1,
        )

    @override_settings(MPESA_CALLBACK_TOKEN="callback-secret", MPESA_SHORTCODE="123456")
    def test_paybill_callback_does_not_credit_invalid_token_or_amount(self):
        callback_url = reverse("mpesa_c2b_callback")
        payload = {
            "BusinessShortCode": "123456",
            "TransID": "QK123ABC",
            "TransAmount": "1299.00",
            "BillRefNumber": "DCH1234ABCD",
        }
        response = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

        response = self.client.post(
            f"{callback_url}?token=callback-secret",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.wallet.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        self.assertEqual(self.payment.status, Payment.Status.PENDING)
        self.assertEqual(self.wallet.transactions.count(), 0)

    @override_settings(MPESA_CALLBACK_TOKEN="callback-secret", MPESA_SHORTCODE="123456")
    def test_paybill_validation_accepts_only_matching_pending_reference(self):
        callback_url = f"{reverse('mpesa_c2b_validation')}?token=callback-secret"
        payload = {
            "BusinessShortCode": "123456",
            "TransAmount": "1300.00",
            "BillRefNumber": "DCH1234ABCD",
        }

        accepted = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(accepted.json()["ResultCode"], 0)

        payload["TransAmount"] = "1299.00"
        rejected = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(rejected.json()["ResultCode"], 1)

    @patch("wallet.payments._binance_request")
    def test_binance_credits_only_a_paid_order_with_matching_currency_and_amount(
        self,
        binance_request,
    ):
        self.payment.provider = Payment.Provider.BINANCE_PAY
        self.payment.provider_reference = self.payment.account_reference
        self.payment.charge_amount = Decimal("10.00")
        self.payment.charge_currency = "USDT"
        self.payment.save(update_fields=[
            "provider",
            "provider_reference",
            "charge_amount",
            "charge_currency",
        ])
        binance_request.return_value = {
            "merchantTradeNo": self.payment.account_reference,
            "status": "PAID",
            "currency": "USDT",
            "orderAmount": "10.00",
            "transactionId": "binance-transaction-1",
        }

        self.assertTrue(verify_binance(self.payment))
        self.wallet.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))
        self.assertEqual(self.payment.status, Payment.Status.COMPLETED)

    @override_settings(
        PAYMENT_PUBLIC_URL="https://dantech.example",
        BINANCE_PAY_CURRENCY="USDT",
        BINANCE_PAY_MERCHANT_API_ENABLED=True,
    )
    @patch("wallet.payments._binance_request")
    def test_binance_checkout_shows_owner_scoped_qr_and_auto_verifies(self, binance_request):
        def binance_response(endpoint, payload):
            if endpoint.endswith("/v3/order"):
                return {
                    "prepayId": "prepay-123",
                    "checkoutUrl": "https://pay.binance.com/en/checkout/test",
                    "qrcodeLink": "https://qr.binance.com/en/checkout/test.png",
                }
            return {
                "merchantTradeNo": payload["merchantTradeNo"],
                "status": "PAID",
                "currency": "USDT",
                "orderAmount": "12.50",
                "transactionId": "binance-transaction-qr",
            }

        binance_request.side_effect = binance_response
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("add_funds"),
            {
                "amount": "12.50",
                "provider": Payment.Provider.BINANCE_PAY,
            },
        )
        payment = Payment.objects.exclude(pk=self.payment.pk).get()
        detail_url = reverse("payment_detail", kwargs={"reference": payment.reference})
        if response["Location"] != detail_url:
            self.fail(
                f"Expected Binance checkout redirect to {detail_url}, got "
                f"{response['Location']}; messages: "
                f"{[str(message) for message in get_messages(response.wsgi_request)]}"
            )
        self.assertRedirects(response, detail_url)
        self.assertEqual(payment.amount, Decimal("12.50"))
        self.assertEqual(payment.charge_currency, "USDT")
        self.assertEqual(
            payment.qr_code_url,
            "https://qr.binance.com/en/checkout/test.png",
        )
        self.assertEqual(
            binance_request.call_args_list[0].args[1]["merchantTradeNo"],
            payment.account_reference,
        )
        checkout_page = self.client.get(detail_url)
        self.assertContains(checkout_page, "Scan this QR code")
        self.assertContains(
            checkout_page,
            f'src="{payment.qr_code_url}"',
        )
        self.assertContains(
            checkout_page,
            f'data-copy-value="{payment.account_reference}"',
        )
        self.assertContains(checkout_page, 'data-copy-value="prepay-123"')
        self.assertContains(
            self.client.get(detail_url),
            "You do not need to enter a separate payee note",
        )

        other_user = get_user_model().objects.create_user(
            username="otherwalletuser",
            email="other-wallet@example.com",
            password="Zebra!Safe432",
        )
        self.client.force_login(other_user)
        status_url = reverse("payment_status", kwargs={"reference": payment.reference})
        self.assertEqual(self.client.get(detail_url).status_code, 404)
        self.assertEqual(self.client.get(status_url).status_code, 404)

        self.client.force_login(self.user)
        status_response = self.client.get(status_url)
        self.assertEqual(status_response.json()["status"], Payment.Status.COMPLETED)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("12.50"))
        completed_page = self.client.get(detail_url)
        self.assertContains(completed_page, "12.50 USDT has been added to your wallet")
        self.assertContains(completed_page, "data-success-url")
        self.assertEqual(binance_request.call_count, 2)

    @patch("wallet.payments._paypal_request")
    def test_paypal_return_credits_only_a_completed_capture(self, paypal_request):
        self.payment.provider = Payment.Provider.PAYPAL
        self.payment.provider_reference = "paypal-order-1"
        self.payment.charge_amount = Decimal("10.00")
        self.payment.charge_currency = "USD"
        self.payment.save(update_fields=[
            "provider",
            "provider_reference",
            "charge_amount",
            "charge_currency",
        ])
        paypal_request.return_value = {
            "id": "paypal-order-1",
            "status": "COMPLETED",
            "purchase_units": [{
                "payments": {
                    "captures": [{
                        "id": "paypal-capture-1",
                        "status": "COMPLETED",
                        "amount": {"currency_code": "USD", "value": "10.00"},
                    }],
                },
            }],
        }
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("payment_return", args=[self.payment.reference]),
            {"token": "paypal-order-1"},
        )

        self.assertRedirects(response, reverse("wallet"))
        self.wallet.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))
        self.assertEqual(self.payment.status, Payment.Status.COMPLETED)

    @patch("wallet.payments._paypal_request")
    def test_paypal_pending_return_waits_for_confirmation_then_credits_wallet(
        self,
        paypal_request,
    ):
        self.payment.provider = Payment.Provider.PAYPAL
        self.payment.provider_reference = "paypal-order-pending"
        self.payment.charge_amount = Decimal("10.00")
        self.payment.charge_currency = "USD"
        self.payment.save(update_fields=[
            "provider",
            "provider_reference",
            "charge_amount",
            "charge_currency",
        ])
        paypal_request.side_effect = [
            {"id": "paypal-order-pending", "status": "APPROVED"},
            {
                "id": "paypal-order-pending",
                "status": "COMPLETED",
                "purchase_units": [{
                    "payments": {
                        "captures": [{
                            "id": "paypal-capture-pending",
                            "status": "COMPLETED",
                            "amount": {"currency_code": "USD", "value": "10.00"},
                        }],
                    },
                }],
            },
        ]
        self.client.force_login(self.user)
        detail_url = reverse(
            "payment_detail",
            kwargs={"reference": self.payment.reference},
        )

        response = self.client.get(
            reverse("payment_return", args=[self.payment.reference]),
            {"token": "paypal-order-pending"},
        )

        self.assertRedirects(response, detail_url)
        waiting_page = self.client.get(detail_url)
        self.assertContains(waiting_page, "PayPal is confirming your payment")
        self.assertContains(waiting_page, "data-payment-status")
        status_response = self.client.get(
            reverse("payment_status", kwargs={"reference": self.payment.reference}),
        )
        self.assertEqual(status_response.json()["status"], Payment.Status.COMPLETED)
        self.wallet.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))
        self.assertEqual(self.payment.status, Payment.Status.COMPLETED)
        self.assertContains(self.client.get(detail_url), "Payment received")

    @override_settings(
        FLUTTERWAVE_SECRET_KEY="test-secret",
        FLUTTERWAVE_WEBHOOK_SECRET="webhook-secret",
    )
    @patch("wallet.payments._request_json")
    def test_flutterwave_webhook_requires_signature_and_verified_exact_payment(
        self,
        request_json,
    ):
        self.payment.provider = Payment.Provider.FLUTTERWAVE_CARD
        self.payment.save(update_fields=["provider"])
        request_json.return_value = {
            "status": "success",
            "data": {
                "status": "successful",
                "tx_ref": self.payment.reference,
                "currency": "KES",
                "amount": "1300.00",
                "id": 55501,
            },
        }
        callback_url = reverse("flutterwave_webhook")
        payload = {
            "event": "charge.completed",
            "data": {
                "status": "successful",
                "tx_ref": self.payment.reference,
                "id": 55501,
            },
        }

        rejected = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_VERIF_HASH="wrong",
        )
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(request_json.call_count, 0)

        response = self.client.post(
            callback_url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_VERIF_HASH="webhook-secret",
        )

        self.assertEqual(response.status_code, 200)
        self.wallet.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("10.00"))
        self.assertEqual(self.payment.status, Payment.Status.COMPLETED)


class ManualDepositClaimTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username="manualcustomer",
            email="manualcustomer@example.com",
            password="Zebra!Safe432",
        )
        self.staff = User.objects.create_user(
            username="paymentstaff",
            email="paymentstaff@example.com",
            password="Zebra!Safe433",
            is_staff=True,
        )
        self.wallet = Wallet.objects.get_or_create(user=self.user)[0]
        self.instructions = PaymentInstructions.objects.create(
            bank_name="Example Bank",
            bank_account_name="Example Trading",
            bank_account_number="123456789",
            mpesa_paybill_number="123456",
            paypal_email="payments@example.com",
            binance_pay_id="987654321",
        )

    def test_staff_header_shows_incoming_supplier_orders_and_topups(self):
        claim = ManualDepositClaim.objects.create(
            wallet=self.wallet,
            method=ManualDepositClaim.Method.MPESA,
            amount=Decimal("25.00"),
            transaction_reference="MPESA-HEADER-001",
        )
        supplier = Supplier.objects.create(
            name="Header supplier",
            integration_type=Supplier.IntegrationType.REST,
        )
        offer = SupplierOffer.objects.create(
            supplier=supplier,
            name="Header activation",
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            duration="1 year",
            description="Header activation test",
            service_id="900001",
            price=Decimal("5.00"),
        )
        supplier_transaction = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.ACTIVATION,
            amount=Decimal("5.00"),
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-HEADER-001",
            customer_email=self.user.email,
        )
        SupplierOrder.objects.create(
            transaction=supplier_transaction,
            supplier=supplier,
            offer=offer,
            status=SupplierOrder.Status.PROCESSING,
            scheduled_at=timezone.now(),
            status_message=(
                SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX
                + " insufficient balance"
            ),
        )
        queued_transaction = Transaction.objects.create(
            wallet=self.wallet,
            transaction_type=Transaction.Type.ACTIVATION,
            amount=Decimal("5.00"),
            status=Transaction.Status.PENDING,
            description=offer.name,
            reference="SUP-HEADER-002",
            customer_email=self.user.email,
        )
        SupplierOrder.objects.create(
            transaction=queued_transaction,
            supplier=supplier,
            offer=offer,
            status=SupplierOrder.Status.QUEUED,
            scheduled_at=timezone.now(),
            status_message=(
                SupplierOrder.SUPPLIER_BALANCE_INSUFFICIENT_PREFIX
                + " Automatic retry queued."
            ),
        )

        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin_dashboard"))
        self.assertContains(response, "Incoming orders")
        self.assertContains(response, "Insufficient supplier funds")
        self.assertContains(response, "Top-up requests")
        self.assertContains(response, "admin-header-notices")
        self.assertEqual(response.context["admin_insufficient_order_count"], 2)

        self.client.force_login(self.user)
        customer_response = self.client.get(reverse("dashboard"))
        self.assertNotContains(customer_response, "admin-header-notices")


    def test_staff_can_configure_details_displayed_on_customer_wallet(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("payment_instructions_manager"),
            {
                "bank_name": "Updated Bank",
                "bank_account_name": "Updated Account",
                "bank_account_number": "987654321",
                "bank_instructions": "Use your username as the transfer note.",
                "mpesa_paybill_number": "654321",
                "mpesa_till_number": "",
                "mpesa_instructions": "",
                "paypal_email": "wallet@example.com",
                "paypal_instructions": "",
                "binance_pay_id": "1122334455",
                "binance_instructions": "Pay USDT using Binance Pay.",
            },
        )

        self.assertRedirects(response, reverse("payment_instructions_manager"))
        self.instructions.refresh_from_db()
        self.assertEqual(self.instructions.binance_pay_id, "1122334455")
        self.client.force_login(self.user)
        wallet_response = self.client.get(reverse("wallet"))
        self.assertContains(wallet_response, "987654321")
        self.assertContains(wallet_response, "654321")
        self.assertContains(wallet_response, "wallet@example.com")
        self.assertContains(wallet_response, "1122334455")

    def test_manual_claim_stays_pending_until_staff_approves_and_credits_once(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("submit_manual_deposit_claim"),
            {
                "method": ManualDepositClaim.Method.BINANCE_PAY,
                "amount": "25.00",
                "transaction_reference": "BINANCE-TRANSFER-001",
            },
        )

        self.assertRedirects(response, reverse("wallet"))
        claim = ManualDepositClaim.objects.get()
        self.wallet.refresh_from_db()
        self.assertEqual(claim.status, ManualDepositClaim.Status.PENDING)
        self.assertEqual(self.wallet.balance, Decimal("0.00"))

        self.client.force_login(self.staff)
        review_url = reverse("review_manual_deposit", args=[claim.reference])
        approved = self.client.post(review_url, {"action": "approve"})
        self.assertRedirects(approved, reverse("manual_deposit_manager"))
        claim.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(claim.status, ManualDepositClaim.Status.APPROVED)
        self.assertEqual(claim.reviewed_by, self.staff)
        self.assertEqual(self.wallet.balance, Decimal("25.00"))
        self.assertEqual(
            Transaction.objects.filter(
                reference=f"MANUAL-{claim.reference.hex}",
                transaction_type=Transaction.Type.DEPOSIT,
            ).count(),
            1,
        )

        self.client.post(review_url, {"action": "approve"})
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("25.00"))
        self.assertEqual(
            Transaction.objects.filter(reference=f"MANUAL-{claim.reference.hex}").count(),
            1,
        )

    def test_rejected_claim_does_not_credit_wallet_and_duplicate_transfer_is_blocked(self):
        claim = ManualDepositClaim.objects.create(
            wallet=self.wallet,
            method=ManualDepositClaim.Method.MPESA,
            amount=Decimal("10.00"),
            transaction_reference="MPESA123",
        )
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse("review_manual_deposit", args=[claim.reference]),
            {"action": "reject", "review_note": "Could not verify transfer."},
        )

        self.assertRedirects(response, reverse("manual_deposit_manager"))
        claim.refresh_from_db()
        self.wallet.refresh_from_db()
        self.assertEqual(claim.status, ManualDepositClaim.Status.REJECTED)
        self.assertEqual(claim.review_note, "Could not verify transfer.")
        self.assertEqual(self.wallet.balance, Decimal("0.00"))

        self.client.force_login(self.user)
        duplicate = self.client.post(
            reverse("submit_manual_deposit_claim"),
            {
                "method": ManualDepositClaim.Method.MPESA,
                "amount": "10.00",
                "transaction_reference": "MPESA123",
            },
        )
        self.assertRedirects(duplicate, reverse("wallet"))
        self.assertEqual(ManualDepositClaim.objects.count(), 1)

    def test_regular_customer_cannot_open_admin_payment_pages(self):
        self.client.force_login(self.user)

        self.assertEqual(
            self.client.get(reverse("payment_instructions_manager")).status_code,
            302,
        )
        self.assertEqual(
            self.client.get(reverse("manual_deposit_manager")).status_code,
            302,
        )
