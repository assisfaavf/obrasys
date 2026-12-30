from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.shortcuts import get_object_or_404, redirect, render

from billing.forms import (
    ContractedLineAddForm,
    ExtraLineForm,
    MeasurementDueDateForm,
    MeasurementPeriodForm,
    SettlementForm,
    SupplyLineAddForm,
)
from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    PredefinedEnvironment,
    WorkflowStatus,
)
from billing.services.measurement_calc import (
    COLLECTIBLE_WORKFLOW_STATUSES,
    compute_incc_factor,
    compute_indexed_total,
    compute_period_totals,
    finalize_period,
    get_items_cumulative_map,
    refresh_period_excess,
    update_financial_status,
)
from billing.services.measurement_lines import add_or_merge_contracted_line
from billing.services.workflow import transition_measurement_status
from billing.views.helpers import (
    WORKFLOW_ACTIONS,
    WORKFLOW_NOTE_FIELDS,
    _build_additional_materials_map,
)
from core.models import Project
from core.permissions import ensure_project_access, rbac_required
from exports.models import ExportStatus
from pricing.models import AdjustmentApplyTo
from stock.models import MeasurementStockPosting
from utils.paths import get_template_path


@rbac_required("billing.add_measurementperiod")
def measurement_new_view(request, project_id: int):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)

    if request.method == "POST":
        form = MeasurementPeriodForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                locked_project = Project.objects.select_for_update().get(pk=project.pk)
                next_number = (
                    MeasurementPeriod.objects.filter(project=locked_project).aggregate(max_number=Max("number"))[
                        "max_number"
                    ]
                    or 0
                ) + 1
                period = form.save(commit=False)
                period.project = locked_project
                period.number = next_number
                period.save()
            messages.success(request, f"Mediacao {period.number} criada.")
            return redirect("billing:measurement_detail", measurement_id=period.id)
    else:
        form = MeasurementPeriodForm()

    return render(
        request,
        "billing/measurement_new.html",
        {
            "project": project,
            "form": form,
        },
    )


def _handle_measurement_detail_post(request, period: MeasurementPeriod, *, is_draft: bool, forms_state: dict):
    import billing.views as billing_views

    action = request.POST.get("action")

    if action == "add_settlement":
        if not request.user.has_perm("billing.add_measurementsettlement"):
            raise PermissionDenied("Você não possui permissão para registrar pagamentos/abatimentos.")
    elif action == "update_due_date":
        if not (
            request.user.has_perm("billing.change_measurementperiod")
            or request.user.has_perm("billing.add_measurementsettlement")
        ):
            raise PermissionDenied("Você não possui permissão para alterar a data de vencimento.")
    elif action in {
        "update_period",
        "add_contracted",
        "add_supply",
        "add_extra",
        "finalize",
        "recalc",
        *WORKFLOW_ACTIONS.keys(),
    }:
        if not request.user.has_perm("billing.change_measurementperiod"):
            raise PermissionDenied("Você não possui permissão para alterar esta medição.")

    if action == "update_period":
        if not is_draft:
            messages.error(request, "Periodo nao esta em DRAFT.")
            return redirect("billing:measurement_detail", measurement_id=period.id)
        period_form = MeasurementPeriodForm(request.POST, instance=period, prefix="period")
        forms_state["period_form"] = period_form
        if period_form.is_valid():
            period_form.save()
            update_financial_status(period.id)
            messages.success(request, "Dados da medicao atualizados.")
            return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action == "update_due_date":
        if period.workflow_status == WorkflowStatus.CANCELLED:
            messages.error(request, "Nao e possivel alterar o vencimento de uma medicao cancelada.")
            return redirect("billing:measurement_detail", measurement_id=period.id)
        due_date_form = MeasurementDueDateForm(request.POST, instance=period, prefix="due")
        forms_state["due_date_form"] = due_date_form
        if due_date_form.is_valid():
            due_date_form.save()
            update_financial_status(period.id)
            messages.success(request, "Data de vencimento atualizada.")
            return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action in {"add_contracted", "add_supply"}:
        if not is_draft:
            messages.error(request, "Periodo nao esta em DRAFT.")
            return redirect("billing:measurement_detail", measurement_id=period.id)
        if action == "add_supply":
            line_form = SupplyLineAddForm(request.POST, period=period, prefix="supply")
            forms_state["supply_form"] = line_form
        else:
            line_form = ContractedLineAddForm(request.POST, period=period, prefix="contracted")
            forms_state["contracted_form"] = line_form
        if line_form.is_valid():
            data = line_form.cleaned_data
            try:
                _, merged = add_or_merge_contracted_line(
                    period=period,
                    item=data["item"],
                    location=data.get("location"),
                    qty_period=data["qty_period"],
                    application_date=data.get("application_date"),
                    application_reference=data.get("application_reference", ""),
                    note=data.get("note", ""),
                    excess_justification=data.get("excess_justification", ""),
                    use_additional_materials=data.get("use_additional_materials", False),
                    created_by=request.user,
                )
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            else:
                if action == "add_supply":
                    messages.success(request, "Insumo lançado na medição.")
                elif merged:
                    messages.success(request, "Quantidade somada a linha existente.")
                else:
                    messages.success(request, "Linha contratada adicionada.")
                return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action == "add_extra":
        if not is_draft:
            messages.error(request, "Periodo nao esta em DRAFT.")
            return redirect("billing:measurement_detail", measurement_id=period.id)
        extra_form = ExtraLineForm(request.POST, period=period, prefix="extra")
        forms_state["extra_form"] = extra_form
        if extra_form.is_valid():
            extra_form.save(commit=False).save(stock_user=request.user)
            messages.success(request, "Linha extra adicionada.")
            return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action == "finalize":
        if not is_draft:
            messages.error(request, "Periodo nao esta em DRAFT.")
            return redirect("billing:measurement_detail", measurement_id=period.id)
        try:
            finalized_period = finalize_period(period.id, request.user)
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        else:
            snapshot_export, _ = billing_views.generate_sienge_snapshot(
                finalized_period.id,
                created_by=request.user,
            )
            messages.success(
                request,
                "Mediacao finalizada com sucesso. O Sienge Mestre pode ser atualizado sob demanda na pagina da obra.",
            )
            if snapshot_export.status != ExportStatus.OK:
                messages.warning(
                    request,
                    "A medicao foi finalizada, mas houve falha ao gerar o snapshot Sienge.",
                )
        return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action in WORKFLOW_ACTIONS:
        if action == "workflow_reopen_finalized" and request.POST.get("confirm_reopen") != "on":
            messages.error(request, "Confirme a reabertura da medicao finalizada.")
            return redirect("billing:measurement_detail", measurement_id=period.id)

        note_field = WORKFLOW_NOTE_FIELDS[action]
        note = request.POST.get(note_field, "")
        try:
            updated_period = transition_measurement_status(
                period,
                WORKFLOW_ACTIONS[action],
                user=request.user,
                note=note,
            )
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
        else:
            messages.success(request, f"Status atualizado para {updated_period.workflow_status}.")
        return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action == "add_settlement":
        settlement_form = SettlementForm(request.POST, prefix="settlement")
        forms_state["settlement_form"] = settlement_form
        if settlement_form.is_valid():
            settlement = settlement_form.save(commit=False)
            settlement.period = period
            try:
                settlement.save()
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            else:
                messages.success(request, "Pagamento/abatimento registrado.")
            return redirect("billing:measurement_detail", measurement_id=period.id)

    elif action == "recalc":
        if is_draft:
            billing_views.rebuild_generated_additional_lines(period=period, created_by=request.user)
            refresh_period_excess(period.id)
        update_financial_status(period.id)
        messages.success(request, "Recalculo concluido.")
        return redirect("billing:measurement_detail", measurement_id=period.id)

    return None


@rbac_required("billing.view_measurementperiod")
def measurement_detail_view(request, measurement_id: int):
    import billing.views as billing_views

    period = get_object_or_404(MeasurementPeriod.objects.select_related("project"), pk=measurement_id)
    ensure_project_access(request.user, period.project)
    if period.workflow_status in COLLECTIBLE_WORKFLOW_STATUSES:
        update_financial_status(period.id)
        period.refresh_from_db(fields=["financial_status"])
    is_draft = period.workflow_status == WorkflowStatus.DRAFT
    boletim_template_available = True
    boletim_template_error = ""
    sienge_template_available = True
    sienge_template_error = ""
    pdf_template_available = True
    pdf_template_error = ""
    try:
        get_template_path("boletim_template.xlsx")
    except FileNotFoundError:
        boletim_template_available = False
        boletim_template_error = "Template ausente: assets/templates/boletim_template.xlsx."
    try:
        get_template_path("sienge_template.xlsx")
    except FileNotFoundError:
        sienge_template_available = False
        sienge_template_error = "Template ausente: assets/templates/sienge_template.xlsx."
    try:
        get_template_path("modelo_boletim_landscape.docx")
    except FileNotFoundError:
        pdf_template_available = False
        pdf_template_error = "Template ausente: assets/templates/modelo_boletim_landscape.docx."

    forms_state = {
        "period_form": MeasurementPeriodForm(instance=period, prefix="period"),
        "due_date_form": MeasurementDueDateForm(instance=period, prefix="due"),
        "contracted_form": ContractedLineAddForm(period=period, prefix="contracted"),
        "supply_form": SupplyLineAddForm(period=period, prefix="supply"),
        "extra_form": ExtraLineForm(period=period, prefix="extra"),
        "settlement_form": SettlementForm(prefix="settlement"),
    }

    if request.method == "POST":
        response = _handle_measurement_detail_post(request, period, is_draft=is_draft, forms_state=forms_state)
        if response is not None:
            return response

    contracted_form = forms_state["contracted_form"]
    lines = list(
        period.lines.select_related(
            "item__discipline",
            "item__unit",
            "location",
            "extra_unit",
        ).order_by("id")
    )
    contracted_lines = [line for line in lines if line.line_kind == MeasurementLineKind.CONTRACTED]
    extra_lines = [line for line in lines if line.line_kind == MeasurementLineKind.EXTRA]

    contracted_effective_by_line: dict[int, Decimal] = {}
    contracted_excess_by_line: dict[int, Decimal] = {}
    period_effective_qty_by_item: dict[int, Decimal] = {}

    contracted_lines_by_item: dict[int, list[MeasurementLine]] = {}
    for line in contracted_lines:
        if line.item_id:
            contracted_lines_by_item.setdefault(line.item_id, []).append(line)

    contracted_items = list(contracted_form.fields["item"].queryset)
    cumulative_item_ids = set(contracted_lines_by_item.keys()) | {item.id for item in contracted_items}
    previous_by_item = get_items_cumulative_map(
        period.project,
        cumulative_item_ids,
        period.number - 1,
    )

    for item_id, item_lines in contracted_lines_by_item.items():
        first_line = item_lines[0]
        previous = previous_by_item.get(item_id, Decimal("0"))
        contracted_qty = (first_line.item.qty_contracted or Decimal("0")) if first_line.item else Decimal("0")
        remaining = contracted_qty - previous
        total_effective = Decimal("0")

        for line in sorted(item_lines, key=lambda current: current.id):
            qty_period = line.qty_period or Decimal("0")
            available = max(remaining, Decimal("0"))
            effective_qty = min(qty_period, available)
            excess_qty = max(qty_period - effective_qty, Decimal("0"))
            remaining -= effective_qty
            total_effective += effective_qty
            contracted_effective_by_line[line.id] = effective_qty
            contracted_excess_by_line[line.id] = excess_qty

        period_effective_qty_by_item[item_id] = total_effective

    contracted_line_stats = []
    for line in contracted_lines:
        if not line.item_id:
            continue
        effective_qty = contracted_effective_by_line.get(line.id, Decimal("0"))
        excess_qty = contracted_excess_by_line.get(line.id, Decimal("0"))
        previous = previous_by_item.get(line.item_id, Decimal("0"))
        accumulated = previous + period_effective_qty_by_item.get(line.item_id, Decimal("0"))
        contracted_qty = line.item.qty_contracted or Decimal("0")
        balance = contracted_qty - accumulated
        percent = (accumulated / contracted_qty * Decimal("100")) if contracted_qty > 0 else Decimal("0")
        unit_price = (line.item.pu_material or Decimal("0")) + (line.item.pu_labor or Decimal("0"))
        contracted_line_stats.append(
            {
                "line": line,
                "effective_qty": effective_qty,
                "excess_qty": excess_qty,
                "previous": previous,
                "accumulated": accumulated,
                "balance": balance,
                "percent": percent,
                "period_value": effective_qty * unit_price,
                "excess_value": excess_qty * unit_price,
            }
        )

    contracted_item_balances: dict[str, str] = {}
    for item in contracted_items:
        previous = previous_by_item.get(item.id, Decimal("0"))
        consumed_in_period = period_effective_qty_by_item.get(item.id, Decimal("0"))
        saldo_antes = (item.qty_contracted or Decimal("0")) - previous - consumed_in_period
        contracted_item_balances[str(item.id)] = str(max(saldo_antes, Decimal("0")))

    contracted_item_additional_materials = _build_additional_materials_map(contracted_items)
    has_active_predefined_environments = (
        PredefinedEnvironment.objects.filter(
            project=period.project,
            is_active=True,
            disciplines__is_active=True,
            disciplines__materials__is_active=True,
            disciplines__materials__item__is_active=True,
        )
        .distinct()
        .exists()
    )

    settlements = period.settlements.order_by("event_date", "id")
    workflow_history = period.workflow_history.select_related("changed_by").all()

    total_material, total_labor, total_total = compute_period_totals(period.id)
    indexed_preview = total_total
    incc_data = {
        "code": "",
        "base_month": None,
        "ref_month": None,
        "factor": Decimal("1.0"),
        "apply_to": AdjustmentApplyTo.TOTAL,
    }
    incc_error = ""
    try:
        incc_data = compute_incc_factor(period.project, period.ref_month)
        indexed_preview = compute_indexed_total(
            total_material=total_material,
            total_labor=total_labor,
            apply_to=incc_data["apply_to"],
            factor=incc_data["factor"],
        )
    except ValidationError as exc:
        incc_error = "; ".join(exc.messages)

    return render(
        request,
        "billing/measurement_detail.html",
        {
            "period": period,
            "is_draft": is_draft,
            "stock_pending_count": MeasurementStockPosting.objects.filter(line__period=period)
            .exclude(pending_reason="")
            .count(),
            "boletim_template_available": boletim_template_available,
            "boletim_template_error": boletim_template_error,
            "pdf_template_available": pdf_template_available,
            "pdf_template_error": pdf_template_error,
            "can_export_pdf": period.workflow_status not in {WorkflowStatus.DRAFT, WorkflowStatus.CANCELLED},
            "sienge_template_available": sienge_template_available,
            "sienge_template_error": sienge_template_error,
            "period_form": forms_state["period_form"],
            "due_date_form": forms_state["due_date_form"],
            "can_edit_due_date": (
                request.user.has_perm("billing.change_measurementperiod")
                or request.user.has_perm("billing.add_measurementsettlement")
            ),
            "contracted_form": contracted_form,
            "supply_form": forms_state["supply_form"],
            "extra_form": forms_state["extra_form"],
            "settlement_form": forms_state["settlement_form"],
            "line_groups": (
                ("Linhas contratadas", False, [row for row in contracted_line_stats if not row["line"].item.is_supply]),
                ("Insumos medidos", True, [row for row in contracted_line_stats if row["line"].item.is_supply]),
            ),
            "contracted_item_balances": contracted_item_balances,
            "contracted_item_additional_materials": contracted_item_additional_materials,
            "has_active_predefined_environments": has_active_predefined_environments,
            "extra_lines": extra_lines,
            "settlements": settlements,
            "workflow_history": workflow_history,
            "can_reopen_finalized": request.user.has_perm("billing.change_measurementperiod"),
            "total_material": total_material,
            "total_labor": total_labor,
            "total_total": total_total,
            "indexed_preview": indexed_preview,
            "incc_data": incc_data,
            "incc_error": incc_error,
            "today_iso": billing_views.timezone.localdate().isoformat(),
        },
    )
