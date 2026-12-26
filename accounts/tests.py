from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from marketplace.models import Supplier, SupplierOffer, ToolProduct


class AuthenticationPagesTests(TestCase):
    def test_homepage_displays_manual_supplier_activation_offers(self):
        supplier = Supplier.objects.create(
            name="Manual activation supplier",
            integration_type=Supplier.IntegrationType.MANUAL,
        )
        SupplierOffer.objects.create(
            supplier=supplier,
            name="Manual 3-month activation",
            offer_type=SupplierOffer.OfferType.ACTIVATION,
            duration="3 months",
            description="Activation managed manually",
            price=Decimal("10.00"),
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, "Manual 3-month activation")
        self.assertContains(response, "home-order-offer-activations-")

    def test_homepage_displays_server_service_tools_in_activations(self):
        ToolProduct.objects.create(
            name="Server Activation Tool",
            category="Server Services",
            description="Activation service",
            rental_price_per_day=Decimal("2.00"),
            credit_price=Decimal("1.00"),
            is_rentable=False,
            supports_credits=False,
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, "Server Activation Tool")
        self.assertContains(
            response,
            'data-home-categories="activations ',
        )

    def test_landing_page_is_root(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "home.html")
        self.assertContains(response, "BEST SELLING")
        self.assertContains(response, "ACTIVATIONS &amp; CREDITS")
        self.assertContains(response, "RECENT ADDED")
        self.assertContains(response, "OUR SUPPLIERS")
        self.assertContains(response, "USDT")

    def test_homepage_has_category_selection_and_search(self):
        response = self.client.get(reverse("home"))

        self.assertContains(response, 'id="home-tool-type"')
        self.assertContains(response, '<option value="rentals">Tool rentals</option>')
        self.assertContains(response, '<option value="activations">Activations</option>')
        self.assertContains(response, '<option value="credits">Credits</option>')
        self.assertContains(response, 'id="home-tool-search"')
        self.assertContains(response, ">Search</button>")

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('dashboard')}")

    def test_service_navigation_stays_on_homepage_sections(self):
        response = self.client.get(reverse("home"))

        self.assertContains(response, 'href="#activations"')
        self.assertContains(response, 'href="#rentals"')
        self.assertContains(response, 'id="activations"')
        self.assertContains(response, 'id="rentals"')
        self.assertNotContains(response, 'href="/tools/?service=')

    def test_staff_can_open_the_customer_homepage(self):
        staff = get_user_model().objects.create_user(
            username="staff-home",
            email="staff-home@example.com",
            password="Zebra!Safe432",
            is_staff=True,
        )
        self.client.force_login(staff)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "home.html")

    def test_auth_pages_include_theme_toggle_and_centered_login(self):
        login_response = self.client.get(reverse("login"))
        register_response = self.client.get(reverse("register"))

        self.assertContains(login_response, "data-auth-theme-toggle")
        self.assertContains(login_response, "auth-centered-layout")
        self.assertContains(register_response, "data-auth-theme-toggle")

    def test_django_admin_site_is_disabled(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 404)

    def test_legacy_tool_account_admin_url_redirects_to_html_manager(self):
        response = self.client.get("/admin/marketplace/toolaccessaccount/")
        self.assertRedirects(
            response,
            reverse("tool_account_manager"),
            status_code=301,
            fetch_redirect_response=False,
        )

    def test_tool_account_page_redirects_to_site_login(self):
        manager_url = reverse("tool_account_manager")
        response = self.client.get(manager_url)
        self.assertRedirects(response, f"{reverse('login')}?next={manager_url}")

    def test_registration_logs_in_user(self):
        response = self.client.post(
            reverse("register"),
            {
                "first_name": "Amina",
                "last_name": "Yusuf",
                "email": "amina@example.com",
                "phone_number": "",
                "password1": "Zebra!Safe432",
                "password2": "Zebra!Safe432",
            },
        )
        self.assertRedirects(response, reverse("dashboard"))
        user = get_user_model().objects.get(email="amina@example.com")
        self.assertEqual(user.username, "amina")

    def test_registration_creates_reseller_with_password_and_logs_them_in(self):
        response = self.client.post(
            reverse("register"),
            {
                "first_name": "Reseller",
                "last_name": "User",
                "email": "reseller@example.com",
                "phone_number": "",
                "role": get_user_model().Role.RESELLER,
                "password1": "Zebra!Safe432",
                "password2": "Zebra!Safe432",
            },
        )

        self.assertRedirects(response, reverse("dashboard"))
        user = get_user_model().objects.get(email="reseller@example.com")
        self.assertEqual(user.role, get_user_model().Role.RESELLER)
        self.assertTrue(user.check_password("Zebra!Safe432"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.assertContains(self.client.get(reverse("dashboard")), "Reseller")

    def test_registration_ignores_submitted_role_and_creates_reseller(self):
        response = self.client.post(
            reverse("register"),
            {
                "first_name": "Invalid",
                "last_name": "Role",
                "email": "invalid-role@example.com",
                "phone_number": "",
                "role": get_user_model().Role.ADMIN,
                "password1": "Zebra!Safe432",
                "password2": "Zebra!Safe432",
            },
        )

        self.assertRedirects(response, reverse("dashboard"))
        user = get_user_model().objects.get(email="invalid-role@example.com")
        self.assertEqual(user.role, get_user_model().Role.RESELLER)

    def test_registration_returns_to_requested_tool_catalog(self):
        response = self.client.post(
            reverse("register"),
            {
                "first_name": "Amina",
                "last_name": "Yusuf",
                "email": "amina-tools@example.com",
                "phone_number": "",
                "password1": "Zebra!Safe432",
                "password2": "Zebra!Safe432",
                "next": reverse("tool_catalog"),
            },
        )

        self.assertRedirects(response, reverse("tool_catalog"))

    def test_registration_returns_to_tools_library(self):
        response = self.client.post(
            reverse("register"),
            {
                "first_name": "Amina",
                "last_name": "Yusuf",
                "email": "amina-library@example.com",
                "phone_number": "",
                "password1": "Zebra!Safe432",
                "password2": "Zebra!Safe432",
                "next": reverse("tool_library"),
            },
        )

        self.assertRedirects(response, reverse("tool_library"))

    def test_login_registration_link_preserves_tools_library_destination(self):
        response = self.client.get(
            f"{reverse('login')}?next={reverse('tool_library')}",
        )

        self.assertContains(
            response,
            f'{reverse("register")}?next={reverse("tool_library")}',
        )

    def test_login_redirects_to_dashboard(self):
        user = get_user_model().objects.create_user(
            username="amina",
            email="amina@example.com",
            password="Zebra!Safe432",
        )
        response = self.client.post(
            reverse("login"),
            {"username": "amina", "password": "Zebra!Safe432"},
        )
        self.assertRedirects(response, reverse("dashboard"))

    def test_login_accepts_email_for_reseller_account(self):
        get_user_model().objects.create_user(
            username="reseller",
            email="reseller@example.com",
            password="Zebra!Safe432",
            role=get_user_model().Role.RESELLER,
        )

        response = self.client.post(
            reverse("login"),
            {"username": "RESELLER@example.com", "password": "Zebra!Safe432"},
        )

        self.assertRedirects(response, reverse("dashboard"))

    def test_client_cannot_open_admin_panel(self):
        user = get_user_model().objects.create_user(
            username="client",
            email="client@example.com",
            password="Zebra!Safe432",
            role=get_user_model().Role.CLIENT,
        )
        self.client.force_login(user)
        response = self.client.get(reverse("admin_dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_staff_can_open_admin_panel(self):
        staff = get_user_model().objects.create_user(
            username="staff",
            email="staff@example.com",
            password="Zebra!Safe432",
            role=get_user_model().Role.STAFF,
            is_staff=True,
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("admin_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "accounts/admin_dashboard.html")
        self.assertContains(response, "Add tool / offer")
        self.assertContains(response, "Supplier orders")
        self.assertContains(response, "Review top-ups")
        self.assertContains(response, "Tool account pool")

    def test_registered_user_defaults_to_reseller_without_a_role_choice(self):
        response = self.client.get(reverse("register"))
        self.assertNotContains(response, "Account type")

        response = self.client.post(
            reverse("register"),
            {
                "first_name": "Client",
                "last_name": "User",
                "email": "client2@example.com",
                "phone_number": "",
                "password1": "Zebra!Safe432",
                "password2": "Zebra!Safe432",
            },
        )
        self.assertRedirects(response, reverse("dashboard"))
        user = get_user_model().objects.get(email="client2@example.com")
        self.assertEqual(user.role, get_user_model().Role.RESELLER)

    def test_registration_creates_wallet(self):
        user = get_user_model().objects.create_user(
            username="walletuser",
            email="wallet@example.com",
            password="Zebra!Safe432",
        )
        self.assertTrue(hasattr(user, "wallet"))
        self.assertEqual(user.wallet.balance, 0)

    def test_add_funds_does_not_credit_without_a_payment_method(self):
        user = get_user_model().objects.create_user(
            username="funds",
            email="funds@example.com",
            password="Zebra!Safe432",
        )
        self.client.force_login(user)
        response = self.client.post(reverse("add_funds"), {"amount": "125.50"})
        self.assertRedirects(response, reverse("wallet"))
        user.wallet.refresh_from_db()
        self.assertEqual(str(user.wallet.balance), "0.00")
        self.assertEqual(user.wallet.transactions.count(), 0)
