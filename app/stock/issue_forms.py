from decimal import Decimal

from django import forms
from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from billing.models import MeasurementLineHistory, MeasurementPeriod, PredefinedEnvironment, WorkflowStatus
from catalog.models import BudgetItem, Discipline
from core.models import ProjectLocation
from stock.issues import issue_locations
from stock.models import StockIssueAllocation, StockIssueItem, StockIssueReturn, StockMovement, StockMovementType
from stock.receiving import destination_materials
from stock.receiving_forms import material_field


def quantity_field(label, *, required=True):
    return forms.DecimalField(
        label=label, required=required, min_value=Decimal("0.001"), max_digits=14, decimal_places=3,
    )


class IssueHeaderForm(forms.Form):
    request_id = forms.UUIDField(widget=forms.HiddenInput())
    project_location = forms.ModelChoiceField(label="Apartamento ou área comum", queryset=ProjectLocation.objects.none())
    environment = forms.ModelChoiceField(label="Ambiente", queryset=PredefinedEnvironment.objects.none(), required=False)
    discipline = forms.ModelChoiceField(label="Disciplina", queryset=Discipline.objects.filter(is_active=True))
    application_date = forms.DateField(
        label="Data da aplicação",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    responsible = forms.CharField(label="Responsável", max_length=150)
    reference = forms.CharField(label="Referência da aplicação", max_length=150, required=False)

    def __init__(self, *args, location, user, history=None, request_id, withdrawal=False, **kwargs):
        initial = {
            "request_id": request_id,
            "application_date": timezone.localdate(),
        }
        if not withdrawal:
            initial["responsible"] = user.get_full_name() or user.get_username()
        if history:
            line = history.line
            initial.update(project_location=line.location, application_date=history.application_date,
                           reference=history.application_reference, discipline=line.item.discipline_id if line.item_id else None)
            if history.application_reference:
                initial["environment"] = PredefinedEnvironment.objects.filter(
                    project=location.project, is_active=True, name__iexact=history.application_reference,
                ).first()
        super().__init__(*args, initial=initial, **kwargs)
        self.fields["project_location"].queryset = ProjectLocation.objects.filter(project=location.project, is_active=True)
        self.fields["environment"].queryset = PredefinedEnvironment.objects.filter(project=location.project, is_active=True)
        if withdrawal:
            self.fields["project_location"].required = False
            self.fields["discipline"].required = False
            self.fields["application_date"].label = "Data da retirada"
            self.fields["responsible"].label = "Quem retirou"
            self.fields["reference"].label = "Referência da retirada"
            self.fields.pop("environment")


class IssueItemForm(forms.Form):
    material = material_field()
    requested_quantity = quantity_field("Quantidade solicitada")

    def __init__(self, *args, location, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].required = True
        self.fields["material"].queryset = destination_materials(location).select_related("unit").order_by("name", "pk")


class BaseIssueItemFormSet(forms.BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        selected = [row["material"].pk for row in self.cleaned_data if row]
        if not selected:
            raise forms.ValidationError("Informe um material para a saída.")
        if len(set(selected)) != len(selected):
            raise forms.ValidationError("Some a quantidade do mesmo material em uma única linha.")


IssueItemFormSet = forms.formset_factory(
    IssueItemForm, formset=BaseIssueItemFormSet, extra=1, max_num=30, validate_max=True, absolute_max=30,
)


class IssueConfirmationForm(forms.Form):
    def __init__(self, *args, issue, items, **kwargs):
        super().__init__(*args, **kwargs)
        self.items = items
        for item in items:
            self.fields[f"item_{item.pk}"] = quantity_field(f"Quantidade conferida · {item.material.name} ({item.unit.code})")
            self.fields[f"item_{item.pk}"].help_text = f"Solicitada: {item.requested_quantity.normalize():f} {item.unit.code}."
        if issue.source_history_id:
            self.fields["measured_quantity"] = quantity_field("Quantidade na unidade da medição", required=False)
            self.fields["reason"] = forms.CharField(
                label="Justificativa da correspondência", required=False, max_length=255,
            )

    def quantities(self):
        return {item.pk: self.cleaned_data[f"item_{item.pk}"] for item in self.items}


class IssueReturnForm(forms.Form):
    request_id = forms.UUIDField(widget=forms.HiddenInput())
    quantity = quantity_field("Quantidade devolvida")
    reason = forms.CharField(label="Motivo da devolução", max_length=255)


class WithdrawalApplicationForm(forms.Form):
    request_id = forms.UUIDField(widget=forms.HiddenInput())
    period = forms.ModelChoiceField(label="Medição em rascunho", queryset=MeasurementPeriod.objects.none())
    budget_item = forms.ModelChoiceField(label="Item da EAP", queryset=BudgetItem.objects.none())
    project_location = forms.ModelChoiceField(label="Apartamento ou área comum", queryset=ProjectLocation.objects.none())
    application_date = forms.DateField(
        label="Data da aplicação",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    quantity = quantity_field("Quantidade aplicada")
    measured_quantity = quantity_field("Quantidade na unidade da medição, se diferente", required=False)
    reason = forms.CharField(label="Justificativa da correspondência", max_length=255, required=False)
    excess_justification = forms.CharField(label="Justificativa de excedente", required=False)

    def __init__(self, *args, issue, **kwargs):
        super().__init__(*args, **kwargs)
        project_id = issue.location.project_id
        periods = MeasurementPeriod.objects.filter(project_id=project_id)
        if not self.is_bound:
            periods = periods.filter(workflow_status=WorkflowStatus.DRAFT)
        self.fields["period"].queryset = periods
        self.fields["budget_item"].queryset = BudgetItem.objects.filter(project_id=project_id, is_active=True)
        self.fields["project_location"].queryset = ProjectLocation.objects.filter(project_id=project_id, is_active=True)
        self.initial.setdefault("project_location", issue.project_location_id)
        self.initial.setdefault("application_date", timezone.localdate())


class HistoryChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, history):
        line = history.line
        return f"{history.application_date:%d/%m/%Y} · {line.location or 'Sem local'} · {line.item or line.extra_description} · {history.quantity_added:g}"


def measurement_histories(period):
    return MeasurementLineHistory.objects.filter(line__period=period, is_generated_additional_entry=False).select_related(
        "line__item", "line__location",
    )


class IssueFromMeasurementForm(forms.Form):
    history = HistoryChoiceField(label="Aplicação na medição", queryset=MeasurementLineHistory.objects.none())
    location = forms.ModelChoiceField(label="Almoxarifado", queryset=issue_locations().none())

    def __init__(self, *args, period, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["history"].queryset = measurement_histories(period)
        self.fields["location"].queryset = issue_locations().filter(project=period.project).select_related("project")


class IssueItemChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, item):
        return (f"#{item.issue_id} · {item.issue.project_location} · {item.material.name} · "
                f"{item.available.normalize():f} {item.unit.code} livres")


def available_issue_items(project):
    returns = StockIssueReturn.objects.filter(item_id=OuterRef("pk")).values("item_id").annotate(
        total=Sum("movement__quantity"),
    ).values("total")
    allocations = StockIssueAllocation.objects.filter(item_id=OuterRef("pk")).values("item_id").annotate(
        total=Sum("quantity"),
    ).values("total")
    return StockIssueItem.objects.filter(issue__location__project=project, movement__isnull=False).select_related(
        "issue__project_location", "material", "unit",
    ).annotate(
        available=F("quantity") - Coalesce(Subquery(returns), Decimal("0")) - Coalesce(Subquery(allocations), Decimal("0")),
    ).filter(available__gt=0).order_by("-issue__application_date", "material__name", "pk")


def compatible_issue_items(history):
    line = history.line
    items = available_issue_items(line.period.project)
    if line.location_id:
        items = items.filter(Q(issue__project_location_id=line.location_id) | Q(issue__is_withdrawal=True, issue__project_location__isnull=True))
    if line.item_id and line.item.discipline_id:
        items = items.filter(Q(issue__discipline_id=line.item.discipline_id) | Q(issue__is_withdrawal=True, issue__discipline__isnull=True))
    return items


class IssueAllocationForm(forms.Form):
    history = HistoryChoiceField(label="Aplicação na medição", queryset=MeasurementLineHistory.objects.none())
    item = IssueItemChoiceField(label="Item da saída", queryset=StockIssueItem.objects.none())
    quantity = quantity_field("Quantidade na unidade de estoque")
    measured_quantity = quantity_field("Quantidade na unidade da medição", required=False)
    reason = forms.CharField(label="Justificativa da correspondência", max_length=255, required=False)

    def __init__(self, *args, period, legacy=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["history"].queryset = measurement_histories(period)
        if legacy:
            self.fields["item"] = forms.ModelChoiceField(
                label="Baixa legada", queryset=legacy_issue_movements(period),
            )
        else:
            self.fields["item"].queryset = available_issue_items(period.project)


def legacy_issue_movements(period):
    return StockMovement.objects.filter(
        measurement=period, movement_type=StockMovementType.MEASUREMENT_OUT, location__in=issue_locations(),
        application_item__isnull=True, measurement_material__isnull=False,
    ).select_related("material")
