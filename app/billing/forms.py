from decimal import Decimal

from django import forms
from django.forms import BaseFormSet, formset_factory
from django.core.exceptions import ValidationError
from django.urls import reverse_lazy
from django.utils import timezone

from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementLineHistory,
    MeasurementPeriod,
    MeasurementSettlement,
    PredefinedEnvironment,
    PredefinedEnvironmentDiscipline,
    PredefinedEnvironmentMaterial,
)
from billing.services.measurement_calc import split_contracted_and_excess
from catalog.models import BudgetItem, Discipline, Unit
from core.models import ProjectLocation


def _apply_measurement_item_select_attrs(field) -> None:
    existing_class = field.widget.attrs.get("class", "").strip()
    classes = [name for name in existing_class.split() if name]
    if "measurement-item-select" not in classes:
        classes.append("measurement-item-select")
    field.widget.attrs["class"] = " ".join(classes)


def _apply_budget_item_async_search_attrs(
    field,
    *,
    project_id: int,
    discipline_id: int | None = None,
    is_supply: bool | None = None,
    placeholder: str = "Buscar item por codigo EAP ou descricao...",
) -> None:
    attrs = {
        "data-async-search-url": reverse_lazy("api:search-budget-items"),
        "data-async-search-project": str(project_id),
        "data-async-search-placeholder": placeholder,
    }
    if discipline_id is not None:
        attrs["data-async-search-discipline"] = str(discipline_id)
    if is_supply is not None:
        attrs["data-async-search-is-supply"] = "true" if is_supply else "false"
    field.widget.attrs.update(attrs)


class MeasurementPeriodForm(forms.ModelForm):
    ref_month = forms.DateField(
        input_formats=["%m/%Y", "%Y-%m", "%Y-%m-%d"],
        error_messages={"invalid": "Informe o mes de referencia no formato MM/AAAA."},
        widget=forms.DateInput(
            format="%Y-%m",
            attrs={
                "type": "month",
                "placeholder": "MM/AAAA",
                "title": "Mes de referencia (MM/AAAA)",
            },
        ),
        help_text="Formato: MM/AAAA",
    )

    class Meta:
        model = MeasurementPeriod
        fields = ["ref_month", "start_date", "end_date", "due_date", "notes"]
        widgets = {
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "due_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {
            "start_date": "Data inicial",
            "end_date": "Data final",
            "due_date": "Data de vencimento",
            "notes": "Notas",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ref_month"].label = "Mes de referencia"
        self.fields["due_date"].required = False
        value = self.initial.get("ref_month")
        if value is None and getattr(self.instance, "pk", None):
            value = self.instance.ref_month
        if value:
            self.initial["ref_month"] = value.strftime("%Y-%m")

    def clean_ref_month(self):
        ref_month = self.cleaned_data["ref_month"]
        return ref_month.replace(day=1)

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "Data final deve ser maior ou igual a data inicial.")
        return cleaned_data


class MeasurementDueDateForm(forms.ModelForm):
    class Meta:
        model = MeasurementPeriod
        fields = ["due_date"]
        widgets = {
            "due_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }
        labels = {
            "due_date": "Data de vencimento",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["due_date"].required = False


class MeasurementLineForm(forms.ModelForm):
    class Meta:
        model = MeasurementLine
        fields = ["item", "location", "qty_period", "excess_justification", "note"]
        widgets = {
            "excess_justification": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        is_supply = bool(self.instance.item_id and self.instance.item.is_supply)
        self.fields["item"].queryset = (
            BudgetItem.objects.select_related("unit")
            .filter(project=period.project, is_active=True, is_supply=is_supply)
            .order_by("eap_code")
        )
        _apply_measurement_item_select_attrs(self.fields["item"])
        _apply_budget_item_async_search_attrs(
            self.fields["item"],
            project_id=period.project_id,
            is_supply=is_supply,
            placeholder="Buscar insumo por EAP, disciplina ou descricao..." if is_supply else "Buscar item por codigo EAP ou descricao...",
        )
        self.fields["location"].queryset = ProjectLocation.objects.filter(
            project=period.project, is_active=True
        ).order_by("order_index", "code")
        self.fields["location"].required = is_supply
        self.fields["excess_justification"].required = False
        self.fields["excess_justification"].label = "Justificativa do excedente"
        self.fields["note"].required = False

    def clean_qty_period(self):
        qty = self.cleaned_data["qty_period"]
        if qty <= 0:
            raise ValidationError("qty_period deve ser > 0.")
        return qty

    def clean(self):
        cleaned_data = super().clean()
        item = cleaned_data.get("item")
        location = cleaned_data.get("location")
        qty_period = cleaned_data.get("qty_period")
        if not item or qty_period is None:
            return cleaned_data

        if self.instance.pk:
            duplicate_exists = (
                MeasurementLine.objects.filter(
                    period=self.period,
                    line_kind=MeasurementLineKind.CONTRACTED,
                    item=item,
                    location=location,
                    is_generated_additional=False,
                )
                .exclude(pk=self.instance.pk)
                .exists()
            )
            if duplicate_exists:
                raise ValidationError(
                    "Ja existe uma linha contratada para este item e local nesta medicao."
                )

        probe_line = MeasurementLine(
            pk=self.instance.pk,
            period=self.period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=qty_period,
        )
        contracted_effective_qty, excess_qty, saldo_antes = split_contracted_and_excess(probe_line)

        cleaned_data["contracted_effective_qty"] = contracted_effective_qty
        cleaned_data["excess_qty"] = excess_qty
        cleaned_data["saldo_antes"] = saldo_antes
        self.instance.excess_qty = excess_qty
        if excess_qty == 0:
            cleaned_data["excess_justification"] = ""
            self.instance.excess_justification = ""

        if excess_qty > 0 and not (cleaned_data.get("excess_justification") or "").strip():
            self.add_error("excess_justification", "Justificativa do excedente e obrigatoria.")

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.period = self.period
        instance.line_kind = MeasurementLineKind.CONTRACTED
        instance.justification = ""
        instance.excess_qty = self.cleaned_data.get("excess_qty", Decimal("0"))
        instance.excess_justification = (self.cleaned_data.get("excess_justification") or "").strip()
        if instance.excess_qty == 0:
            instance.excess_justification = ""
        if commit:
            instance.save()
        return instance


class ContractedLineAddForm(forms.ModelForm):
    supply_items = False
    application_date = forms.DateField(
        required=False,
        label="Data de aplicacao",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    use_today = forms.BooleanField(required=False, label="Hoje")
    use_additional_materials = forms.BooleanField(required=False, label="Usar materiais adicionais")

    class Meta:
        model = MeasurementLine
        fields = ["item", "location", "qty_period", "excess_justification", "application_reference", "note"]
        widgets = {
            "excess_justification": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        self.fields["item"].queryset = (
            BudgetItem.objects.select_related("unit")
            .filter(project=period.project, is_active=True, is_supply=self.supply_items)
            .order_by("eap_code")
        )
        _apply_measurement_item_select_attrs(self.fields["item"])
        _apply_budget_item_async_search_attrs(
            self.fields["item"],
            project_id=period.project_id,
            is_supply=self.supply_items,
            placeholder="Buscar insumo por EAP, disciplina ou descricao..." if self.supply_items else "Buscar item por codigo EAP ou descricao...",
        )
        self.fields["location"].queryset = ProjectLocation.objects.filter(
            project=period.project, is_active=True
        ).order_by("order_index", "code")
        self.fields["location"].required = False
        self.fields["excess_justification"].required = False
        self.fields["excess_justification"].label = "Justificativa do excedente"
        self.fields["application_reference"].required = False
        self.fields["application_reference"].label = "Referencia da aplicacao"
        self.fields["application_reference"].help_text = (
            "Informe a unidade, apartamento, comodo ou identificacao especifica da aplicacao."
        )
        self.fields["note"].required = False

    def clean_qty_period(self):
        qty = self.cleaned_data["qty_period"]
        if qty <= 0:
            raise ValidationError("quantity_added deve ser > 0.")
        return qty

    def clean(self):
        cleaned_data = super().clean()
        item = cleaned_data.get("item")
        qty_period = cleaned_data.get("qty_period")
        application_date = cleaned_data.get("application_date")

        if cleaned_data.get("use_today") or not application_date:
            application_date = timezone.localdate()
            cleaned_data["application_date"] = application_date

        if not item or qty_period is None:
            return cleaned_data

        probe_line = MeasurementLine(
            period=self.period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=qty_period,
        )
        contracted_effective_qty, excess_qty, saldo_antes = split_contracted_and_excess(probe_line)

        cleaned_data["contracted_effective_qty"] = contracted_effective_qty
        cleaned_data["excess_qty"] = excess_qty
        cleaned_data["saldo_antes"] = saldo_antes

        if excess_qty > 0 and not (cleaned_data.get("excess_justification") or "").strip():
            self.add_error("excess_justification", "Justificativa do excedente e obrigatoria.")

        return cleaned_data


class SupplyLineAddForm(ContractedLineAddForm):
    supply_items = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("use_additional_materials")
        self.fields.pop("application_reference")
        self.fields["item"].label = "Insumo da EAP"
        self.fields["item"].queryset = self.fields["item"].queryset.filter(discipline__isnull=False).select_related("unit", "discipline")
        self.fields["item"].label_from_instance = lambda item: f"{item.discipline} · {item}"
        self.fields["location"].required = True
        self.fields["location"].label = "Localização na obra"
        self.fields["location"].label_from_instance = lambda location: f"{location.code} · {location.name}"


class BulkContractedLineCommonForm(forms.Form):
    location = forms.ModelChoiceField(
        queryset=ProjectLocation.objects.none(),
        required=False,
        label="Localizacao",
    )
    application_date = forms.DateField(
        required=False,
        label="Data de aplicacao",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    use_today = forms.BooleanField(required=False, label="Hoje")
    application_reference = forms.CharField(
        required=False,
        label="Referencia da aplicacao",
        max_length=150,
        help_text="Ex.: Banheiro Casal - 301, Prumada A ou Banheiro PCD.",
    )
    note = forms.CharField(
        required=False,
        label="Notas",
        max_length=255,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    excess_justification = forms.CharField(
        required=False,
        label="Justificativa do excedente",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        self.fields["location"].queryset = ProjectLocation.objects.filter(
            project=period.project,
            is_active=True,
        ).order_by("order_index", "code")

    def clean(self):
        cleaned_data = super().clean()
        application_date = cleaned_data.get("application_date")
        if cleaned_data.get("use_today") or not application_date:
            cleaned_data["application_date"] = timezone.localdate()
        return cleaned_data


class BulkContractedLineItemForm(forms.Form):
    item = forms.ModelChoiceField(
        queryset=BudgetItem.objects.none(),
        required=False,
        label="Item",
    )
    qty_period = forms.DecimalField(
        required=False,
        label="Quantidade no periodo",
        max_digits=14,
        decimal_places=3,
    )
    excess_justification = forms.CharField(
        required=False,
        label="Justificativa do excedente (item)",
        widget=forms.Textarea(
            attrs={
                "rows": 2,
                "placeholder": "Motivo do excedente deste item (opcional se preenchido no campo geral acima)",
            }
        ),
    )

    def __init__(self, *args, period: MeasurementPeriod, item_queryset=None, item_choices=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        self.fields["item"].queryset = (
            item_queryset
            if item_queryset is not None
            else BudgetItem.objects.select_related("unit")
            .filter(
                project=period.project,
                is_active=True,
                is_supply=False,
            )
            .order_by("eap_code")
        )
        if item_choices is not None:
            self.fields["item"].choices = item_choices
        _apply_measurement_item_select_attrs(self.fields["item"])
        _apply_budget_item_async_search_attrs(
            self.fields["item"],
            project_id=period.project_id,
            is_supply=False,
        )

    def clean(self):
        cleaned_data = super().clean()
        item = cleaned_data.get("item")
        qty_period = cleaned_data.get("qty_period")
        is_marked_for_delete = self.cleaned_data.get("DELETE", False)

        if is_marked_for_delete:
            return cleaned_data
        if not item and qty_period is None:
            cleaned_data["is_empty"] = True
            return cleaned_data
        if not item:
            self.add_error("item", "Item obrigatorio.")
        if qty_period is None:
            self.add_error("qty_period", "Quantidade obrigatoria.")
        elif qty_period <= 0:
            self.add_error("qty_period", "quantity_added deve ser > 0.")
        cleaned_data["is_empty"] = False
        return cleaned_data


class BaseBulkContractedLineItemFormSet(BaseFormSet):
    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        self.period = period
        self._item_queryset = (
            BudgetItem.objects.select_related("unit")
            .filter(
                project=period.project,
                is_active=True,
                is_supply=False,
            )
            .order_by("eap_code")
        )
        self._items_list = list(self._item_queryset)
        self._item_choices = [("", "---------")] + [(item.pk, str(item)) for item in self._items_list]
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs["period"] = self.period
        kwargs["item_queryset"] = self._item_queryset
        kwargs["item_choices"] = self._item_choices
        return kwargs

    def clean(self):
        super().clean()
        if any(self.errors):
            return

        seen_item_ids: set[int] = set()
        valid_rows = 0
        for form in self.forms:
            if not form.cleaned_data:
                continue
            if form.cleaned_data.get("DELETE") or form.cleaned_data.get("is_empty"):
                continue
            item = form.cleaned_data.get("item")
            if not item:
                continue
            valid_rows += 1
            if item.id in seen_item_ids:
                form.add_error("item", f'O item "{item}" foi informado mais de uma vez.')
                raise ValidationError("Ha itens duplicados no cadastro em lote.")
            seen_item_ids.add(item.id)

        if valid_rows == 0:
            raise ValidationError("Informe pelo menos um item para cadastrar.")

    def valid_item_forms(self):
        for form in self.forms:
            if not form.cleaned_data:
                continue
            if form.cleaned_data.get("DELETE") or form.cleaned_data.get("is_empty"):
                continue
            yield form


BulkContractedLineItemFormSet = formset_factory(
    BulkContractedLineItemForm,
    formset=BaseBulkContractedLineItemFormSet,
    extra=1,
    can_delete=True,
)


class PredefinedEnvironmentForm(forms.ModelForm):
    class Meta:
        model = PredefinedEnvironment
        fields = ["name", "description", "is_active"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.fields["name"].label = "Nome"
        self.fields["description"].label = "Descricao"
        self.fields["is_active"].label = "Ativo"

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.project = self.project
        if commit:
            instance.save()
        return instance


class PredefinedEnvironmentDisciplineForm(forms.ModelForm):
    class Meta:
        model = PredefinedEnvironmentDiscipline
        fields = ["discipline", "is_active"]

    def __init__(self, *args, environment: PredefinedEnvironment, **kwargs):
        super().__init__(*args, **kwargs)
        self.environment = environment
        existing_ids = environment.disciplines.exclude(pk=getattr(self.instance, "pk", None)).values_list(
            "discipline_id",
            flat=True,
        )
        self.fields["discipline"].queryset = (
            Discipline.objects.filter(is_active=True).exclude(id__in=existing_ids).order_by("name")
        )
        self.fields["discipline"].label = "Disciplina"
        self.fields["is_active"].label = "Ativa"

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.environment = self.environment
        if commit:
            instance.save()
        return instance


class PredefinedEnvironmentMaterialForm(forms.ModelForm):
    class Meta:
        model = PredefinedEnvironmentMaterial
        fields = ["item", "default_quantity"]

    def __init__(self, *args, environment_discipline: PredefinedEnvironmentDiscipline, **kwargs):
        super().__init__(*args, **kwargs)
        self.environment_discipline = environment_discipline
        self.fields["item"].queryset = (
            BudgetItem.objects.select_related("unit")
            .filter(
                project=environment_discipline.environment.project,
                discipline=environment_discipline.discipline,
                is_active=True,
                is_supply=False,
            )
            .order_by("eap_code")
        )
        _apply_measurement_item_select_attrs(self.fields["item"])
        _apply_budget_item_async_search_attrs(
            self.fields["item"],
            project_id=environment_discipline.environment.project_id,
            discipline_id=environment_discipline.discipline_id,
            is_supply=False,
            placeholder="Buscar material da disciplina por EAP ou descricao...",
        )
        self.fields["item"].label = "Material"
        self.fields["default_quantity"].label = "Quantidade padrao"

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.environment_discipline = self.environment_discipline
        if commit:
            instance.save()
        return instance


class EnvironmentMaterialApplicationForm(forms.Form):
    environment = forms.ModelChoiceField(
        queryset=PredefinedEnvironment.objects.none(),
        label="Ambiente predefinido",
    )
    environment_discipline = forms.ModelChoiceField(
        queryset=PredefinedEnvironmentDiscipline.objects.none(),
        label="Disciplina",
    )
    location = forms.ModelChoiceField(
        queryset=ProjectLocation.objects.none(),
        required=False,
        label="Localizacao",
    )
    application_reference = forms.CharField(
        required=True,
        max_length=150,
        label="Referencia da aplicacao",
        help_text="Ex.: Banheiro Casal - apartamento 301.",
    )
    application_date = forms.DateField(
        required=False,
        label="Data de aplicacao",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    use_today = forms.BooleanField(required=False, label="Hoje")
    note = forms.CharField(
        required=False,
        label="Notas",
        max_length=255,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    excess_justification = forms.CharField(
        required=False,
        label="Justificativa do excedente",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        environments = (
            PredefinedEnvironment.objects.filter(
                project=period.project,
                is_active=True,
                disciplines__is_active=True,
                disciplines__materials__is_active=True,
            )
            .distinct()
            .order_by("name")
        )
        self.fields["environment"].queryset = environments

        selected_environment_id = None
        if self.is_bound:
            selected_environment_id = self.data.get(self.add_prefix("environment"))
        else:
            selected_environment = self.initial.get("environment")
            selected_environment_id = getattr(selected_environment, "id", selected_environment)

        disciplines = PredefinedEnvironmentDiscipline.objects.none()
        if selected_environment_id:
            disciplines = (
                PredefinedEnvironmentDiscipline.objects.filter(
                    environment_id=selected_environment_id,
                    environment__project=period.project,
                    environment__is_active=True,
                    is_active=True,
                    materials__is_active=True,
                )
                .select_related("discipline")
                .distinct()
                .order_by("discipline__name")
            )
        self.fields["environment_discipline"].queryset = disciplines
        self.fields["location"].queryset = ProjectLocation.objects.filter(
            project=period.project,
            is_active=True,
        ).order_by("order_index", "code")

    def clean(self):
        cleaned_data = super().clean()
        environment = cleaned_data.get("environment")
        environment_discipline = cleaned_data.get("environment_discipline")
        application_date = cleaned_data.get("application_date")

        if cleaned_data.get("use_today") or not application_date:
            cleaned_data["application_date"] = timezone.localdate()

        if environment and environment.project_id != self.period.project_id:
            self.add_error("environment", "Ambiente nao pertence a esta obra.")
        if environment and not environment.is_active:
            self.add_error("environment", "Ambiente inativo.")

        if environment_discipline:
            if environment and environment_discipline.environment_id != environment.id:
                self.add_error("environment_discipline", "Disciplina nao pertence ao ambiente selecionado.")
            if not environment_discipline.is_active:
                self.add_error("environment_discipline", "Disciplina inativa.")
            if not environment_discipline.materials.filter(is_active=True).exists():
                self.add_error("environment_discipline", "Disciplina sem materiais ativos.")

        return cleaned_data


class ContractedLineEditForm(MeasurementLineForm):
    use_additional_materials = forms.BooleanField(required=False, label="Usar materiais adicionais")

    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        super().__init__(*args, period=period, **kwargs)
        if self.instance.item_id and self.instance.item.is_supply:
            self.fields.pop("use_additional_materials")
        if not self.is_bound:
            self.initial["use_additional_materials"] = (
                (self.instance.additional_materials_base_qty or Decimal("0")) > Decimal("0")
            )

    def clean(self):
        cleaned_data = super().clean()
        qty_period = cleaned_data.get("qty_period")
        use_additional_materials = cleaned_data.get("use_additional_materials", False)

        if qty_period is not None:
            self.instance.additional_materials_base_qty = (
                qty_period if use_additional_materials else Decimal("0")
            )
        self.instance.use_additional_materials = bool(use_additional_materials)
        return cleaned_data


class ExtraLineForm(forms.ModelForm):
    class Meta:
        model = MeasurementLine
        fields = [
            "extra_description",
            "extra_unit",
            "extra_pu_material",
            "extra_pu_labor",
            "qty_period",
            "location",
            "justification",
            "note",
        ]
        widgets = {
            "justification": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, period: MeasurementPeriod, **kwargs):
        super().__init__(*args, **kwargs)
        self.period = period
        self.fields["extra_unit"].queryset = Unit.objects.order_by("display_order", "code")
        self.fields["location"].queryset = ProjectLocation.objects.filter(
            project=period.project, is_active=True
        ).order_by("order_index", "code")
        self.fields["location"].required = False
        self.fields["justification"].required = False
        self.fields["note"].required = False

    def clean_qty_period(self):
        qty = self.cleaned_data["qty_period"]
        if qty < 0:
            raise ValidationError("qty_period deve ser >= 0.")
        return qty

    def clean_extra_pu_material(self):
        value = self.cleaned_data["extra_pu_material"]
        if value < 0:
            raise ValidationError("extra_pu_material deve ser >= 0.")
        return value

    def clean_extra_pu_labor(self):
        value = self.cleaned_data["extra_pu_labor"]
        if value < 0:
            raise ValidationError("extra_pu_labor deve ser >= 0.")
        return value

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get("extra_description"):
            self.add_error("extra_description", "Descricao extra obrigatoria.")
        if not cleaned_data.get("extra_unit"):
            self.add_error("extra_unit", "Unidade obrigatoria.")
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.period = self.period
        instance.line_kind = MeasurementLineKind.EXTRA
        instance.item = None
        if commit:
            instance.save()
        return instance


class MeasurementLineHistoryEditForm(forms.ModelForm):
    uses_additional_materials = forms.BooleanField(required=False, label="Usar materiais adicionais neste lancamento")

    class Meta:
        model = MeasurementLineHistory
        fields = ["quantity_added", "application_date", "application_reference", "note"]
        widgets = {
            "application_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "note": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["application_reference"].required = False
        self.fields["application_reference"].label = "Referencia da aplicacao"
        self.fields["note"].required = False
        if self.instance.line_id and self.instance.line.item_id and self.instance.line.item.is_supply:
            self.fields.pop("application_reference")
            self.fields.pop("uses_additional_materials")
        if not self.is_bound:
            self.initial["uses_additional_materials"] = (
                (self.instance.additional_materials_quantity or Decimal("0")) > Decimal("0")
            )

    def clean_quantity_added(self):
        quantity_added = self.cleaned_data["quantity_added"]
        if quantity_added <= 0:
            raise ValidationError("quantity_added deve ser > 0.")
        return quantity_added

    def clean(self):
        cleaned_data = super().clean()
        quantity_added = cleaned_data.get("quantity_added")
        uses_additional_materials = cleaned_data.get("uses_additional_materials", False)

        if quantity_added is not None:
            self.instance.additional_materials_quantity = (
                quantity_added if uses_additional_materials else Decimal("0")
            )
        return cleaned_data


class SettlementForm(forms.ModelForm):
    class Meta:
        model = MeasurementSettlement
        fields = ["event_date", "amount", "method", "reference", "notes"]
        widgets = {
            "event_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise ValidationError("amount deve ser > 0.")
        return amount
