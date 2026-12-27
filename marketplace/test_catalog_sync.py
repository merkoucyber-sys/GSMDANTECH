from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from marketplace.catalog_sync import sync_flashx_catalog, sync_supplier_catalog
from marketplace.models import Supplier, SupplierOffer


class FlashXCatalogSyncTests(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(
            name="FlashX catalog",
            integration_type=Supplier.IntegrationType.REST,
            api_base_url="https://flashx.example",
        )

    @patch("marketplace.catalog_sync.fetch_flashx_catalog")
    def test_sync_imports_supported_services_and_reports_unsupported_types(
        self,
        fetch_catalog,
    ):
        fetch_catalog.return_value = {
            "success": True,
            "response": {
                "service_list": [
                    {
                        "Service ID": "activation-1",
                        "Type": "Activation",
                        "Service Name": "Activation",
                        "Duration": "1 year",
                    },
                    {
                        "Service ID": "samsung-guard-1",
                        "Type": "samsung_guard",
                        "Service Name": "Samsung Guard code",
                    },
                    {
                        "Service ID": "incomplete-credit-1",
                        "Type": "credits",
                        "Service Name": "Incomplete credit",
                    },
                ],
            },
        }

        created, updated, skipped_types = sync_flashx_catalog(self.supplier)

        self.assertEqual((created, updated), (1, 0))
        self.assertEqual(
            skipped_types,
            (
                "Samsung Guard code: unsupported service type 'samsung_guard'",
                "Incomplete credit: A supported FlashX catalog service is missing its duration.",
            ),
        )
        offer = SupplierOffer.objects.get(service_id="activation-1")
        self.assertFalse(offer.is_active)

    @patch("marketplace.catalog_sync.fetch_flashx_catalog")
    def test_sync_reports_unsupported_only_catalog_without_failing(
        self,
        fetch_catalog,
    ):
        fetch_catalog.return_value = {
            "services": [
                {
                    "id": "samsung-guard-1",
                    "type": "samsung_guard",
                    "name": "Samsung Guard code",
                },
            ],
        }

        result = sync_flashx_catalog(self.supplier)

        self.assertEqual(
            result,
            (0, 0, ("Samsung Guard code: unsupported service type 'samsung_guard'",)),
        )
        self.assertFalse(
            SupplierOffer.objects.filter(supplier=self.supplier).exists(),
        )

    @patch("marketplace.catalog_sync.fetch_flashx_catalog")
    def test_sync_imports_flashx_category_lists_and_rental_periods(
        self,
        fetch_catalog,
    ):
        fetch_catalog.return_value = {
            "rentals": [
                {
                    "id": 101,
                    "name": "Tool rental",
                    "duration": 30,
                    "period": "days",
                },
            ],
            "activations": [
                {
                    "id": 201,
                    "name": "Device activation",
                    "duration": "1 year",
                },
            ],
        }

        created, updated, skipped = sync_flashx_catalog(self.supplier)

        self.assertEqual((created, updated, skipped), (2, 0, ()))
        rental = SupplierOffer.objects.get(supplier=self.supplier, service_id="101")
        activation = SupplierOffer.objects.get(
            supplier=self.supplier,
            service_id="201",
        )
        self.assertEqual(rental.offer_type, SupplierOffer.OfferType.RENTAL)
        self.assertEqual(rental.duration, "30 days")
        self.assertEqual(activation.offer_type, SupplierOffer.OfferType.ACTIVATION)
        self.assertEqual(activation.duration, "1 year")

    @patch("marketplace.catalog_sync.fetch_dhru_fusion_catalog")
    def test_dhru_fusion_catalog_imports_server_activation_plans(
        self,
        fetch_catalog,
    ):
        self.supplier.integration_type = Supplier.IntegrationType.DHRU_FUSION
        self.supplier.save(update_fields=("integration_type",))
        fetch_catalog.return_value = {
            "SUCCESS": [
                {
                    "LIST": {
                        "PURE UNLOCKER PRO Licenses": {
                            "GROUPTYPE": "SERVER",
                            "SERVICES": {
                                "1": {
                                    "SERVICEID": 1,
                                    "SERVICETYPE": "SERVER",
                                    "SERVICENAME": "PURE UNLOCKER PRO 12 Hours",
                                    "CREDIT": 2,
                                },
                                "2": {
                                    "SERVICEID": 2,
                                    "SERVICETYPE": "SERVER",
                                    "SERVICENAME": "PURE UNLOCKER PRO 3 Months",
                                    "CREDIT": 18,
                                },
                            },
                        },
                    },
                },
            ],
        }

        created, updated, skipped = sync_supplier_catalog(self.supplier)

        self.assertEqual((created, updated, skipped), (2, 0, ()))
        offer = SupplierOffer.objects.get(supplier=self.supplier, service_id="2")
        self.assertEqual(offer.offer_type, SupplierOffer.OfferType.ACTIVATION)
        self.assertEqual(offer.duration, "3 months")
        self.assertTrue(offer.requires_registered_email)
        self.assertFalse(offer.is_active)
        short_offer = SupplierOffer.objects.get(
            supplier=self.supplier,
            service_id="1",
        )
        self.assertEqual(short_offer.offer_type, SupplierOffer.OfferType.ACTIVATION)
        self.assertEqual(short_offer.duration, "12 hours")

    @patch("marketplace.views.sync_supplier_catalog_data")
    def test_admin_sees_details_for_skipped_catalog_services(self, sync_catalog):
        sync_catalog.return_value = (
            0,
            0,
            ("Samsung Guard code: unsupported service type 'samsung_guard'",),
        )
        admin = get_user_model().objects.create_user(
            username="catalog-admin",
            email="catalog-admin@example.com",
            password="test-password",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(admin)

        response = self.client.post(
            reverse("sync_supplier_catalog", args=(self.supplier.pk,)),
            follow=True,
        )

        self.assertContains(response, "Samsung Guard code")
        self.assertContains(response, "unsupported service type")
