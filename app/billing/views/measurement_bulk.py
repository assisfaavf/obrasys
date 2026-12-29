from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render

from billing.forms import (
    BulkContractedLineCommonForm,
    BulkContractedLineItemFormSet,
    EnvironmentMaterialApplicationForm,
)
from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    PredefinedEnvironment,
    PredefinedEnvironmentDiscipline,
    WorkflowStatus,
)
from billing.services.measurement_calc import _format_br_decimal, get_items_cumulative_map
from billing.services.measurement_lines import add_or_merge_contracted_line
from billing.views.helpers import _parse_positive_int
from core.permissions import ensure_project_access, rbac_required


def _build_bulk_item_balance_meta(period: MeasurementPeriod, items) -> dict[str, dict[str, str]]:
    item_list = list(items)
    if not item_list:
        return {}
    item_ids = [item.id for item in item_list]
    previous_by_item = get_items_cumulative_map(period.project, item_ids, period.number - 1)

    in_period_rows = (
        MeasurementLine.objects.filter(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item_id__in=item_ids,
        )
        .values("item_id")
        .annotate(
            total_qty=Coalesce(
                Sum(
                    ExpressionWrapper(
                        F("qty_period") - Coalesce(F("excess_qty"), Value(Decimal("0"))),
                        output_field=DecimalField(max_digits=14, decimal_places=3),
                    )
                ),
                Decimal("0"),
            )
        )
    )
    in_period_by_item = {row["item_id"]: (row["total_qty"] or Decimal("0")) for row in in_period_rows}

    balance_meta: dict[str, dict[str, str]] = {}
    for item in item_list:
        contracted = item.qty_contracted or Decimal("0")
        previous = previous_by_item.get(item.id, Decimal("0"))
        in_period = in_period_by_item.get(item.id, Decimal("0"))
        consumed = previous + in_period
        available = max(contracted - consumed, Decimal("0"))
        balance_meta[str(item.id)] = {
            "eap_code": item.eap_code,
            "description": item.description,
            "unit": item.unit.code if item.unit_id else "",
            "contracted": str(contracted),
            "consumed": str(consumed),
            "available": str(available),
        }
    return balance_meta


def _validate_bulk_excess_requirements(
    *,
    common_form,
    item_formset,
    balance_meta: dict[str, dict[str, str]],
) -> bool:
    shared_justification = (common_form.cleaned_data.get("excess_justification") or "").strip()
    all_valid = True
    for item_form in item_formset.valid_item_forms():
        item = item_form.cleaned_data["item"]
        qty_period = item_form.cleaned_data["qty_period"]
        meta = balance_meta.get(str(item.id))
        available = Decimal(meta["available"]) if meta else Decimal("0")
        excess_qty = max(qty_period - available, Decimal("0"))
        row_justification = (item_form.cleaned_data.get("excess_justification") or "").strip()
        effective_justification = row_justification or shared_justification
        if excess_qty > 0 and not effective_justification:
            unit_code = (meta["unit"] if meta else (item.unit.code if item.unit_id else "")).strip()
            unit_suffix = f" {unit_code}" if unit_code else ""
            item_form.add_error(
                "excess_justification",
                (
                    f"{item.eap_code} - {item.description}: quantidade "
                    f"{_format_br_decimal(qty_period, 2)}{unit_suffix} ultrapassa o saldo contratual disponivel "
                    f"({_format_br_decimal(available, 2)}{unit_suffix}; excedente de "
                    f"{_format_br_decimal(excess_qty, 2)}{unit_suffix}). "
                    f"Informe a justificativa nesta linha ou no campo geral."
                ),
            )
            all_valid = False
    return all_valid


@rbac_required("billing.add_measurementline")
def measurement_bulk_materials_add_view(request, measurement_id: int):
    import billing.views as billing_views

    period = get_object_or_404(MeasurementPeriod.objects.select_related("project"), pk=measurement_id)
    ensure_project_access(request.user, period.project)

    if period.workflow_status != WorkflowStatus.DRAFT:
        messages.error(request, "Periodo nao esta em DRAFT.")
        return redirect("billing:measurement_detail", measurement_id=period.id)

    if request.method == "POST":
        common_form = BulkContractedLineCommonForm(request.POST, period=period, prefix="bulk")
        item_formset = BulkContractedLineItemFormSet(request.POST, period=period, prefix="items")
        bulk_item_balances = _build_bulk_item_balance_meta(period, item_formset._items_list)
        if common_form.is_valid() and item_formset.is_valid() and _validate_bulk_excess_requirements(
            common_form=common_form,
            item_formset=item_formset,
            balance_meta=bulk_item_balances,
        ):
            shared_justification = (common_form.cleaned_data.get("excess_justification") or "").strip()
            try:
                with transaction.atomic():
                    created_count = 0
                    for item_form in item_formset.valid_item_forms():
                        row_justification = (
                            (item_form.cleaned_data.get("excess_justification") or "").strip()
                            or shared_justification
                        )
                        add_or_merge_contracted_line(
                            period=period,
                            item=item_form.cleaned_data["item"],
                            location=common_form.cleaned_data.get("location"),
                            qty_period=item_form.cleaned_data["qty_period"],
                            application_date=common_form.cleaned_data.get("application_date"),
                            application_reference=common_form.cleaned_data.get("application_reference", ""),
                            note=common_form.cleaned_data.get("note", ""),
                            excess_justification=row_justification,
                            use_additional_materials=False,
                            created_by=request.user,
                            defer_rebuild=True,
                        )
                        created_count += 1
                    if created_count > 0:
                        billing_views.rebuild_generated_additional_lines(period=period, created_by=request.user)
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            else:
                label = "material foi adicionado" if created_count == 1 else "materiais foram adicionados"
                messages.success(request, f"{created_count} {label} a medicao com sucesso.")
                return redirect("billing:measurement_detail", measurement_id=period.id)
    else:
        common_form = BulkContractedLineCommonForm(period=period, prefix="bulk")
        item_formset = BulkContractedLineItemFormSet(period=period, prefix="items")
        bulk_item_balances = _build_bulk_item_balance_meta(period, item_formset._items_list)

    return render(
        request,
        "billing/measurement_bulk_materials_form.html",
        {
            "period": period,
            "common_form": common_form,
            "item_formset": item_formset,
            "bulk_item_balances": bulk_item_balances,
            "today_iso": billing_views.timezone.localdate().isoformat(),
        },
    )


@rbac_required("billing.add_measurementline")
def measurement_environment_materials_add_view(request, measurement_id: int):
    import billing.views as billing_views

    period = get_object_or_404(MeasurementPeriod.objects.select_related("project"), pk=measurement_id)
    ensure_project_access(request.user, period.project)

    if period.workflow_status != WorkflowStatus.DRAFT:
        messages.error(request, "Periodo nao esta em DRAFT.")
        return redirect("billing:measurement_detail", measurement_id=period.id)

    selected_environment = None
    selected_discipline = None
    initial_items = []

    if request.method == "POST":
        common_form = EnvironmentMaterialApplicationForm(request.POST, period=period, prefix="env")
        item_formset = BulkContractedLineItemFormSet(request.POST, period=period, prefix="items")
        bulk_item_balances = _build_bulk_item_balance_meta(period, item_formset._items_list)
        if common_form.is_valid() and item_formset.is_valid() and _validate_bulk_excess_requirements(
            common_form=common_form,
            item_formset=item_formset,
            balance_meta=bulk_item_balances,
        ):
            environment = common_form.cleaned_data["environment"]
            discipline = common_form.cleaned_data["environment_discipline"]
            shared_justification = (common_form.cleaned_data.get("excess_justification") or "").strip()
            try:
                with transaction.atomic():
                    if not PredefinedEnvironmentDiscipline.objects.filter(
                        pk=discipline.pk,
                        environment=environment,
                        environment__project=period.project,
                        environment__is_active=True,
                        is_active=True,
                        materials__is_active=True,
                    ).exists():
                        raise ValidationError("O padrao selecionado foi alterado. Carregue os materiais novamente.")

                    created_count = 0
                    for item_form in item_formset.valid_item_forms():
                        row_justification = (
                            (item_form.cleaned_data.get("excess_justification") or "").strip()
                            or shared_justification
                        )
                        add_or_merge_contracted_line(
                            period=period,
                            item=item_form.cleaned_data["item"],
                            location=common_form.cleaned_data.get("location"),
                            qty_period=item_form.cleaned_data["qty_period"],
                            application_date=common_form.cleaned_data.get("application_date"),
                            application_reference=common_form.cleaned_data.get("application_reference", ""),
                            note=common_form.cleaned_data.get("note", ""),
                            excess_justification=row_justification,
                            use_additional_materials=False,
                            created_by=request.user,
                            defer_rebuild=True,
                        )
                        created_count += 1
                    if created_count > 0:
                        billing_views.rebuild_generated_additional_lines(period=period, created_by=request.user)
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            else:
                if created_count == 1:
                    messages.success(request, f"1 material do ambiente {environment.name} foi adicionado a medicao.")
                else:
                    messages.success(
                        request,
                        (
                            f"{created_count} materiais do ambiente {environment.name}, "
                            f"disciplina {discipline.discipline.name}, foram adicionados a medicao."
                        ),
                    )
                return redirect("billing:measurement_detail", measurement_id=period.id)
    else:
        environment_id = _parse_positive_int(request.GET.get("environment") or request.GET.get("env-environment"))
        discipline_id = _parse_positive_int(
            request.GET.get("environment_discipline") or request.GET.get("env-environment_discipline")
        )
        if environment_id:
            selected_environment = PredefinedEnvironment.objects.filter(
                pk=environment_id,
                project=period.project,
                is_active=True,
            ).first()
        if selected_environment and discipline_id:
            selected_discipline = PredefinedEnvironmentDiscipline.objects.filter(
                pk=discipline_id,
                environment=selected_environment,
                is_active=True,
            ).first()

        initial = {}
        if selected_environment:
            initial["environment"] = selected_environment
            initial["application_reference"] = selected_environment.name
        if selected_discipline:
            initial["environment_discipline"] = selected_discipline
            initial_items = [
                {
                    "item": material.item,
                    "qty_period": material.default_quantity,
                }
                for material in selected_discipline.materials.select_related("item")
                .filter(is_active=True, item__is_active=True)
                .order_by("order_index", "item__eap_code", "id")
            ]
        common_form = EnvironmentMaterialApplicationForm(period=period, prefix="env", initial=initial)
        item_formset = BulkContractedLineItemFormSet(period=period, prefix="items", initial=initial_items)
        bulk_item_balances = _build_bulk_item_balance_meta(period, item_formset._items_list)

    return render(
        request,
        "billing/measurement_environment_materials_form.html",
        {
            "period": period,
            "common_form": common_form,
            "item_formset": item_formset,
            "bulk_item_balances": bulk_item_balances,
            "today_iso": billing_views.timezone.localdate().isoformat(),
        },
    )
