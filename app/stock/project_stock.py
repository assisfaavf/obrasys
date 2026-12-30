from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from billing.models import WorkflowStatus
from catalog.models import BudgetItem
from core.models import Project
from core.permissions import ensure_project_access, rbac_required
from stock.measurement_posting import synchronize_measurement_stock
from stock.models import (
    Material, MaterialMeasurementWarehouse, MeasurementStockPosting, MeasurementStockRule, ProjectStockSettings, StockLocation,
    StockLocationType, StockMovement, StockMovementType,
)
from stock.price_history import get_material_price_history, get_price_history_overview
from stock.services import register_stock_movement
from stock.stock_reports import get_stock_by_location_report, get_stock_movements_report
from stock.stock_transfer import validate_stock_transfer


MANUAL_ACTIONS = (
    StockMovementType.IN, StockMovementType.OUT, StockMovementType.ADJUST_POSITIVE,
    StockMovementType.ADJUST_NEGATIVE, StockMovementType.TRANSFER,
)


def warehouses(project):
    return StockLocation.objects.filter(project=project, location_type=StockLocationType.PROJECT, is_active=True)


def _project_balance_rows(project, *, stock_location=None, material_name="", stock_kind=""):
    return get_stock_by_location_report({
        "project_id": project.pk, "stock_location": stock_location, "material_name": material_name, "stock_kind": stock_kind,
    })["rows"]


class BalanceFilterForm(forms.Form):
    stock_location = forms.ModelChoiceField(
        label="Almoxarifado", queryset=StockLocation.objects.none(), required=False,
        empty_label="Todos os almoxarifados",
        error_messages={"invalid_choice": "Selecione um almoxarifado desta obra."},
    )
    material_name = forms.CharField(
        label="Nome do material", max_length=255, required=False,
        widget=forms.TextInput(attrs={"type": "search"}),
    )
    stock_kind = forms.ChoiceField(
        label="Tipo de item", required=False,
        choices=[("", "Todos"), ("material", "Materiais"), ("supply", "Insumos")],
    )

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["stock_location"]
        field.queryset = project.stock_locations.order_by("name", "code")
        field.label_from_instance = lambda location: f"{location.code} - {location.name}"


class MovementForm(forms.Form):
    request_id = forms.UUIDField(widget=forms.HiddenInput())
    movement_type = forms.ChoiceField(label="Tipo de movimentação", choices=[(kind, kind.label) for kind in MANUAL_ACTIONS])
    location = forms.ModelChoiceField(label="Almoxarifado desta obra", queryset=StockLocation.objects.none())
    material = forms.ModelChoiceField(label="Material", queryset=Material.objects.none())
    quantity = forms.DecimalField(label="Quantidade", min_value=Decimal("0.001"), max_digits=14, decimal_places=3)
    target_location = forms.ModelChoiceField(
        label="Almoxarifado de destino", queryset=StockLocation.objects.filter(is_active=True).select_related("project"),
        required=False,
    )
    target_material = forms.ModelChoiceField(
        label="Material no catálogo do destino", queryset=Material.objects.none(), required=False,
        help_text="Selecione o cadastro equivalente quando os almoxarifados usam catálogos separados.",
    )
    note = forms.CharField(label="Referência ou motivo", max_length=255)

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, initial={"request_id": uuid4()}, **kwargs)
        self.fields["location"].queryset = warehouses(project).select_related("project")
        self.fields["material"].queryset = Material.objects.filter(is_active=True).filter(
            Q(project=project) | Q(balances__location__in=warehouses(project), balances__quantity__gt=0),
        ).distinct()
        if self.is_bound and self["movement_type"].data != StockMovementType.TRANSFER:
            self.data = self.data.copy()
            self.data.pop(self.add_prefix("target_location"), None)
            self.data.pop(self.add_prefix("target_material"), None)
        self.fields["target_material"].queryset = Material.objects.filter(is_active=True).select_related("project", "unit")
        self.fields["target_material"].label_from_instance = lambda material: (
            f"{material} ({material.unit.code}) · {material.project or 'Catálogo central'}"
        )
        destination_id = self.data.get(self.add_prefix("target_location"))
        if destination_id and destination_id.isdecimal():
            destination = self.fields["target_location"].queryset.filter(pk=destination_id).first()
            if destination:
                self.fields["target_material"].queryset = Material.objects.filter(
                    is_active=True, project_id=destination.project_id,
                ).select_related("unit")

    def clean(self):
        values = super().clean()
        if self.errors:
            return values
        if values["movement_type"] == StockMovementType.TRANSFER:
            material, target, equivalent = values["material"], values["target_location"], values["target_material"]
            if not target:
                self.add_error("target_location", "Selecione o almoxarifado de destino.")
            elif material.project_id and material.project_id != target.project_id and not equivalent:
                self.add_error("target_material", "Selecione o cadastro equivalente no catálogo do destino.")
            elif equivalent and equivalent.unit_id != material.unit_id:
                self.add_error("target_material", "Os materiais precisam usar a mesma unidade de estoque.")
        return values


class WarehouseForm(forms.Form):
    warehouse = forms.ModelChoiceField(label="Almoxarifado padrão para obra com um único local", queryset=StockLocation.objects.none())

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = warehouses(project)


class RuleForm(forms.ModelForm):
    class Meta:
        model = MeasurementStockRule
        fields = ("item", "action", "material", "factor")
        labels = {"item": "Item da EAP", "action": "Movimento na medição", "factor": "Unidades de estoque por unidade medida"}

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item"].queryset = BudgetItem.objects.filter(project=project, is_active=True)
        self.fields["material"].queryset = Material.objects.filter(project=project, is_active=True)


class MaterialWarehouseForm(forms.Form):
    material = forms.ModelChoiceField(label="Material", queryset=Material.objects.none())
    warehouse = forms.ModelChoiceField(label="Almoxarifado da medição", queryset=StockLocation.objects.none())

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = Material.objects.filter(project=project, is_active=True).order_by("name")
        self.fields["warehouse"].queryset = warehouses(project).order_by("name")


@transaction.atomic
def _manual_movement(project, values, user):
    origin, target = values["location"], values["target_location"]
    ids = [origin.pk] + ([target.pk] if target else [])
    locked = {location.pk: location for location in StockLocation.objects.select_for_update().filter(
        pk__in=ids, is_active=True,
    ).order_by("pk")}
    if len(locked) != len(set(ids)) or locked[origin.pk].project_id != project.pk:
        raise ValidationError("Almoxarifado indisponível para a movimentação.")
    request_id = values["request_id"]
    previous = StockMovement.objects.filter(project_operation_id=request_id).first()
    if previous:
        if previous.location_id != origin.pk or previous.created_by_id != user.pk:
            raise ValidationError("Identificador de movimentação já utilizado.")
        return previous
    material, quantity = values["material"], values["quantity"]
    if target:
        quantity = validate_stock_transfer(
            material=material,
            origin=locked[origin.pk],
            destination=locked[target.pk],
            quantity=quantity,
            target_material=values["target_material"],
        )
    return register_stock_movement(
        material=material, location=locked[origin.pk], movement_type=values["movement_type"], quantity=quantity,
        target_location=locked[target.pk] if target else None, target_material=values["target_material"],
        note=values["note"], project_operation_id=request_id, created_by=user,
    )


@rbac_required("stock.view_stockbalance")
@require_http_methods(["GET", "POST"])
def project_stock_view(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    configuration = ProjectStockSettings.objects.select_related("warehouse").filter(project=project).first()
    action = request.POST.get("action")
    can_move = request.user.has_perm("stock.add_stockmovement")
    can_configure = request.user.has_perm("stock.change_stocklocation")
    if (action in {"movement", "retry"} and not can_move) or (
        action in {"warehouse", "rule", "material_warehouse"} and not can_configure
    ):
        raise PermissionDenied()
    movement = MovementForm(request.POST if action == "movement" else None, prefix="movement", project=project)
    warehouse = WarehouseForm(
        request.POST if action == "warehouse" else None, prefix="warehouse", project=project,
        initial={"warehouse": configuration.warehouse if configuration else None},
    )
    selected_rule = (
        MeasurementStockRule.objects.filter(item__project=project, item_id=request.POST.get("rule-item")).first()
        if action == "rule" and request.POST.get("rule-item", "").isdecimal() else None
    )
    rule = RuleForm(request.POST if action == "rule" else None, prefix="rule", project=project, instance=selected_rule)
    material_warehouse = MaterialWarehouseForm(
        request.POST if action == "material_warehouse" else None, prefix="material_warehouse", project=project,
    )
    if action == "movement" and movement.is_valid():
        try:
            _manual_movement(project, movement.cleaned_data, request.user)
        except ValidationError as exc:
            movement.add_error(None, exc)
        else:
            messages.success(request, "Movimentação registrada no estoque da obra.")
            return redirect("stock:project_stock", project_id=project.pk)
    if action == "warehouse" and warehouse.is_valid():
        with transaction.atomic():
            location = warehouse.cleaned_data["warehouse"]
            location.application_issues_enabled = True
            location.save(update_fields=["application_issues_enabled"])
            ProjectStockSettings.objects.update_or_create(project=project, defaults={"warehouse": location})
        messages.success(request, "Integração da obra configurada.")
        return redirect("stock:project_stock", project_id=project.pk)
    if action == "rule" and rule.is_valid():
        rule.save()
        messages.success(request, "Regra de estoque salva.")
        return redirect("stock:project_stock", project_id=project.pk)
    if action == "material_warehouse" and material_warehouse.is_valid():
        MaterialMeasurementWarehouse.objects.update_or_create(
            material=material_warehouse.cleaned_data["material"],
            defaults={"warehouse": material_warehouse.cleaned_data["warehouse"]},
        )
        messages.success(request, "Almoxarifado do material salvo.")
        return redirect("stock:project_stock", project_id=project.pk)

    pending = MeasurementStockPosting.objects.filter(line__period__project=project).exclude(
        pending_reason="",
    ).exclude(line__period__workflow_status=WorkflowStatus.CANCELLED).select_related(
        "line__item", "line__period", "material",
    ).order_by("line__period_id", "line_id")
    if action == "retry":
        identifier = request.POST.get("posting", "")
        if not identifier.isdecimal():
            raise PermissionDenied()
        posting = get_object_or_404(pending, pk=identifier)
        outcome = synchronize_measurement_stock(posting.line, user=request.user, allow_closed=True)
        if outcome and not outcome.pending_reason:
            messages.success(request, "Movimentação da medição conciliada.")
        else:
            messages.warning(request, "A movimentação da medição continua pendente.")
        return redirect("stock:project_stock", project_id=project.pk)
    return render(request, "stock/project/home.html", {
        "project": project, "configuration": configuration, "movement_form": movement, "warehouse_form": warehouse,
        "rule_form": rule, "pending": pending, "can_move": can_move, "can_configure": can_configure,
        "material_warehouse_form": material_warehouse,
        "material_warehouses": MaterialMeasurementWarehouse.objects.filter(
            material__project=project, material__is_active=True,
        ).select_related("material", "warehouse").order_by("material__name"),
        "balances": _project_balance_rows(project),
        "rules": MeasurementStockRule.objects.filter(item__project=project).select_related("item", "material"),
        "periods": project.measurement_periods.order_by("-number")[:30],
        "can_link": can_move and request.user.has_perm("billing.change_measurementperiod"),
    })


@rbac_required("stock.view_stockbalance")
@require_safe
def project_stock_balances_view(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    filter_form = BalanceFilterForm(request.GET, project=project)
    balances = []
    has_filters = False
    if filter_form.is_valid():
        location = filter_form.cleaned_data["stock_location"]
        material_name = filter_form.cleaned_data["material_name"]
        stock_kind = filter_form.cleaned_data["stock_kind"]
        balances = _project_balance_rows(
            project, stock_location=location.pk if location else None, material_name=material_name, stock_kind=stock_kind,
        )
        has_filters = bool(location or material_name or stock_kind)
    return render(request, "stock/project/balances.html", {
        "project": project, "balances": balances, "filter_form": filter_form, "has_filters": has_filters,
    })


@rbac_required("stock.view_stockbalance")
def project_stock_report_view(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    return render(request, "stock/project/report.html", {
        "project": project, "balances": _project_balance_rows(project),
        "movements": get_stock_movements_report({"project_id": project.pk})["rows"],
    })


@rbac_required("stock.view_stockbalance")
@require_safe
def project_price_history_view(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    material_name = (request.GET.get("material_name") or "").strip()
    supplier = (request.GET.get("supplier") or "").strip()
    overview = get_price_history_overview(
        project=project,
        user=request.user,
        material_name=material_name,
        supplier=supplier,
    )
    return render(
        request,
        "stock/price_history/index.html",
        {
            "project": project,
            "overview": overview,
            "material_name": material_name,
            "supplier": supplier,
            "has_filters": bool(material_name or supplier),
            "clear_url_name": "stock:project_price_history",
            "back_url_name": "stock:project_stock",
        },
    )


@rbac_required("stock.view_stockbalance")
@require_safe
def project_material_price_history_view(request, project_id, material_id):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    material = get_object_or_404(
        Material.objects.select_related("unit", "project"),
        pk=material_id,
        project=project,
    )
    history = get_material_price_history(material, project_id=project.pk)
    return render(
        request,
        "stock/price_history/detail.html",
        {
            "project": project,
            "material": material,
            "history": history,
        },
    )
