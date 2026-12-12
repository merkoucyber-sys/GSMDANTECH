import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.contrib.messages import get_messages
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import ExchangeRate, Payment, Transaction, Wallet
from .payments import _create_payment, verify_binance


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

    def test_wallet_page_shows_integrated_payment_options(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("wallet"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="dashboard-shell tool-marketplace-shell"')
        self.assertContains(response, 'class="wallet-header-balance"')
        self.assertNotContains(response, 'class="balance-card"')
        self.assertContains(response, "Place an order")
        self.assertContains(response, "M-Pesa STK Push")
        self.assertContains(response, "M-Pesa Paybill")
        self.assertContains(response, "Visa / Card")
        self.assertContains(response, "Binance Pay")
        self.assertContains(response, "PayPal")
        self.assertContains(response, "Amount (USDT)")
        self.assertContains(response, "USDT")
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
            len(Payment.Provider.choices),
        )
        self.assertContains(response, "aria-disabled=\"true\"")
        self.assertContains(response, "data-mpesa-phone-field hidden")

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

        self.assertRedirects(response, reverse("wallet"))
        payment = Payment.objects.filter(
            provider=Payment.Provider.MPESA_PAYBILL
        ).exclude(pk=self.payment.pk).get()
        self.wallet.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.charge_amount, Decimal("1300"))
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        registration_payload = request_json.call_args_list[1].kwargs["data"]
        self.assertEqual(registration_payload["ResponseType"], "Cancelled")
        self.assertIn("validate", registration_payload["ValidationURL"])
        self.assertIn("callback-secret", registration_payload["ConfirmationURL"])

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

        self.assertRedirects(response, reverse("wallet"))
        payment = Payment.objects.get(provider=Payment.Provider.MPESA_STK)
        self.wallet.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertEqual(payment.charge_amount, Decimal("1300"))
        self.assertEqual(payment.phone_number, "254712345678")
        self.assertEqual(self.wallet.balance, Decimal("0.00"))
        self.assertEqual(request_json.call_count, 2)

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
    )
    @patch("wallet.payments._binance_request")
    def test_binance_checkout_shows_owner_scoped_qr_and_auto_verifies(self, binance_request):
        def binance_response(endpoint, payload):
            if endpoint.endswith("/v3/order"):
                return {
                    "prepayId": "prepay-123",
                    "checkoutUrl": "https://pay.binance.com/en/checkout/test",
                    "qrCodeLink": "https://qr.binance.com/en/checkout/test.png",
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
