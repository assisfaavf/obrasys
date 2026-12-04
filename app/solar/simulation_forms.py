from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django import forms
from django.forms import formset_factory
from django.utils import timezone

from .forms import BrazilianDecimalField
from .simulation import SOBRAL_IRRADIATION, Unit


MAX_RECIPIENTS = 50


def number(label, *, initial=None, required=True, minimum=0, maximum=None, places=2):
    return BrazilianDecimalField(
        label=label, initial=initial, required=required, min_value=minimum, max_value=maximum,
        max_digits=9, decimal_places=places, localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )


class MonthlyValuesField(forms.CharField):
    def __init__(self, label, *, positive=False):
        self.positive = positive
        super().__init__(
            label=label, required=False, max_length=240,
            widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Janeiro; fevereiro; março; ...; dezembro"}),
            help_text="Informe 12 valores de janeiro a dezembro, separados por ponto e vírgula.",
        )

    def clean(self, value):
        value = super().clean(value)
        if not value:
            return None
        try:
            values = tuple(Decimal(part.strip().replace(",", ".")) for part in value.split(";"))
            if len(values) != 12 or any(
                not item.is_finite() or item < 0 or (self.positive and item == 0) or item > 10000000
                for item in values
            ):
                raise ValueError
        except (InvalidOperation, ValueError):
            raise forms.ValidationError("Informe 12 números válidos na ordem de janeiro a dezembro.") from None
        return values


class SimulationForm(forms.Form):
    rateio = forms.BooleanField(label="Existe rateio?", required=False)
    recipient_count = forms.IntegerField(label="Quantas unidades recebem créditos?", min_value=1, max_value=MAX_RECIPIENTS, required=False)
    generator_consumes = forms.BooleanField(label="A unidade geradora também consome energia?", required=False)
    self_consumption = number("Geração usada na hora pela geradora (%)", maximum=100, required=False)
    yield_factor = number("Produtividade média (kWh/kWp por mês)", initial=120, minimum=Decimal("0.01"), maximum=300)
    start_month = forms.DateField(
        label="Início da operação", input_formats=["%Y-%m"],
        widget=forms.DateInput(format="%Y-%m", attrs={"type": "month", "min": "2026-01", "max": "2100-12"}),
        initial=lambda: timezone.localdate(timezone=ZoneInfo("America/Fortaleza")),
    )
    profile = forms.ChoiceField(label="Perfil mensal de geração", choices=(("sobral", "Sobral (SunData/CRESESB)"), ("custom", "Informar irradiação local")))
    custom_irradiation = MonthlyValuesField("Irradiação local (kWh/m² por dia)", positive=True)
    operating_cost = number("Custo mensal de operação e manutenção (R$)", initial=0, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            for field, enabled in (
                ("recipient_count", self["rateio"].value()),
                ("self_consumption", self["generator_consumes"].value()),
                ("custom_irradiation", self["profile"].value() == "custom"),
            ):
                self.fields[field].disabled = not enabled

    def clean(self):
        data = super().clean()
        start = data.get("start_month")
        if start and not 2026 <= start.year <= 2100:
            self.add_error("start_month", "Informe um mês entre janeiro de 2026 e dezembro de 2100.")
        if data.get("rateio") and data.get("recipient_count") is None and "recipient_count" not in self.errors:
            self.add_error("recipient_count", "Informe quantas beneficiárias recebem créditos.")
        if data.get("generator_consumes") and data.get("self_consumption") is None and "self_consumption" not in self.errors:
            self.add_error("self_consumption", "Estime o percentual da geração usado na hora. Informe 0 se não houver uso simultâneo.")
        if data.get("profile") == "custom" and data.get("custom_irradiation") is None and "custom_irradiation" not in self.errors:
            self.add_error("custom_irradiation", "Informe a irradiação dos 12 meses.")
        data["irradiation"] = data.get("custom_irradiation") if data.get("profile") == "custom" else SOBRAL_IRRADIATION
        data["operating_cost"] = data.get("operating_cost") or Decimal(0)
        data["self_consumption"] = (data.get("self_consumption") or Decimal(0)) if data.get("generator_consumes") else Decimal(0)
        return data


class UnitForm(forms.Form):
    name = forms.CharField(label="Nome ou identificação da unidade", max_length=80)
    average = number("Consumo médio mensal (kWh)", required=False)
    monthly = MonthlyValuesField("Consumo de cada mês (kWh)")
    tariff = number("Tarifa total de energia com tributos (R$/kWh)", minimum=Decimal("0.000001"), places=6, maximum=10)
    connection = forms.TypedChoiceField(
        label="Tipo de ligação", coerce=int,
        choices=((30, "Monofásica (30 kWh)"), (50, "Bifásica (50 kWh)"), (100, "Trifásica (100 kWh)")),
    )
    lighting = number("Iluminação pública na conta atual (R$)", initial=0)
    lighting_after = number("Iluminação pública com solar (R$)", required=False)
    fio_b = number("TUSD Fio B integral (R$/kWh)", places=6, maximum=10)
    future_charge = number("Cobrança estimada sobre energia compensada após a transição (R$/kWh)", places=6, maximum=10)
    protected = forms.BooleanField(label="Unidade com enquadramento protegido (GD I)", required=False)
    share = number("Percentual do excedente recebido (%)", required=False, minimum=Decimal("0.01"), maximum=100)

    def __init__(self, *args, consumes=True, rateio_share=False, **kwargs):
        self.consumes = consumes
        super().__init__(*args, **kwargs)
        self.fields["share"].disabled = not rateio_share
        if not consumes:
            self.fields["monthly"].disabled = True
            self.fields["average"].disabled = True

    def clean(self):
        data = super().clean()
        if self.consumes and data.get("monthly") is None and data.get("average") is None and "average" not in self.errors:
            self.add_error("average", "Informe a média mensal ou os 12 consumos.")
        tariff = data.get("tariff")
        if tariff is not None:
            for field in ("fio_b", "future_charge"):
                if data.get(field) is not None and data[field] >= tariff:
                    self.add_error(field, "O valor deve ser menor que a tarifa total de energia.")
        return data

    def unit(self, *, share=Decimal(0)):
        data = self.cleaned_data
        consumption = (data["monthly"] or (data["average"],) * 12) if self.consumes else (Decimal(0),) * 12
        return Unit(
            name=data["name"], consumption=consumption, tariff=data["tariff"], minimum_kwh=data["connection"],
            lighting=data["lighting"], lighting_after=data["lighting"] if data["lighting_after"] is None else data["lighting_after"],
            fio_b=data["fio_b"], future_charge=data["future_charge"], protected=data["protected"], share=share,
        )


RecipientForms = formset_factory(UnitForm, extra=0, max_num=MAX_RECIPIENTS, validate_max=True, absolute_max=MAX_RECIPIENTS)
