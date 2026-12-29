from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render

from billing.forms import (
    ContractedLineEditForm,
    ExtraLineForm,
    MeasurementLineHistoryEditForm,
)
from billing.models import (
    MeasurementLine,
    MeasurementLineHistory,
    MeasurementLineKind,
    WorkflowStatus,
)
from billing.services.measurement_lines import (
    update_contracted_line,
    update_history_entry,
)
from billing.views.helpers import _build_additional_materials_map
from core.permissions import ensure_project_access, rbac_required


@rbac_required("billing.change_measurementline")
def measurement_line_edit_view(request, line_id: int):
    line = get_object_or_404(MeasurementLine.objects.select_related("period", "item"), pk=line_id)
    period = line.period
    ensure_project_access(request.user, period.project_id)

    if period.workflow_status != WorkflowStatus.DRAFT:
        messages.error(request, "Periodo nao esta em DRAFT.")
        return redirect("billing:measurement_detail", measurement_id=period.id)

    if line.line_kind == MeasurementLineKind.EXTRA:
        form_class = ExtraLineForm
        title = "Editar linha extra"
    elif line.is_generated_additional:
        form_class = None
        title = "Detalhe do material adicional"
    else:
        form_class = ContractedLineEditForm
        title = "Editar linha contratada"

    if request.method == "POST":
        if line.is_generated_additional:
            messages.error(
                request,
                "Materiais adicionais gerados sao recalculados pelas linhas de origem.",
            )
            return redirect("billing:line_edit", line_id=line.id)
        form = form_class(request.POST, instance=line, period=period)
        if form.is_valid():
            try:
                if line.line_kind == MeasurementLineKind.EXTRA:
                    form.save(commit=False).save(stock_user=request.user)
                else:
                    update_contracted_line(
                        line=line,
                        item=form.cleaned_data["item"],
                        location=form.cleaned_data.get("location"),
                        qty_period=form.cleaned_data["qty_period"],
                        note=form.cleaned_data.get("note", ""),
                        excess_justification=form.cleaned_data.get("excess_justification", ""),
                        use_additional_materials=form.cleaned_data.get("use_additional_materials", False),
                        created_by=request.user,
                    )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Linha atualizada.")
                return redirect("billing:measurement_detail", measurement_id=period.id)
    elif form_class is not None:
        form = form_class(instance=line, period=period)
    else:
        form = None

    histories = line.histories.select_related("created_by", "source_rdo_entry__daily_log").order_by(
        "-application_date",
        "-created_at",
        "-id",
    )
    item_additional_materials = {}
    if line.line_kind == MeasurementLineKind.CONTRACTED and form is not None:
        item_additional_materials = _build_additional_materials_map(form.fields["item"].queryset)

    excess_info = None
    if line.line_kind == MeasurementLineKind.CONTRACTED and line.item_id and (line.excess_qty or Decimal("0")) > 0:
        unit_price = (line.item.pu_material or Decimal("0")) + (line.item.pu_labor or Decimal("0"))
        excess_info = {
            "excess_qty": line.excess_qty,
            "excess_value": line.excess_qty * unit_price,
            "justification": line.excess_justification,
        }

    return render(
        request,
        "billing/measurement_line_form.html",
        {
            "form": form,
            "histories": histories,
            "item_additional_materials": item_additional_materials,
            "excess_info": excess_info,
            "period": period,
            "line": line,
            "title": title,
        },
    )


@rbac_required("billing.delete_measurementline")
def measurement_line_delete_view(request, line_id: int):
    line = get_object_or_404(MeasurementLine.objects.select_related("period"), pk=line_id)
    period = line.period
    ensure_project_access(request.user, period.project_id)

    if line.is_generated_additional:
        messages.error(
            request,
            "Materiais adicionais gerados sao recalculados pelas linhas de origem e nao podem ser excluidos diretamente.",
        )
        return redirect("billing:measurement_detail", measurement_id=period.id)

    if request.method == "POST":
        try:
            line.delete()
            messages.success(request, "Linha removida.")
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        return redirect("billing:measurement_detail", measurement_id=period.id)

    return render(
        request,
        "billing/measurement_line_delete.html",
        {
            "line": line,
            "period": period,
        },
    )


@rbac_required("billing.change_measurementline")
def measurement_line_history_edit_view(request, history_id: int):
    history = get_object_or_404(
        MeasurementLineHistory.objects.select_related("line__period", "line__item"),
        pk=history_id,
    )
    line = history.line
    period = line.period
    ensure_project_access(request.user, period.project_id)

    if period.workflow_status != WorkflowStatus.DRAFT:
        messages.error(request, "Periodo nao esta em DRAFT.")
        return redirect("billing:line_edit", line_id=line.id)

    if history.is_generated_additional_entry or line.is_generated_additional:
        messages.error(
            request,
            "Historicos gerados automaticamente sao recalculados pelas linhas de origem.",
        )
        return redirect("billing:line_edit", line_id=line.id)

    if request.method == "POST":
        form = MeasurementLineHistoryEditForm(request.POST, instance=history)
        if form.is_valid():
            try:
                update_history_entry(
                    history=history,
                    quantity_added=form.cleaned_data["quantity_added"],
                    application_date=form.cleaned_data["application_date"],
                    application_reference=form.cleaned_data.get("application_reference", ""),
                    note=form.cleaned_data.get("note", ""),
                    uses_additional_materials=form.cleaned_data.get("uses_additional_materials", False),
                    created_by=request.user,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Lancamento historico atualizado.")
                return redirect("billing:line_edit", line_id=line.id)
    else:
        form = MeasurementLineHistoryEditForm(instance=history)

    return render(
        request,
        "billing/measurement_line_history_form.html",
        {
            "form": form,
            "history": history,
            "line": line,
            "period": period,
            "title": "Editar lancamento do historico",
        },
    )
