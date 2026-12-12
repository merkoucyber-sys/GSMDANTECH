from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from marketplace.models import ToolProduct


class AuthenticationPagesTests(TestCase):
    def test_landing_page_is_root(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "home.html")
        self.assertContains(response, "Tools available to rent")
        self.assertContains(response, "PHONE REPAIR SERVICES")
        self.assertContains(response, "Create reseller account")
        self.assertNotContains(response, "Trusted by innovative teams")
        self.assertContains(response, "AMT Tool")
        self.assertContains(response, "0.50 USDT")
        self.assertContains(response, "Activation offers")
        self.assertContains(response, "FlashXPro Tool - 3-month activation")
        self.assertContains(
            response,
            'href="/tools/?service=activations">View activation',
        )
        self.assertNotContains(response, "Remote service rentals")
        self.assertNotContains(response, "FlashXPro Tool - 24-hour rental")
        self.assertContains(response, 'href="mailto:ifo@gsmdantech.com"')
        self.assertContains(response, 'href="https://t.me/DANTECH2"')
        self.assertContains(response, "@DANTECH2")
        self.assertContains(response, 'href="https://wa.me/254700269517"')

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('dashboard')}")

    def test_server_service_products_are_shown_with_activations_not_rentals(self):
        tool = ToolProduct.objects.create(
            name="Home Server Service",
            category="Server Services",
            description="Service activation",
            rental_price_per_day=Decimal("3.00"),
            credit_price=Decimal("2.00"),
            is_rentable=True,
            supports_credits=True,
        )

        response = self.client.get(reverse("home"))

        self.assertContains(response, "Home Server Service")
        self.assertIn(
            tool,
            response.context["server_service_tools"],
        )
        self.assertTrue(all(
            item.id != tool.id
            for group in response.context["tool_categories"]
            for item in group["tools"]
        ))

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

    def test_registration_does_not_allow_privileged_role_selection(self):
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

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            get_user_model().objects.filter(email="invalid-role@example.com").exists()
        )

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

    def test_registered_user_defaults_to_client(self):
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
        self.assertEqual(user.role, get_user_model().Role.CLIENT)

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
