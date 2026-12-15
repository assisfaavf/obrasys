import re
from decimal import Decimal

from django import forms

from .proposals import FINANCING_FACTORS


class BrazilianDecimalField(forms.DecimalField):
    def to_python(self, value):
        if isinstance(value, str):
            value = value.strip()
            if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]{1,2})?", value):
                value = value.replace(".", "")
        return super().to_python(value)


class ProposalForm(forms.Form):
    customer = forms.CharField(label="Nome do cliente", max_length=160)
    site = forms.CharField(label="Local da instalação", max_length=160, initial="Sobral, Ceará")
    panel_count = forms.IntegerField(label="Quantidade de placas", min_value=1, max_value=999999)
    panel_power = BrazilianDecimalField(
        label="Potência por placa (W)", localize=True, min_value=Decimal("0.01"), max_digits=8, decimal_places=2,
    )
    panel_brand = forms.CharField(label="Marca das placas", max_length=80, initial="SUNOVA")
    inverter_power = BrazilianDecimalField(
        label="Potência por microinversor (kW)", localize=True, min_value=Decimal("0.01"), max_digits=8, decimal_places=2,
    )
    inverter_brand = forms.CharField(label="Marca dos microinversores", max_length=80, initial="DEYE")
    total = BrazilianDecimalField(
        label="Valor total (R$)", localize=True, min_value=Decimal("0.01"), max_digits=12, decimal_places=2,
    )
    discount = BrazilianDecimalField(
        label="Desconto à vista (%)", localize=True, min_value=0, max_value=100, max_digits=5, decimal_places=2, initial=0,
    )
    financing = forms.BooleanField(label="Incluir financiamento", required=False)
    include_simulation = forms.BooleanField(label="Incluir estimativas de geração e payback", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.financing_options = []
        financing_selected = self["financing"].value()
        for term, factor in FINANCING_FACTORS.items():
            choice = f"include_{term}"
            amount = f"amount_{term}"
            self.fields[choice] = forms.BooleanField(label=f"{term} parcelas", required=False)
            self.fields[amount] = BrazilianDecimalField(
                label=f"Valor da parcela em {term}x (R$)",
                localize=True,
                required=False,
                min_value=Decimal("0.01"),
                max_digits=12,
                decimal_places=2,
                disabled=self.is_bound and not (financing_selected and self[choice].value()),
                widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "Automático"}),
            )
            self.financing_options.append((self[choice], self[amount], format(factor, "f")))

        for name in ("panel_power", "inverter_power", "total", "discount"):
            self.fields[name].widget.attrs["inputmode"] = "decimal"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("financing") and not any(cleaned.get(f"include_{term}") for term in FINANCING_FACTORS):
            self.add_error("financing", "Selecione pelo menos um prazo para incluir financiamento.")
        return cleaned
