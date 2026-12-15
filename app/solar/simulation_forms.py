from decimal import Decimal

from django import forms
from django.forms import formset_factory

from .forms import BrazilianDecimalField


MAX_RECIPIENTS = 50


def consumption_field(label, *, initial=None):
    return BrazilianDecimalField(
        label=label, initial=initial, min_value=0, max_digits=9, decimal_places=2,
        localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )


class SimulationForm(forms.Form):
    rateio = forms.BooleanField(label="Existe rateio?", required=False)
    recipient_count = forms.IntegerField(
        label="Quantas unidades recebem créditos?", min_value=1, max_value=MAX_RECIPIENTS, required=False,
    )
    generator_consumption = consumption_field("Consumo médio da geradora (kWh/mês)", initial=0)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            self.fields["recipient_count"].disabled = not self["rateio"].value()

    def clean(self):
        data = super().clean()
        if data.get("rateio") and data.get("recipient_count") is None and "recipient_count" not in self.errors:
            self.add_error("recipient_count", "Informe quantas beneficiárias recebem créditos.")
        return data


class RecipientForm(forms.Form):
    consumption = consumption_field("Consumo médio mensal (kWh)")
    share = BrazilianDecimalField(
        label="Percentual do excedente recebido (%)", required=False, min_value=Decimal("0.01"), max_value=100,
        max_digits=5, decimal_places=2, localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )

    def __init__(self, *args, rateio_share=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["share"].disabled = not rateio_share


RecipientForms = formset_factory(
    RecipientForm, extra=0, max_num=MAX_RECIPIENTS, validate_max=True, absolute_max=MAX_RECIPIENTS,
)
