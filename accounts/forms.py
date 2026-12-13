from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from wallet.currencies import available_display_currencies


User = get_user_model()


class EmailOrUsernameAuthenticationForm(AuthenticationForm):
    def clean(self):
        username = self.cleaned_data.get("username", "")
        if "@" in username:
            user = User.objects.filter(email__iexact=username).first()
            if user:
                self.cleaned_data["username"] = user.get_username()
        return super().clean()


class RegistrationForm(forms.ModelForm):
    role = forms.ChoiceField(
        choices=(
            (User.Role.CLIENT, User.Role.CLIENT.label),
            (User.Role.RESELLER, User.Role.RESELLER.label),
        ),
        label="Account type",
        required=False,
        initial=User.Role.CLIENT,
    )
    password1 = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"placeholder": "Create a strong password"}),
    )
    password2 = forms.CharField(
        label="Confirm password",
        widget=forms.PasswordInput(attrs={"placeholder": "Repeat your password"}),
    )

    class Meta:
        model = User
        fields = ("first_name", "last_name", "email", "phone_number")
        widgets = {
            "first_name": forms.TextInput(attrs={"placeholder": "First name"}),
            "last_name": forms.TextInput(attrs={"placeholder": "Last name"}),
            "email": forms.EmailInput(attrs={"placeholder": "you@example.com"}),
            "phone_number": forms.TextInput(attrs={"placeholder": "+1 555 000 0000"}),
        }

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_role(self):
        return self.cleaned_data["role"] or User.Role.CLIENT

    def clean(self):
        cleaned_data = super().clean()
        password1 = cleaned_data.get("password1")
        password2 = cleaned_data.get("password2")

        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Passwords do not match.")
        elif password1:
            try:
                validate_password(password1)
            except ValidationError as error:
                self.add_error("password1", error)
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.username = self.cleaned_data["email"].split("@")[0]

        base_username = user.username
        suffix = 1
        while User.objects.filter(username=user.username).exists():
            user.username = f"{base_username}{suffix}"
            suffix += 1

        user.set_password(self.cleaned_data["password1"])
        user.role = self.cleaned_data["role"]
        if commit:
            user.save()
        return user


class AccountForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.role in (User.Role.CLIENT, User.Role.RESELLER):
            currency_names = dict(User.DisplayCurrency.choices)
            self.fields["display_currency"] = forms.ChoiceField(
                choices=[
                    (currency, currency_names[currency])
                    for currency in available_display_currencies()
                ],
                label="Display currency",
                help_text=(
                    "Product prices and your wallet balance are displayed in this "
                    "currency; wallet accounting remains in USDT."
                ),
            )
        else:
            self.fields.pop("display_currency", None)

    class Meta:
        model = User
        fields = (
            "first_name",
            "last_name",
            "email",
            "phone_number",
            "display_currency",
        )
        widgets = {
            "first_name": forms.TextInput(attrs={"placeholder": "First name"}),
            "last_name": forms.TextInput(attrs={"placeholder": "Last name"}),
            "email": forms.EmailInput(attrs={"placeholder": "you@example.com"}),
            "phone_number": forms.TextInput(attrs={"placeholder": "+1 555 000 0000"}),
        }

    def clean(self):
        cleaned_data = super().clean()
        if self.instance.role not in (User.Role.CLIENT, User.Role.RESELLER):
            cleaned_data.pop("display_currency", None)
        return cleaned_data

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Another account uses this email.")
        return email
