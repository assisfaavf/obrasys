from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Sum, Value
from django.db.models.functions import Coalesce

from billing.models import (
    MeasurementLine,
    MeasurementLineHistory,
    MeasurementLineKind,
    MeasurementPeriod,
    WorkflowStatus,
)
from billing.services.measurement_calc import _format_br_decimal, get_items_cumulative_map
from billing.services.measurement_lines import (
    add_or_merge_contracted_line,
    rebuild_generated_additional_lines,
)
from rdo.models import DailyWorkMaterialEntry
from stock.models import ProjectStockSettings

QTY_Q = Decimal("0.001")


def _q_qty(value: Decimal | None) -> Decimal:
    return (value or Decimal("0")).quantize(QTY_Q, rounding=ROUND_HALF_UP)


def make_rdo_group_key(item_id: int, location_id: int | None) -> str:
    return f"{item_id}:{location_id or 0}"


def _validate_rdo_entry_for_measurement(
    entry: DailyWorkMaterialEntry,
    *,
    project_id: int,
    has_stock_settings: bool,
) -> list[str]:
    reasons: list[str] = []
    if entry.quantity is None or entry.quantity <= 0:
        reasons.append("Quantidade inválida (deve ser maior que zero).")
    if not entry.item_id:
        reasons.append("Sem item do orçamento (EAP) vinculado no RDO.")
        return reasons
    if entry.item.project_id != project_id:
        reasons.append("Item do orçamento não pertence a esta obra.")
    if not entry.item.is_active:
        reasons.append("Item do orçamento está inativo.")
    if entry.location_id:
        if entry.location.project_id != project_id:
            reasons.append("Localização não pertence a esta obra.")
        elif not entry.location.is_active:
            reasons.append("Localização está inativa.")
    if entry.item.is_supply:
        if not entry.item.discipline_id:
            reasons.append("Insumo sem disciplina definida no item da EAP.")
        if not entry.location_id:
            reasons.append("Insumo exige localização definida no RDO.")
        if not has_stock_settings:
            reasons.append("Ative a integração com medições no Estoque da obra para importar insumos.")
    return reasons


def _get_item_balance_maps(period: MeasurementPeriod, item_ids: set[int]) -> tuple[dict[int, Decimal], dict[int, Decimal]]:
    if not item_ids:
        return {}, {}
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
    return previous_by_item, in_period_by_item


def _build_rdo_history_note(entry: DailyWorkMaterialEntry, shared_note: str = "") -> str:
    parts = [f"RDO {entry.daily_log.log_date:%d/%m/%Y}"]
    entry_notes = (entry.notes or "").strip()
    if entry_notes:
        parts.append(entry_notes)
    extra_note = (shared_note or "").strip()
    if extra_note and extra_note != entry_notes:
        parts.append(extra_note)
    return " | ".join(parts)[:255]


def _build_rdo_source_snapshot(entry: DailyWorkMaterialEntry) -> str:
    return f"RDO {entry.daily_log.log_date:%d/%m/%Y} (#{entry.pk})"[:255]


def build_rdo_import_preview(
    period: MeasurementPeriod,
    *,
    start_date,
    end_date,
) -> dict:
    entries = list(
        DailyWorkMaterialEntry.objects.select_related(
            "daily_log",
            "item__unit",
            "item__discipline",
            "location",
        )
        .filter(
            daily_log__project_id=period.project_id,
            daily_log__log_date__gte=start_date,
            daily_log__log_date__lte=end_date,
        )
        .order_by("daily_log__log_date", "id")
    )

    entry_ids = [entry.pk for entry in entries]
    imported_map: dict[int, dict] = {}
    if entry_ids:
        for row in (
            MeasurementLineHistory.objects.filter(source_rdo_entry_id__in=entry_ids)
            .exclude(line__period__workflow_status=WorkflowStatus.CANCELLED)
            .values(
                "source_rdo_entry_id",
                "line_id",
                "line__period_id",
                "line__period__number",
                "line__period__workflow_status",
            )
        ):
            imported_map[row["source_rdo_entry_id"]] = {
                "line_id": row["line_id"],
                "period_id": row["line__period_id"],
                "period_number": row["line__period__number"],
                "workflow_status": row["line__period__workflow_status"],
            }

    has_stock_settings = ProjectStockSettings.objects.filter(project_id=period.project_id).exists()

    already_imported: list[dict] = []
    invalid_entries: list[dict] = []
    grouped_map: dict[tuple[int, int | None], dict] = {}

    for entry in entries:
        if entry.pk in imported_map:
            already_imported.append(
                {
                    "entry": entry,
                    "import_info": imported_map[entry.pk],
                }
            )
            continue

        reasons = _validate_rdo_entry_for_measurement(
            entry,
            project_id=period.project_id,
            has_stock_settings=has_stock_settings,
        )
        if reasons:
            invalid_entries.append(
                {
                    "entry": entry,
                    "reasons": reasons,
                }
            )
            continue

        key = (entry.item_id, entry.location_id)
        group = grouped_map.get(key)
        if group is None:
            group = {
                "group_key": make_rdo_group_key(entry.item_id, entry.location_id),
                "item": entry.item,
                "location": entry.location,
                "is_supply": bool(entry.item.is_supply),
                "entries": [],
                "entry_ids": [],
                "total_qty": Decimal("0"),
                "date_min": entry.daily_log.log_date,
                "date_max": entry.daily_log.log_date,
            }
            grouped_map[key] = group
        group["entries"].append(entry)
        group["entry_ids"].append(entry.pk)
        group["total_qty"] = _q_qty(group["total_qty"] + entry.quantity)
        if entry.daily_log.log_date < group["date_min"]:
            group["date_min"] = entry.daily_log.log_date
        if entry.daily_log.log_date > group["date_max"]:
            group["date_max"] = entry.daily_log.log_date

    groups = sorted(
        grouped_map.values(),
        key=lambda g: (
            g["item"].is_supply,
            g["item"].eap_code,
            g["location"].order_index if g["location"] else -1,
            g["location"].code if g["location"] else "",
        ),
    )

    eligible_item_ids = {group["item"].pk for group in groups}
    previous_by_item, in_period_by_item = _get_item_balance_maps(period, eligible_item_ids)
    running_available_by_item: dict[int, Decimal] = {}

    for group in groups:
        item = group["item"]
        contracted_qty = item.qty_contracted or Decimal("0")
        previous_qty = previous_by_item.get(item.pk, Decimal("0"))
        in_period_qty = in_period_by_item.get(item.pk, Decimal("0"))
        consumed_qty = previous_qty + in_period_qty

        if item.pk not in running_available_by_item:
            running_available_by_item[item.pk] = max(contracted_qty - consumed_qty, Decimal("0"))

        available_qty = running_available_by_item[item.pk]
        effective_qty = min(group["total_qty"], available_qty)
        projected_excess_qty = _q_qty(max(group["total_qty"] - effective_qty, Decimal("0")))
        running_available_by_item[item.pk] = max(available_qty - effective_qty, Decimal("0"))

        group["entry_count"] = len(group["entries"])
        group["contracted_qty"] = contracted_qty
        group["previous_qty"] = previous_qty
        group["in_period_qty"] = in_period_qty
        group["consumed_qty"] = consumed_qty
        group["available_qty"] = available_qty
        group["projected_excess_qty"] = projected_excess_qty
        group["requires_excess_justification"] = projected_excess_qty > 0
        group["unit_code"] = item.unit.code if item.unit_id else ""

    eligible_entries_count = sum(group["entry_count"] for group in groups)
    excess_groups_count = sum(1 for group in groups if group["requires_excess_justification"])

    return {
        "start_date": start_date,
        "end_date": end_date,
        "groups": groups,
        "already_imported": already_imported,
        "invalid_entries": invalid_entries,
        "total_entries_in_range": len(entries),
        "eligible_entries_count": eligible_entries_count,
        "eligible_groups_count": len(groups),
        "already_imported_count": len(already_imported),
        "invalid_entries_count": len(invalid_entries),
        "excess_groups_count": excess_groups_count,
    }


@transaction.atomic
def import_rdo_materials_to_measurement(
    *,
    period: MeasurementPeriod,
    entry_ids: list[int],
    user=None,
    shared_excess_justification: str = "",
    group_excess_justifications: dict[str, str] | None = None,
    application_reference: str = "",
    note: str = "",
) -> dict:
    period = MeasurementPeriod.objects.select_for_update().get(pk=period.pk)
    if period.workflow_status != WorkflowStatus.DRAFT:
        raise ValidationError("A importacao de materiais do RDO so e permitida em medicoes DRAFT.")

    unique_ids = sorted({int(pk) for pk in entry_ids if pk})
    if not unique_ids:
        raise ValidationError("Selecione ao menos um agrupamento de materiais do RDO para importar.")

    locked_entries = list(
        DailyWorkMaterialEntry.objects.select_for_update(of=("self",))
        .select_related("daily_log", "item__unit", "item__discipline", "location")
        .filter(pk__in=unique_ids, daily_log__project_id=period.project_id)
        .order_by("pk")
    )
    if len(locked_entries) != len(unique_ids):
        raise ValidationError(
            "Um ou mais apontamentos de RDO selecionados nao foram encontrados nesta obra."
        )

    already_imported_ids = set(
        MeasurementLineHistory.objects.filter(source_rdo_entry_id__in=unique_ids)
        .exclude(line__period__workflow_status=WorkflowStatus.CANCELLED)
        .values_list("source_rdo_entry_id", flat=True)
    )

    to_import = [entry for entry in locked_entries if entry.pk not in already_imported_ids]
    skipped_entries = len(locked_entries) - len(to_import)

    if not to_import:
        return {
            "imported_entries": 0,
            "skipped_entries": skipped_entries,
            "lines_created": 0,
            "lines_merged": 0,
            "lines_affected": 0,
            "line_ids": [],
        }

    has_stock_settings = ProjectStockSettings.objects.filter(project_id=period.project_id).exists()
    validation_errors: list[str] = []
    for entry in to_import:
        reasons = _validate_rdo_entry_for_measurement(
            entry,
            project_id=period.project_id,
            has_stock_settings=has_stock_settings,
        )
        if reasons:
            label = entry.description_snapshot or (entry.item.description if entry.item_id else f"Apontamento #{entry.pk}")
            validation_errors.append(
                f"RDO {entry.daily_log.log_date:%d/%m/%Y} ({label}): {' '.join(reasons)}"
            )
    if validation_errors:
        raise ValidationError(validation_errors)

    group_justifications = group_excess_justifications or {}
    shared_justification = (shared_excess_justification or "").strip()

    item_ids = {entry.item_id for entry in to_import if entry.item_id}
    previous_by_item, in_period_by_item = _get_item_balance_maps(period, item_ids)
    running_available: dict[int, Decimal] = {}
    excess_errors: list[str] = []

    ordered_entries = sorted(to_import, key=lambda e: (e.daily_log.log_date, e.pk))
    entry_justifications: dict[int, str] = {}

    # Validate contractual balance across all selected entries before mutating
    grouped_totals: dict[tuple[int, int | None], dict] = {}
    for entry in ordered_entries:
        key = (entry.item_id, entry.location_id)
        bucket = grouped_totals.get(key)
        if bucket is None:
            bucket = {
                "group_key": make_rdo_group_key(entry.item_id, entry.location_id),
                "item": entry.item,
                "total_qty": Decimal("0"),
                "entries": [],
            }
            grouped_totals[key] = bucket
        bucket["total_qty"] = _q_qty(bucket["total_qty"] + entry.quantity)
        bucket["entries"].append(entry)

    for bucket in sorted(grouped_totals.values(), key=lambda b: (b["item"].eap_code, b["group_key"])):
        item = bucket["item"]
        if item.pk not in running_available:
            contracted = item.qty_contracted or Decimal("0")
            consumed = previous_by_item.get(item.pk, Decimal("0")) + in_period_by_item.get(item.pk, Decimal("0"))
            running_available[item.pk] = max(contracted - consumed, Decimal("0"))

        available = running_available[item.pk]
        effective = min(bucket["total_qty"], available)
        excess_qty = _q_qty(max(bucket["total_qty"] - effective, Decimal("0")))
        running_available[item.pk] = max(available - effective, Decimal("0"))

        effective_justification = (
            (group_justifications.get(bucket["group_key"]) or "").strip()
            or shared_justification
        )
        if excess_qty > 0 and not effective_justification:
            unit_code = item.unit.code if item.unit_id else ""
            unit_suffix = f" {unit_code}" if unit_code else ""
            excess_errors.append(
                f"{item.eap_code} - {item.description}: quantidade RDO "
                f"{_format_br_decimal(bucket['total_qty'], 2)}{unit_suffix} ultrapassa o saldo contratual "
                f"disponivel ({_format_br_decimal(available, 2)}{unit_suffix}; excedente de "
                f"{_format_br_decimal(excess_qty, 2)}{unit_suffix}). "
                f"Informe a justificativa do excedente."
            )
        for entry in bucket["entries"]:
            entry_justifications[entry.pk] = effective_justification

    if excess_errors:
        raise ValidationError(excess_errors)

    lines_created = 0
    lines_merged = 0
    affected_line_ids: set[int] = set()

    for entry in ordered_entries:
        line, merged = add_or_merge_contracted_line(
            period=period,
            item=entry.item,
            location=entry.location,
            qty_period=entry.quantity,
            application_date=entry.daily_log.log_date,
            application_reference="" if entry.item.is_supply else (application_reference or "").strip(),
            note=_build_rdo_history_note(entry, shared_note=note),
            excess_justification=entry_justifications.get(entry.pk, ""),
            use_additional_materials=False,
            created_by=user,
            defer_rebuild=True,
            source_rdo_entry=entry,
            source_item_snapshot=_build_rdo_source_snapshot(entry),
        )
        affected_line_ids.add(line.pk)
        if merged:
            lines_merged += 1
        else:
            lines_created += 1

    rebuild_generated_additional_lines(period=period, created_by=user)

    return {
        "imported_entries": len(ordered_entries),
        "skipped_entries": skipped_entries,
        "lines_created": lines_created,
        "lines_merged": lines_merged,
        "lines_affected": len(affected_line_ids),
        "line_ids": sorted(affected_line_ids),
    }
