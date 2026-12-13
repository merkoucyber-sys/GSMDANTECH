from django.conf import settings
from django import forms

from .models import (
    ExchangeRate,
    ManualDepositClaim,
    Payment,
    PaymentInstructions,
)


def available_manual_methods(instructions):
    if instructions is None:
        return []

    methods = []
    if instructions.bank_account_number:
        methods.append(ManualDepositClaim.Method.BANK)
    if instructions.mpesa_paybill_number or instructions.mpesa_till_number:
        methods.append(ManualDepositClaim.Method.MPESA)
    if instructions.paypal_email:
        methods.append(ManualDepositClaim.Method.PAYPAL)
    if instructions.binance_pay_id:
        methods.append(ManualDepositClaim.Method.BINANCE_PAY)
    return methods


class AddFundsForm(forms.Form):
    amount = forms.DecimalField(
        min_value=1,
        max_value=100000,
        decimal_places=2,
        max_digits=8,
        widget=forms.NumberInput(attrs={
            "min": "1",
            "max": "100000",
            "step": "0.01",
            "placeholder": "0.00",
        }),
    )
    provider = forms.ChoiceField(
        choices=Payment.Provider.choices,
        widget=forms.RadioSelect,
    )
    phone_number = forms.CharField(
        max_length=20,
        required=False,
        label="M-Pesa phone number",
        widget=forms.TextInput(attrs={
            "placeholder": "2547XXXXXXXX",
            "autocomplete": "tel",
        }),
    )

    def clean_phone_number(self):
        return self.cleaned_data["phone_number"].strip()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not settings.BINANCE_PAY_MERCHANT_API_ENABLED:
            self.fields["provider"].choices = [
                (value, label)
                for value, label in Payment.Provider.choices
                if value != Payment.Provider.BINANCE_PAY
            ]


class ExchangeRateForm(forms.ModelForm):
    class Meta:
        model = ExchangeRate
        fields = ("currency", "units_per_usdt")
        labels = {
            "units_per_usdt": "Currency units for 1 USDT",
        }
        widgets = {
            "units_per_usdt": forms.NumberInput(attrs={
                "step": "0.000001",
                "min": "0.000001",
            }),
        }


class PaymentInstructionsForm(forms.ModelForm):
    class Meta:
        model = PaymentInstructions
        fields = (
            "bank_name",
            "bank_account_name",
            "bank_account_number",
            "bank_instructions",
            "mpesa_paybill_number",
            "mpesa_till_number",
            "mpesa_instructions",
            "paypal_email",
            "paypal_instructions",
            "binance_pay_id",
            "binance_instructions",
        )
        widgets = {
            "bank_instructions": forms.Textarea(attrs={"rows": 3}),
            "mpesa_instructions": forms.Textarea(attrs={"rows": 3}),
            "paypal_instructions": forms.Textarea(attrs={"rows": 3}),
            "binance_instructions": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {
            "bank_account_number": "Displayed to logged-in customers as a manual payment destination.",
            "mpesa_paybill_number": "Optional Paybill business number.",
            "mpesa_till_number": "Optional Till number.",
            "paypal_email": "Displayed as the manual PayPal recipient.",
            "binance_pay_id": "Displayed as the manual Binance Pay recipient ID.",
        }


class ManualDepositClaimForm(forms.Form):
    method = forms.ChoiceField(
        choices=(),
        label="Payment method",
    )
    amount = forms.DecimalField(
        min_value=1,
        max_value=100000,
        decimal_places=2,
        max_digits=8,
        label="Amount to credit (USDT)",
        widget=forms.NumberInput(attrs={
            "min": "1",
            "max": "100000",
            "step": "0.01",
            "placeholder": "0.00",
        }),
    )
    transaction_reference = forms.CharField(
        max_length=128,
        label="Transfer / transaction reference",
        widget=forms.TextInput(attrs={
            "autocomplete": "off",
            "placeholder": "Enter the reference shown by your payment provider",
        }),
    )

    def __init__(self, *args, payment_instructions=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["method"].choices = [
            (method.value, method.label)
            for method in available_manual_methods(payment_instructions)
        ]

    def clean_transaction_reference(self):
        return self.cleaned_data["transaction_reference"].strip()
