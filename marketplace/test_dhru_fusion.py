import base64
from io import BytesIO
import json
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qs
from urllib.error import HTTPError
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.test import SimpleTestCase, TestCase, override_settings

from marketplace.forms import SupplierForm, SupplierOfferCreateForm
from marketplace.models import Supplier, SupplierOffer
from marketplace.supplier_api import (
    SupplierConnectionError,
    _request_dhru_fusion,
    fetch_dhru_fusion_balance,
    place_dhru_fusion_order,
)


class DhruFusionApiTests(SimpleTestCase):
    @patch("marketplace.supplier_api.build_opener")
    @patch.object(Supplier, "get_api_credentials", return_value="test-api-key")
    def test_http_403_reports_configuration_guidance(
        self,
        get_credentials,
        build_opener,
    ):
        build_opener.return_value.open.side_effect = HTTPError(
            "https://pureunlockerpro.example/distributor-api.html",
            403,
            "Forbidden",
            {"Content-Type": "application/json"},
            BytesIO(
                b'{"cloudflare_error":true,"error_code":1010,'
                b'"error_name":"browser_signature_banned",'
                b'"ray_id":"test-ray-id"}'
            ),
        )
        supplier = Supplier(
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )

        with self.assertRaises(SupplierConnectionError) as error:
            _request_dhru_fusion(supplier, "accountinfo")
        self.assertIn("browser_signature_banned", str(error.exception))
        self.assertIn("test-ray-id", str(error.exception))
        self.assertIn("server-to-server", str(error.exception))
        self.assertNotIn("test-api-key", str(error.exception))

    @patch("marketplace.supplier_api.build_opener")
    @patch.object(Supplier, "get_api_credentials", return_value="test-api-key")
    def test_request_uses_dhru_form_authentication(
        self,
        get_credentials,
        build_opener,
    ):
        response = build_opener.return_value.open.return_value.__enter__.return_value
        response.getcode.return_value = 200
        response.read.return_value = b'{"SUCCESS":[{"MESSAGE":"Account Info"}]}'
        supplier = Supplier(
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )

        payload = _request_dhru_fusion(supplier, "accountinfo")

        request = build_opener.return_value.open.call_args.args[0]
        form = parse_qs(request.data.decode("utf-8"))
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(form["username"], ["reseller@example.com"])
        self.assertEqual(form["apiaccesskey"], ["test-api-key"])
        self.assertEqual(form["action"], ["accountinfo"])
        self.assertEqual(payload["SUCCESS"][0]["MESSAGE"], "Account Info")

    @patch("marketplace.supplier_api._request_dhru_fusion")
    def test_place_order_encodes_email_and_extracts_delivered_login(
        self,
        request_dhru,
    ):
        request_dhru.side_effect = [
            {"SUCCESS": [{"MESSAGE": "Order received", "REFERENCEID": 10045}]},
            {
                "SUCCESS": [{
                    "STATUS": 4,
                    "CODE": (
                        "Email: customer@example.com\n"
                        "Password: generated-pass\n"
                        "Expires: 2026-12-26 10:15 UTC"
                    ),
                }],
            },
        ]
        supplier = Supplier(
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )

        result = place_dhru_fusion_order(
            supplier,
            "2",
            "customer@example.com",
        )

        placed_parameters = request_dhru.call_args_list[0].args[2]
        custom_fields = json.loads(
            base64.b64decode(placed_parameters["customfield"]).decode("utf-8")
        )
        self.assertEqual(request_dhru.call_args_list[0].args[1], "placeimeiorder")
        self.assertEqual(placed_parameters["ID"], 2)
        self.assertEqual(custom_fields, {"Email": "customer@example.com"})
        self.assertEqual(request_dhru.call_args_list[1].args[1], "getimeiorder")
        self.assertEqual(result.status, "success")
        self.assertEqual(result.provider_reference, "10045")
        self.assertEqual(result.login_username, "customer@example.com")
        self.assertEqual(result.login_password, "generated-pass")
        self.assertEqual(
            result.login_expires_at,
            datetime(2026, 12, 26, 10, 15, tzinfo=timezone.utc),
        )
        self.assertNotIn("generated-pass", result.message)

    @patch("marketplace.supplier_api._request_dhru_fusion")
    def test_account_info_accepts_zero_credits(self, request_dhru):
        request_dhru.return_value = {
            "SUCCESS": [{"AccoutInfo": {"credit": 0, "currency": "USD"}}],
        }
        supplier = Supplier(api_username="reseller@example.com")

        balance = fetch_dhru_fusion_balance(supplier)

        self.assertEqual(balance, Decimal("0"))

    @patch("marketplace.supplier_api.build_opener")
    @patch.object(Supplier, "get_api_credentials", return_value="test-api-key")
    def test_http_200_error_response_is_reported(
        self,
        get_credentials,
        build_opener,
    ):
        response = build_opener.return_value.open.return_value.__enter__.return_value
        response.getcode.return_value = 200
        response.read.return_value = (
            b'{"ERROR":[{"MESSAGE":"Insufficient credits; token test-api-key"}]}'
        )
        supplier = Supplier(
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )

        with self.assertRaises(SupplierConnectionError) as error:
            _request_dhru_fusion(supplier, "accountinfo")
        self.assertIn("Insufficient credits", str(error.exception))
        self.assertNotIn("test-api-key", str(error.exception))


@override_settings(
    TOOL_CREDENTIALS_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
)
class DhruFusionConfigurationTests(TestCase):
    def test_supplier_form_saves_account_email_and_encrypted_key(self):
        form = SupplierForm(data={
            "name": "PureUnlockerPro",
            "fulfillment_method": "api",
            "api_protocol": "dhru_fusion",
            "api_base_url": (
                "https://pureunlockerpro.example/distributor-api.html"
            ),
            "api_username": "reseller@example.com",
            "api_credentials": "pup_live_test-key",
            "is_active": "on",
        })

        self.assertTrue(form.is_valid(), form.errors)
        supplier = form.save()

        self.assertEqual(supplier.api_username, "reseller@example.com")
        self.assertEqual(supplier.get_api_credentials(), "pup_live_test-key")
        self.assertNotIn(
            "pup_live_test-key",
            supplier.api_credentials_encrypted,
        )

    def test_dhru_fusion_offer_form_allows_activation_and_license_offers(self):
        supplier = Supplier.objects.create(
            name="PureUnlockerPro",
            integration_type=Supplier.IntegrationType.DHRU_FUSION,
            api_base_url="https://pureunlockerpro.example/distributor-api.html",
            api_username="reseller@example.com",
        )
        form_data = {
            "supplier": supplier.pk,
            "name": "PureUnlockerPro license",
            "offer_type": SupplierOffer.OfferType.LICENSE,
            "duration": "3 months",
            "description": "License offer",
            "service_id": "2",
            "price": "20.00",
            "is_active": "on",
        }

        license_form = SupplierOfferCreateForm(data=form_data)
        self.assertTrue(license_form.is_valid(), license_form.errors)

        form_data["offer_type"] = SupplierOffer.OfferType.ACTIVATION
        activation_form = SupplierOfferCreateForm(data=form_data)
        self.assertTrue(activation_form.is_valid(), activation_form.errors)
