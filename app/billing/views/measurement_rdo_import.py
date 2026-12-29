from datetime import date

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render

from billing.models import MeasurementPeriod, WorkflowStatus
from billing.services.rdo_import import (
    build_rdo_import_preview,
    import_rdo_materials_to_measurement,
)
from core.permissions import ensure_project_access, rbac_required


def _parse_iso_date(raw_value: str | None, fallback: date) -> tuple[date, str | None]:
    value = (raw_value or "").strip()
    if not value:
        return fallback, None
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return fallback, "Informe uma data valida no formato AAAA-MM-DD."


@rbac_required(("billing.add_measurementline", "rdo.view_dailyworklog"))
def measurement_rdo_import_view(request, measurement_id: int):
    period = get_object_or_404(MeasurementPeriod.objects.select_related("project"), pk=measurement_id)
    ensure_project_access(request.user, period.project)

    if period.workflow_status != WorkflowStatus.DRAFT:
        messages.error(request, "Periodo nao esta em DRAFT.")
        return redirect("billing:measurement_detail", measurement_id=period.id)

    raw_start = request.POST.get("start_date") if request.method == "POST" else request.GET.get("start_date")
    raw_end = request.POST.get("end_date") if request.method == "POST" else request.GET.get("end_date")
    start_date, start_error = _parse_iso_date(raw_start, period.start_date)
    end_date, end_error = _parse_iso_date(raw_end, period.end_date)

    filter_errors: list[str] = []
    if start_error:
        filter_errors.append(f"Data inicial: {start_error}")
    if end_error:
        filter_errors.append(f"Data final: {end_error}")
    if not filter_errors and end_date < start_date:
        filter_errors.append("Data final deve ser maior ou igual a data inicial.")

    selected_group_keys: set[str] | None = None
    group_justifications: dict[str, str] = {}
    shared_excess_justification = ""
    application_reference = ""
    note = ""
    import_errors: list[str] = []

    if request.method == "POST" and not filter_errors:
        selected_groups = request.POST.getlist("selected_groups")
        selected_group_keys = set(selected_groups)
        shared_excess_justification = (request.POST.get("shared_excess_justification") or "").strip()
        application_reference = (request.POST.get("application_reference") or "").strip()
        note = (request.POST.get("note") or "").strip()

        selected_entry_ids: list[int] = []
        for group_key in selected_groups:
            group_justifications[group_key] = (
                request.POST.get(f"excess_justification_{group_key}") or ""
            ).strip()
            raw_ids = (request.POST.get(f"group_entries_{group_key}") or "").strip()
            for token in raw_ids.split(","):
                token = token.strip()
                if token.isdigit():
                    selected_entry_ids.append(int(token))

        if not selected_entry_ids:
            import_errors.append("Selecione ao menos um agrupamento de materiais do RDO para importar.")
        else:
            try:
                result = import_rdo_materials_to_measurement(
                    period=period,
                    entry_ids=selected_entry_ids,
                    user=request.user,
                    shared_excess_justification=shared_excess_justification,
                    group_excess_justifications=group_justifications,
                    application_reference=application_reference,
                    note=note,
                )
            except ValidationError as exc:
                import_errors.extend(exc.messages)
            else:
                imported = result["imported_entries"]
                skipped = result["skipped_entries"]
                affected = result["lines_affected"]
                if imported > 0:
                    entry_label = "apontamento do RDO importado" if imported == 1 else "apontamentos do RDO importados"
                    line_label = "linha atualizada" if affected == 1 else "linhas atualizadas"
                    msg = f"{imported} {entry_label} ({affected} {line_label})."
                    if skipped > 0:
                        msg += f" {skipped} apontamento(s) ja importado(s) anteriormente foram ignorados."
                    messages.success(request, msg)
                elif skipped > 0:
                    messages.info(
                        request,
                        f"Nenhum novo apontamento importado: os {skipped} item(ns) selecionados ja haviam sido importados anteriormente.",
                    )
                return redirect("billing:measurement_detail", measurement_id=period.id)

    preview = (
        build_rdo_import_preview(period, start_date=start_date, end_date=end_date)
        if not filter_errors
        else {
            "start_date": start_date,
            "end_date": end_date,
            "groups": [],
            "already_imported": [],
            "invalid_entries": [],
            "total_entries_in_range": 0,
            "eligible_entries_count": 0,
            "eligible_groups_count": 0,
            "already_imported_count": 0,
            "invalid_entries_count": 0,
            "excess_groups_count": 0,
        }
    )

    for group in preview["groups"]:
        key = group["group_key"]
        group["entry_ids_csv"] = ",".join(str(pk) for pk in group["entry_ids"])
        group["is_selected"] = True if selected_group_keys is None else (key in selected_group_keys)
        group["posted_excess_justification"] = group_justifications.get(key, "")

    return render(
        request,
        "billing/measurement_rdo_import.html",
        {
            "period": period,
            "start_date": start_date,
            "end_date": end_date,
            "filter_errors": filter_errors,
            "import_errors": import_errors,
            "preview": preview,
            "shared_excess_justification": shared_excess_justification,
            "application_reference": application_reference,
            "note": note,
        },
    )
