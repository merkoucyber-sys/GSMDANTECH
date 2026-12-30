import json
import re

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils.text import slugify
from urllib.parse import urlparse

from .models import (
    ResellerAPISettings,
    Supplier,
    SupplierOffer,
    ToolAccessAccount,
    ToolProduct,
)

User = get_user_model()


class ResellerAPISettingsForm(forms.ModelForm):
    class Meta:
        model = ResellerAPISettings
        fields = ("public_site_url", "is_enabled")
        labels = {
            "public_site_url": "Public site base URL",
            "is_enabled": "Enable reseller API",
        }
        help_texts = {
            "public_site_url": (
                "HTTPS origin only, for example https://gsmdantech.up.railway.app. "
                "The /api/v1/ path is added automatically."
            ),
        }
        widgets = {
            "public_site_url": forms.URLInput(
                attrs={"placeholder": "https://gsmdantech.up.railway.app"},
            ),
        }

    def clean_public_site_url(self):
        value = self.cleaned_data["public_site_url"].strip()
        parsed = urlparse(value)
        if (
            parsed.scheme.lower() != "https"
            or not parsed.netloc
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            raise forms.ValidationError(
                "Enter an HTTPS site origin only, without a path or credentials."
            )
        return value.rstrip("/")


class ToolProductForm(forms.ModelForm):
    class Meta:
        model = ToolProduct
        fields = (
            "name",
            "category",
            "description",
            "official_website",
            "icon",
            "rental_price_per_day",
            "rental_duration_value",
            "rental_duration_unit",
            "is_frequently_bought",
            "is_rentable",
            "supports_credits",
            "credit_price",
            "supplier",
            "supplier_product_code",
            "supplier_cost",
            "is_active",
        )
        labels = {
            "official_website": "Official tool website",
            "rental_price_per_day": "Fixed price for this rental term (USDT)",
            "rental_duration_value": "Rental duration amount",
            "rental_duration_unit": "Rental duration unit",
            "is_frequently_bought": "Mark as frequently bought",
            "is_rentable": "Offer rentals",
            "supports_credits": "Offer credits",
        }
        help_texts = {
            "official_website": (
                "Optional HTTPS target link shown as an Open tool button on customer tool cards."
            ),
            "rental_duration_value": (
                "Enter the number for this tool's fixed rental term."
            ),
            "rental_duration_unit": (
                "Choose hours, days, or months. One month is calculated as 30 days. "
                "The fixed price above covers the entire term."
            ),
            "is_frequently_bought": (
                "Show a Frequently Bought badge on this tool in the customer catalog."
            ),
            "is_rentable": (
                "Rentals are for your own tools with credentials entered under Tool accounts. "
                "Server Services are activation/credit offers."
            ),
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Tool name"}),
            "category": forms.TextInput(attrs={"placeholder": "Category, e.g. Android tools"}),
            "description": forms.TextInput(attrs={"placeholder": "Short description"}),
            "official_website": forms.URLInput(
                attrs={"placeholder": "https://official-tool-website.example"}
            ),
            "rental_price_per_day": forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
            "rental_duration_value": forms.NumberInput(attrs={"min": "1", "step": "1"}),
            "rental_duration_unit": forms.Select(),
            "credit_price": forms.NumberInput(attrs={"step": "0.01", "min": "1.00"}),
            "supplier_product_code": forms.TextInput(
                attrs={"placeholder": "Supplier's product/service code"}
            ),
            "supplier_cost": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
        }

    def clean(self):
        cleaned_data = super().clean()
        if (
            slugify(cleaned_data.get("category") or "") == "server-services"
            and cleaned_data.get("is_rentable")
        ):
            self.add_error(
                "is_rentable",
                "Server Services are activation/credit offers, not rental tools.",
            )
        if not cleaned_data.get("is_rentable") and not cleaned_data.get("supports_credits"):
            raise forms.ValidationError("Enable rentals, credits, or both for this tool.")
        supplier = cleaned_data.get("supplier")
        code = cleaned_data.get("supplier_product_code")
        if (
            supplier
            and supplier.integration_type == Supplier.IntegrationType.REST
            and not code
        ):
            self.add_error(
                "supplier_product_code",
                "Enter the supplier's product code for API fulfillment.",
            )
        return cleaned_data

    def clean_official_website(self):
        website = self.cleaned_data.get("official_website")
        if website and urlparse(website).scheme.lower() != "https":
            raise forms.ValidationError("Official tool websites must use HTTPS.")
        return website


class ResellerPriceForm(forms.Form):
    reseller = forms.ModelChoiceField(
        queryset=User.objects.filter(role=User.Role.RESELLER, is_active=True),
        empty_label="Choose a reseller",
    )
    product = forms.ModelChoiceField(
        queryset=ToolProduct.objects.order_by("name"),
        empty_label="Choose a product",
    )
    rental_price_per_day = forms.DecimalField(
        min_value=0.01,
        max_digits=8,
        decimal_places=2,
        label="Fixed price for the configured rental term (USDT)",
        help_text="This amount covers the tool's full configured hours, days, or months term.",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
    )
    credit_price = forms.DecimalField(
        min_value=1.00,
        max_digits=8,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "1.00"}),
    )


class SupplierForm(forms.ModelForm):
    fulfillment_method = forms.ChoiceField(
        choices=(("manual", "Manual"), ("api", "API")),
        initial="manual",
        label="Fulfillment method",
    )
    api_protocol = forms.ChoiceField(
        choices=(
            ("rest", "Universal REST API"),
            ("flashx", "FlashX"),
            ("dhru_fusion", "Dhru Fusion"),
        ),
        initial="rest",
        label="API protocol",
    )
    api_username = forms.CharField(required=False, max_length=254)
    api_credentials = forms.CharField(
        required=False,
        label="API key / token / password",
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "new-password"},
        ),
        help_text=(
            "Stored encrypted. Leave blank when editing to keep the current credential."
        ),
    )
    api_config_json = forms.CharField(
        required=False,
        label="REST order configuration (JSON)",
        widget=forms.Textarea(attrs={"rows": 14, "spellcheck": "false"}),
        help_text=(
            "For a configurable REST API, enter its submit and status endpoints, "
            "authentication mode, request body, and response field paths. Leave "
            "blank for the built-in FlashX integration or Dhru Fusion."
        ),
    )

    class Meta:
        model = Supplier
        fields = (
            "name",
            "api_base_url",
            "api_username",
            "api_config_json",
            "is_active",
        )
        labels = {"api_username": "API username / account email"}
        help_texts = {
            "api_username": (
                "Used as the username for Basic authentication and by Dhru Fusion."
            ),
        }
        widgets = {
            "api_base_url": forms.URLInput(attrs={"placeholder": "https://api.example.com"}),
        }

    def clean(self):
        cleaned_data = super().clean()
        fulfillment_method = cleaned_data.get("fulfillment_method")
        api_protocol = cleaned_data.get("api_protocol")
        integration_type = Supplier.IntegrationType.MANUAL
        if fulfillment_method == "api":
            integration_type = (
                Supplier.IntegrationType.DHRU_FUSION
                if api_protocol == "dhru_fusion"
                else Supplier.IntegrationType.REST
            )
        cleaned_data["integration_type"] = integration_type

        uses_rest_configuration = (
            fulfillment_method == "api" and api_protocol == "rest"
        )
        raw_config = (
            cleaned_data.get("api_config_json", "").strip()
            if uses_rest_configuration
            else ""
        )
        api_config = {}
        if raw_config:
            try:
                api_config = json.loads(raw_config)
            except json.JSONDecodeError as error:
                self.add_error(
                    "api_config_json",
                    f"Enter valid JSON (line {error.lineno}, column {error.colno}).",
                )
            else:
                if isinstance(api_config, dict):
                    self._validate_api_config(api_config)
                else:
                    self.add_error(
                        "api_config_json",
                        "The REST configuration must be a JSON object.",
                    )
                    api_config = {}
        if uses_rest_configuration and not api_config:
            self.add_error(
                "api_config_json",
                "Enter the distributor's REST order configuration.",
            )
        cleaned_data["api_config"] = api_config

        if fulfillment_method == "api":
            base_url = cleaned_data.get("api_base_url")
            if not base_url:
                self.add_error("api_base_url", "Enter the supplier's API URL.")
            elif urlparse(base_url).scheme.lower() != "https":
                self.add_error("api_base_url", "Supplier API URLs must use HTTPS.")
            if (
                api_protocol == "dhru_fusion"
                and not cleaned_data.get("api_username")
            ):
                self.add_error(
                    "api_username",
                    "Enter the email address for your Dhru Fusion supplier account.",
                )
            elif (
                api_protocol == "dhru_fusion"
                and cleaned_data.get("api_username")
            ):
                try:
                    forms.EmailField().clean(cleaned_data["api_username"])
                except ValidationError:
                    self.add_error(
                        "api_username",
                        "Enter a valid email address for your Dhru Fusion account.",
                    )
            auth_config = api_config.get("auth") if api_config else None
            auth_type = (
                auth_config.get("type")
                if isinstance(auth_config, dict)
                else ""
            )
            if auth_type == "basic" and not cleaned_data.get("api_username"):
                self.add_error(
                    "api_username",
                    "Enter the username required by this supplier's Basic authentication.",
                )
            changing_api_type = (
                self.instance.pk
                and self.instance.integration_type != integration_type
            )
            if (
                not cleaned_data.get("api_credentials")
                and (
                    not self.instance.has_api_credentials
                    or changing_api_type
                )
                and auth_type != "none"
            ):
                self.add_error(
                    "api_credentials",
                    "Enter the supplier's API key, token, or password.",
                )
        return cleaned_data

    def _validate_api_config(self, config):
        auth = config.get("auth")
        if not isinstance(auth, dict) or auth.get("type") not in (
            "none",
            "api_key_header",
            "bearer",
            "basic",
        ):
            self.add_error(
                "api_config_json",
                "Set auth.type to none, api_key_header, bearer, or basic.",
            )
        elif auth.get("type") == "api_key_header" and not re.fullmatch(
            r"[A-Za-z0-9-]+",
            str(auth.get("header", "")),
        ):
            self.add_error(
                "api_config_json",
                "Set auth.header when auth.type is api_key_header.",
            )

        for name in ("submit", "status"):
            operation = config.get(name)
            if not isinstance(operation, dict):
                self.add_error(
                    "api_config_json",
                    f"Add a {name} object with a method and relative path.",
                )
                continue
            method = operation.get("method")
            path = operation.get("path")
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                self.add_error(
                    "api_config_json",
                    f"{name}.method must be GET, POST, PUT, PATCH, or DELETE.",
                )
            if (
                not isinstance(path, str)
                or not path.startswith("/")
                or path.startswith("//")
                or "://" in path
                or ".." in path.split("/")
                or "#" in path
                or "\r" in path
                or "\n" in path
            ):
                self.add_error(
                    "api_config_json",
                    f"{name}.path must be a relative API path beginning with /.",
                )
            headers = operation.get("headers", {})
            if not isinstance(headers, dict) or any(
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9-]+", key)
                or not isinstance(value, str)
                or "\r" in value
                or "\n" in value
                for key, value in headers.items()
            ):
                self.add_error(
                    "api_config_json",
                    f"{name}.headers must map header names to text values.",
                )
            allowed_variables = {
                "service_id",
                "offer_type",
                "customer_email",
                "client_reference",
            }
            if name == "status":
                allowed_variables.add("provider_reference")
            self._validate_template_variables(
                operation.get("path", ""),
                allowed_variables,
            )
            request_variables = allowed_variables | {
                "api_credential",
                "api_username",
            }
            self._validate_template_variables(
                {
                    "headers": operation.get("headers", {}),
                    "body": operation.get("body"),
                },
                request_variables,
            )
            if name == "submit" and "fields" in operation:
                submit_fields = operation["fields"]
                if (
                    not isinstance(submit_fields, dict)
                    or any(
                        not isinstance(path, str)
                        for path in submit_fields.values()
                    )
                    or not isinstance(
                        submit_fields.get("provider_reference"),
                        str,
                    )
                    or not submit_fields.get("provider_reference")
                    or (
                        "status" in submit_fields
                        and not isinstance(submit_fields["status"], str)
                    )
                ):
                    self.add_error(
                        "api_config_json",
                        "submit.fields must map provider_reference, and optionally status, to response paths.",
                    )

        status = config.get("status")
        if isinstance(status, dict):
            fields = status.get("fields")
            if (
                not isinstance(fields, dict)
                or any(
                    not isinstance(path, str)
                    for path in fields.values()
                )
                or not isinstance(fields.get("status"), str)
                or not fields.get("status")
                or not isinstance(fields.get("provider_reference"), str)
                or not fields.get("provider_reference")
            ):
                self.add_error(
                    "api_config_json",
                    "status.fields must map status and provider_reference to response paths.",
                )
            status_values = status.get("status_values", {})
            if not isinstance(status_values, dict) or any(
                key not in ("success", "failed", "pending")
                or not isinstance(values, list)
                or any(not isinstance(value, str) for value in values)
                for key, values in status_values.items()
            ):
                self.add_error(
                    "api_config_json",
                    "status.status_values must map success, failed, or pending to lists of provider status values.",
                )

    def _validate_template_variables(self, value, allowed_variables):
        if isinstance(value, dict):
            for item in value.values():
                self._validate_template_variables(item, allowed_variables)
        elif isinstance(value, list):
            for item in value:
                self._validate_template_variables(item, allowed_variables)
        elif isinstance(value, str):
            for name in re.findall(r"\{\{([^{}]+)\}\}", value):
                if name not in allowed_variables:
                    self.add_error(
                        "api_config_json",
                        f"Unknown REST template variable: {{{{{name}}}}}.",
                    )

    def save(self, commit=True):
        supplier = super().save(commit=False)
        supplier.integration_type = self.cleaned_data["integration_type"]
        credentials = self.cleaned_data.get("api_credentials")
        if credentials:
            supplier.set_api_credentials(credentials)
        supplier.api_config = self.cleaned_data.get("api_config", {})
        if commit:
            supplier.save()
        return supplier

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.order_fields(
            (
                "name",
                "fulfillment_method",
                "api_protocol",
                "api_base_url",
                "api_username",
                "api_credentials",
                "api_config_json",
                "is_active",
            )
        )
        if self.instance.pk:
            is_api = self.instance.uses_api
            self.fields["fulfillment_method"].initial = (
                "api" if is_api else "manual"
            )
            if self.instance.integration_type == Supplier.IntegrationType.DHRU_FUSION:
                self.fields["api_protocol"].initial = "dhru_fusion"
            elif self.instance.api_config:
                self.fields["api_protocol"].initial = "rest"
            else:
                self.fields["api_protocol"].initial = "flashx"
        if self.instance.pk and self.instance.api_config:
            self.fields["api_config_json"].initial = json.dumps(
                self.instance.api_config,
                indent=2,
            )


class SupplierOfferForm(forms.ModelForm):
    class Meta:
        model = SupplierOffer
        fields = ("service_id", "price", "is_active")
        labels = {
            "service_id": "Distributor service ID",
            "price": "Customer price (USDT)",
            "is_active": "Visible to customers",
        }
        widgets = {
            "service_id": forms.TextInput(
                attrs={"placeholder": "Distributor service ID"}
            ),
            "price": forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
        }

    def clean(self):
        cleaned_data = super().clean()
        supplier = self.instance.supplier
        if "service_id" not in self.data:
            cleaned_data["service_id"] = self.instance.service_id
        if (
            supplier.uses_api
            and not cleaned_data.get("service_id")
        ):
            self.add_error(
                "service_id",
                "Enter the distributor service ID for API fulfillment.",
            )
        return cleaned_data


class SupplierOfferCreateForm(forms.ModelForm):
    class Meta:
        model = SupplierOffer
        fields = (
            "supplier",
            "name",
            "offer_type",
            "duration",
            "description",
            "service_id",
            "price",
            "is_active",
        )
        labels = {
            "name": "Offer name",
            "offer_type": "Service type",
            "service_id": "Distributor service ID",
            "price": "Customer price (USDT)",
            "is_active": "Visible to customers",
        }
        help_texts = {
            "service_id": (
                "Enter the exact distributor service ID. Leave blank for a Manual "
                "fulfillment supplier."
            ),
        }
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g. Phone model activation"}),
            "duration": forms.TextInput(attrs={"placeholder": "e.g. 1 year"}),
            "description": forms.Textarea(attrs={"rows": 2}),
            "service_id": forms.TextInput(attrs={"placeholder": "Distributor service ID"}),
            "price": forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Supplier.objects.filter(
            is_active=True,
        ).order_by("name")
        self.fields["offer_type"].choices = (
            (SupplierOffer.OfferType.RENTAL, "Rental"),
            (SupplierOffer.OfferType.ACTIVATION, "Activation"),
            (SupplierOffer.OfferType.LICENSE, "License"),
            (SupplierOffer.OfferType.CREDITS, "Credits"),
        )

    def clean(self):
        cleaned_data = super().clean()
        supplier = cleaned_data.get("supplier")
        offer_type = cleaned_data.get("offer_type")
        if supplier and supplier.integration_type == Supplier.IntegrationType.DHRU_FUSION:
            if offer_type not in (
                SupplierOffer.OfferType.ACTIVATION,
                SupplierOffer.OfferType.LICENSE,
            ):
                self.add_error(
                    "offer_type",
                    "Dhru Fusion currently supports PureUnlockerPro activation and license offers.",
                )
        elif (
            offer_type == SupplierOffer.OfferType.LICENSE
            and not (
                supplier
                and supplier.integration_type == Supplier.IntegrationType.REST
                and supplier.api_config
            )
        ):
            self.add_error(
                "offer_type",
                "License offers are only supported for Dhru Fusion suppliers.",
            )
        if (
            supplier
            and supplier.uses_api
            and not cleaned_data.get("service_id")
        ):
            self.add_error(
                "service_id",
                "Enter the distributor service ID for API fulfillment.",
            )
        return cleaned_data


class CreditPurchaseForm(forms.Form):
    customer_email = forms.EmailField(
        max_length=254,
        label="Registered service email",
        help_text="Use the email registered with the service provider.",
    )


class ToolAccessAccountForm(forms.Form):
    tool = forms.ModelChoiceField(
        queryset=ToolProduct.objects.filter(is_active=True),
        empty_label="Choose a tool",
    )
    username = forms.CharField(
        max_length=254,
        label="Login email or username",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    password = forms.CharField(
        max_length=1024,
        widget=forms.PasswordInput,
        strip=False,
    )

    def clean_username(self):
        return self.cleaned_data["username"].strip()

    def clean(self):
        cleaned_data = super().clean()
        tool = cleaned_data.get("tool")
        username = cleaned_data.get("username")
        if tool and username and ToolAccessAccount.objects.filter(
            tool=tool,
            username=username,
        ).exists():
            self.add_error(
                "username",
                "This login already exists for that tool. To change its password, use the "
                "Password rotation section instead.",
            )
        return cleaned_data
