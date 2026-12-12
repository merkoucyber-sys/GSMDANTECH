from django import forms

from .models import ExchangeRate, Payment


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
