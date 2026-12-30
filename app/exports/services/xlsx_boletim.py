from collections import OrderedDict, defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.utils.text import slugify
from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from billing.models import (
    FinancialStatus,
    MeasurementLineKind,
    MeasurementPeriod,
    SettlementStatus,
    WorkflowStatus,
)
from billing.services.measurement_calc import (
    compute_incc_factor,
    compute_indexed_total,
    compute_period_totals,
    get_items_cumulative_map,
)
from django.db.models import Sum
from django.db.models.functions import Coalesce
from exports.models import ExportStatus, ExportType, MeasurementExport
from utils.excel import atomic_save_workbook, escape_excel_formula
from utils.paths import get_exports_dir, get_template_path

TEMPLATE_NAME = "boletim_template.xlsx"
LOGO_NAME = "Logo-rem.png"
WORK_START_COL = 2  # B
WORK_END_COL = 12  # L
TABLE_FONT_SIZE = 9
XLSX_FONT_NAME = "Arial"

DETAIL_MODE_BY_LOCATION = "by_location"
DETAIL_MODE_CONSOLIDATED = "consolidated"
VALID_DETAIL_MODES = {DETAIL_MODE_BY_LOCATION, DETAIL_MODE_CONSOLIDATED}

COMPANY_HEADER_LINES = (
    "RUA CONSELHEIRO RODRIGUES JUNIOR, 359, CENTRO - SOBRAL - CE.",
    "FONE: (88) 988021038 - EMAIL: spateeng@gmail.com",
    "C.G.C.: 23.471.824/0001 - 45",
    "C.G.F. : 06.853.399 - 3",
)
COMPANY_LEGAL_NAME = "F A ALVES VASCONCELOS LTDA."
LOCATION_DATE_LINE = "__________________, _____ de ___________________ de _____"

FINANCIAL_STATUS_LABELS = {
    FinancialStatus.OPEN: "Em aberto",
    FinancialStatus.PARTIALLY_PAID: "Parcialmente pago",
    FinancialStatus.OVERDUE: "Vencido",
    FinancialStatus.PAID: "Quitado",
}

THIN_SIDE = Side(style="thin", color="000000")
HEADER_DIVIDER_SIDE = Side(style="medium", color="4F81BD")
TABLE_BORDER = Border(
    left=THIN_SIDE,
    right=THIN_SIDE,
    top=THIN_SIDE,
    bottom=THIN_SIDE,
)
HEADER_FILL = PatternFill(fill_type="solid", fgColor="F2F2F2")
HEADER_FONT = Font(name=XLSX_FONT_NAME, size=TABLE_FONT_SIZE, bold=True)
BODY_FONT = Font(name=XLSX_FONT_NAME, size=TABLE_FONT_SIZE)
TITLE_FONT = Font(name=XLSX_FONT_NAME, size=12, bold=True)
SUBTITLE_FONT = Font(name=XLSX_FONT_NAME, size=10, bold=True)
COMPANY_INFO_FONT = Font(name=XLSX_FONT_NAME, size=9, bold=True)
COMPANY_LEGAL_FONT = Font(name=XLSX_FONT_NAME, size=8, bold=False)
SIGNATURE_TITLE_FONT = Font(name=XLSX_FONT_NAME, size=10, bold=True)
SIGNATURE_BODY_FONT = Font(name=XLSX_FONT_NAME, size=9, bold=False)
LOCATION_DATE_FONT = Font(name=XLSX_FONT_NAME, size=9.5, bold=False)

WORK_COLUMN_WIDTHS = {
    1: 3,    # A (margem esquerda)
    2: 14,   # B (EAP / metade esquerda da logo)
    3: 14,   # C (Descricao parte 1 / metade direita da logo)
    4: 32,   # D (Descricao parte 2 / Campo resumo)
    5: 20,   # E (Local / Valor resumo)
    6: 12,   # F (Und / Excedente)
    7: 14,   # G (Contratado / Total Excedente)
    8: 12,   # H (Anterior / Total Extra)
    9: 12,   # I (Periodo)
    10: 12,  # J (Acumulado)
    11: 10,  # K (%)
    12: 15,  # L (Total Periodo)
}

QTY_FORMAT = '[$-416] #,##0.00'
PERCENT_FORMAT = '0.00%'
CURRENCY_FORMAT = '[$R$-416] #,##0.00'
DEFAULT_DISCIPLINE = "SEM DISCIPLINA"


def _to_decimal(value) -> Decimal:
    if value is None:
        return Decimal("0")
    return Decimal(value)


def _to_text(value) -> str:
    if value is None:
        return "-"
    text = str(value).strip()
    return text or "-"


def _normalize_detail_mode(detail_mode: str | None) -> str:
    mode = (detail_mode or DETAIL_MODE_BY_LOCATION).strip().lower()
    if mode not in VALID_DETAIL_MODES:
        return DETAIL_MODE_BY_LOCATION
    return mode


def _format_exact_location(location, application_reference: str = "") -> str:
    loc_code = _to_text(getattr(location, "code", None))
    ref = _to_text(application_reference)
    if ref != "-" and loc_code != "-":
        if ref.casefold() == loc_code.casefold():
            return ref
        return f"{ref} - {loc_code}"
    if ref != "-":
        return ref
    return loc_code


def _split_line_by_exact_location(line) -> list[tuple[str, Decimal]]:
    line_qty = _to_decimal(line.qty_period)
    if line_qty <= 0:
        return []

    default_label = _format_exact_location(line.location, getattr(line, "application_reference", ""))
    histories_manager = getattr(line, "histories", None)
    histories = list(histories_manager.all()) if histories_manager is not None else []
    if not histories:
        return [(default_label, line_qty)]

    histories.sort(
        key=lambda h: (
            getattr(h, "application_date", None) or "",
            getattr(h, "created_at", None) or "",
            getattr(h, "id", 0) or 0,
        )
    )

    by_key: OrderedDict[str, tuple[str, Decimal]] = OrderedDict()
    for history in histories:
        qty = _to_decimal(getattr(history, "quantity_added", None))
        if qty <= 0:
            continue
        ref = (getattr(history, "application_reference", "") or "").strip() or (
            getattr(line, "application_reference", "") or ""
        ).strip()
        label = _format_exact_location(line.location, ref)
        key = label.casefold()
        if key in by_key:
            prev_label, prev_qty = by_key[key]
            by_key[key] = (prev_label, prev_qty + qty)
        else:
            by_key[key] = (label, qty)

    if not by_key:
        return [(default_label, line_qty)]

    entries = list(by_key.values())
    history_total = sum((qty for _, qty in entries), Decimal("0"))
    if history_total == line_qty:
        return entries

    if history_total < line_qty:
        diff = line_qty - history_total
        key = default_label.casefold()
        if key in by_key:
            prev_label, prev_qty = by_key[key]
            by_key[key] = (prev_label, prev_qty + diff)
        else:
            by_key[key] = (default_label, diff)
        return list(by_key.values())

    # Caso o usuario tenha reduzido qty_period apos lancamentos no historico, ajusta mantendo o total exato da linha
    trimmed: list[tuple[str, Decimal]] = []
    remaining = line_qty
    for label, qty in entries:
        if remaining <= 0:
            break
        take = min(qty, remaining)
        if take > 0:
            trimmed.append((label, take))
            remaining -= take
    return trimmed or [(default_label, line_qty)]


def _join_unique_texts(values: list[str]) -> str:
    seen: set[str] = set()
    parts: list[str] = []
    for raw in values:
        text = (raw or "").strip()
        if not text or text == "-":
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            parts.append(text)
    return " | ".join(parts) if parts else "-"


def _location_text(line) -> str:
    return _format_exact_location(line.location, getattr(line, "application_reference", ""))


def _format_month(value) -> str:
    if not value:
        return "-"
    return value.strftime("%Y-%m")


def _format_period(start_date, end_date) -> str:
    if not start_date or not end_date:
        return "-"
    return f"{start_date:%d/%m/%Y} a {end_date:%d/%m/%Y}"


def _format_factor(value) -> str:
    return f"{_to_decimal(value):.6f}".replace(".", ",")


_compute_indexed_total = compute_indexed_total


def _build_render_context(period: MeasurementPeriod) -> dict:
    is_draft = period.workflow_status == WorkflowStatus.DRAFT
    title = "BOLETIM PRELIMINAR" if is_draft else "BOLETIM DE MEDICAO"
    status_operational = "RASCUNHO" if is_draft else _to_text(period.workflow_status)

    if is_draft:
        total_material, total_labor, total_total = compute_period_totals(period.id)
        try:
            incc_data = compute_incc_factor(period.project, period.ref_month)
            total_indexed = compute_indexed_total(
                total_material=total_material,
                total_labor=total_labor,
                apply_to=incc_data["apply_to"],
                factor=_to_decimal(incc_data["factor"]),
            )
            index_code = incc_data["code"]
            index_base_month = incc_data["base_month"]
            index_ref_month = incc_data["ref_month"]
            index_factor = _to_decimal(incc_data["factor"])
        except ValidationError:
            total_indexed = total_total
            index_code = ""
            index_base_month = None
            index_ref_month = None
            index_factor = Decimal("1.0")
    else:
        total_material = _to_decimal(period.total_material_snapshot)
        total_labor = _to_decimal(period.total_labor_snapshot)
        total_total = _to_decimal(period.total_total_snapshot)
        total_indexed = _to_decimal(period.total_indexed_snapshot)
        index_code = _to_text(period.index_code_snapshot)
        index_base_month = period.index_base_month_snapshot
        index_ref_month = period.index_ref_month_snapshot
        index_factor = _to_decimal(period.index_factor_snapshot)

        snapshots_empty = (
            total_material == 0 and total_labor == 0 and total_total == 0 and total_indexed == 0
        )
        if snapshots_empty and not period.finalized_at:
            total_material, total_labor, total_total = compute_period_totals(period.id)
            try:
                incc_data = compute_incc_factor(period.project, period.ref_month)
                total_indexed = compute_indexed_total(
                    total_material=total_material,
                    total_labor=total_labor,
                    apply_to=incc_data["apply_to"],
                    factor=_to_decimal(incc_data["factor"]),
                )
                index_code = incc_data["code"]
                index_base_month = incc_data["base_month"]
                index_ref_month = incc_data["ref_month"]
                index_factor = _to_decimal(incc_data["factor"])
            except ValidationError:
                total_indexed = total_total
                index_code = ""
                index_base_month = None
                index_ref_month = None
                index_factor = Decimal("1.0")

    paid_total = (
        period.settlements.filter(status=SettlementStatus.ACTIVE)
        .aggregate(total=Coalesce(Sum("amount"), Decimal("0")))
        .get("total")
        or Decimal("0")
    )
    due_total = total_indexed if total_indexed > 0 else total_total
    balance_due = max(due_total - paid_total, Decimal("0"))

    return {
        "title": title,
        "status_operational": status_operational,
        "total_material": total_material,
        "total_labor": total_labor,
        "total_total": total_total,
        "total_indexed": total_indexed,
        "index_code": index_code,
        "index_base_month": index_base_month,
        "index_ref_month": index_ref_month,
        "index_factor": index_factor,
        "paid_total": paid_total,
        "balance_due": balance_due,
    }


def _resolve_discipline(line):
    candidates = [
        getattr(line, "discipline", None),
        getattr(line, "discipline_name", None),
        getattr(line, "discipline_code", None),
    ]
    item = getattr(line, "item", None)
    if item is not None:
        candidates.extend(
            [
                getattr(item, "discipline", None),
                getattr(item, "discipline_name", None),
                getattr(item, "discipline_code", None),
            ]
        )

    for candidate in candidates:
        if candidate is None:
            continue
        if isinstance(candidate, str):
            text = candidate.strip()
            if text:
                return text
            continue
        return candidate
    return None


def _discipline_name(value) -> str:
    if value is None:
        return DEFAULT_DISCIPLINE
    if isinstance(value, str):
        text = value.strip()
        return text or DEFAULT_DISCIPLINE
    for attr in ("name", "code", "title"):
        nested = getattr(value, attr, None)
        if nested:
            text = str(nested).strip()
            if text:
                return text
    text = str(value).strip()
    return text or DEFAULT_DISCIPLINE


def get_discipline_sort_key(discipline) -> tuple:
    name = _discipline_name(discipline)
    if name == DEFAULT_DISCIPLINE:
        return (3, 0, "")

    code = ""
    if discipline is not None and not isinstance(discipline, str):
        code = str(getattr(discipline, "code", "") or "").strip()

    if code:
        try:
            return (0, int(code), name.casefold())
        except ValueError:
            return (1, code.casefold(), name.casefold())

    return (2, 0, name.casefold())


def group_measurement_data_by_discipline(
    period: MeasurementPeriod,
    *,
    detail_mode: str = DETAIL_MODE_BY_LOCATION,
) -> OrderedDict:
    mode = _normalize_detail_mode(detail_mode)
    lines = list(
        period.lines.select_related("item", "item__unit", "item__discipline", "location", "extra_unit")
        .prefetch_related("histories")
        .order_by("id")
    )

    contracted_lines = [
        line
        for line in lines
        if line.line_kind == MeasurementLineKind.CONTRACTED
        and line.item_id
        and _to_decimal(line.qty_period) > 0
    ]
    extra_lines = [
        line
        for line in lines
        if line.line_kind == MeasurementLineKind.EXTRA and _to_decimal(line.qty_period) > 0
    ]

    grouped: dict[str, dict[str, list[list]]] = {}
    discipline_sort_keys: dict[str, tuple] = {}

    def bucket(discipline) -> dict[str, list[list]]:
        name = _discipline_name(discipline)
        discipline_sort_keys.setdefault(name, get_discipline_sort_key(discipline))
        return grouped.setdefault(name, {"contracted": [], "extras": [], "overflow": []})

    contracted_lines.sort(
        key=lambda line: (
            _to_text(getattr(line.item, "eap_code", "")),
            _to_text(getattr(line.location, "code", "")),
            line.id,
        )
    )

    previous_by_item = get_items_cumulative_map(
        period.project,
        [line.item_id for line in contracted_lines if line.item_id],
        period.number - 1,
    )

    if mode == DETAIL_MODE_CONSOLIDATED:
        consolidated_items: OrderedDict[int, dict] = OrderedDict()
        for line in contracted_lines:
            item = line.item
            if item is None:
                continue
            entry = consolidated_items.setdefault(
                item.id,
                {
                    "item": item,
                    "discipline": _resolve_discipline(line),
                    "period_qty": Decimal("0"),
                    "excess_qty": Decimal("0"),
                    "justifications": [],
                },
            )
            entry["period_qty"] += _to_decimal(line.qty_period)
            entry["excess_qty"] += max(_to_decimal(line.excess_qty), Decimal("0"))
            if (line.excess_justification or "").strip():
                entry["justifications"].append(line.excess_justification)

        for item_id, entry in consolidated_items.items():
            item = entry["item"]
            previous = previous_by_item.get(item_id, Decimal("0"))
            contracted_qty = _to_decimal(item.qty_contracted)
            period_qty = entry["period_qty"]
            excess_qty = entry["excess_qty"]
            contracted_effective_qty = max(period_qty - excess_qty, Decimal("0"))
            accumulated = previous + contracted_effective_qty
            percent = (accumulated / contracted_qty) if contracted_qty > 0 else Decimal("0")
            unit_total = _to_decimal(item.pu_material) + _to_decimal(item.pu_labor)

            if contracted_effective_qty > 0:
                bucket(entry["discipline"])["contracted"].append(
                    [
                        _to_text(item.eap_code),
                        _to_text(item.description),
                        _to_text(getattr(item.unit, "code", None)),
                        contracted_qty,
                        previous,
                        contracted_effective_qty,
                        accumulated,
                        percent,
                        contracted_effective_qty * unit_total,
                    ]
                )

            if excess_qty > 0:
                bucket(entry["discipline"])["overflow"].append(
                    [
                        _to_text(item.eap_code),
                        _to_text(item.description),
                        excess_qty,
                        excess_qty * unit_total,
                        _join_unique_texts(entry["justifications"]),
                    ]
                )

        extra_lines.sort(key=lambda line: (_to_text(line.extra_description), line.id))
        for line in extra_lines:
            qty = _to_decimal(line.qty_period)
            total = qty * (_to_decimal(line.extra_pu_material) + _to_decimal(line.extra_pu_labor))
            bucket(_resolve_discipline(line))["extras"].append(
                [
                    _to_text(line.extra_description),
                    _to_text(getattr(line.extra_unit, "code", None)),
                    qty,
                    total,
                    _to_text(line.justification),
                ]
            )

        ordered: OrderedDict[str, dict[str, list[list]]] = OrderedDict()
        for discipline in sorted(grouped, key=lambda name: discipline_sort_keys.get(name, (3, 0, ""))):
            data = grouped[discipline]
            data["contracted"].sort(key=lambda row: (row[0], row[1]))
            data["extras"].sort(key=lambda row: (row[0],))
            data["overflow"].sort(key=lambda row: (row[0], row[1]))
            ordered[discipline] = data
        return ordered

    # Modo DETAIL_MODE_BY_LOCATION: separa por local exato (ex.: "banheiro suite 2 - 202")
    raw_contracted_slices: list[dict] = []
    raw_overflow_slices: list[dict] = []

    for line in contracted_lines:
        item = line.item
        if item is None:
            continue
        discipline = _resolve_discipline(line)
        period_qty = _to_decimal(line.qty_period)
        excess_qty = max(_to_decimal(line.excess_qty), Decimal("0"))
        remaining_effective = max(period_qty - excess_qty, Decimal("0"))
        remaining_excess = excess_qty
        unit_total = _to_decimal(item.pu_material) + _to_decimal(item.pu_labor)

        for loc_label, slice_qty in _split_line_by_exact_location(line):
            slice_effective = min(slice_qty, remaining_effective)
            remaining_effective -= slice_effective
            slice_excess = min(slice_qty - slice_effective, remaining_excess)
            remaining_excess -= slice_excess

            if slice_effective > 0:
                raw_contracted_slices.append(
                    {
                        "discipline": discipline,
                        "item": item,
                        "eap_code": _to_text(item.eap_code),
                        "description": _to_text(item.description),
                        "location": loc_label,
                        "unit": _to_text(getattr(item.unit, "code", None)),
                        "contracted_qty": _to_decimal(item.qty_contracted),
                        "effective_qty": slice_effective,
                        "unit_total": unit_total,
                    }
                )
            if slice_excess > 0:
                raw_overflow_slices.append(
                    {
                        "discipline": discipline,
                        "eap_code": _to_text(item.eap_code),
                        "description": _to_text(item.description),
                        "location": loc_label,
                        "excess_qty": slice_excess,
                        "total": slice_excess * unit_total,
                        "justification": _to_text(line.excess_justification),
                    }
                )

    # Ordena antes de calcular o acumulado crescente para manter progressao consistente na planilha
    raw_contracted_slices.sort(key=lambda s: (s["eap_code"], s["location"].casefold(), s["description"].casefold()))
    running_effective_by_item: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))

    for entry in raw_contracted_slices:
        item = entry["item"]
        previous = previous_by_item.get(item.id, Decimal("0"))
        running_effective_by_item[item.id] += entry["effective_qty"]
        accumulated = previous + running_effective_by_item[item.id]
        contracted_qty = entry["contracted_qty"]
        percent = (accumulated / contracted_qty) if contracted_qty > 0 else Decimal("0")
        bucket(entry["discipline"])["contracted"].append(
            [
                entry["eap_code"],
                entry["description"],
                entry["location"],
                entry["unit"],
                contracted_qty,
                previous,
                entry["effective_qty"],
                accumulated,
                percent,
                entry["effective_qty"] * entry["unit_total"],
            ]
        )

    for entry in raw_overflow_slices:
        bucket(entry["discipline"])["overflow"].append(
            [
                entry["eap_code"],
                entry["description"],
                entry["location"],
                entry["excess_qty"],
                entry["total"],
                entry["justification"],
            ]
        )

    extra_lines.sort(
        key=lambda line: (
            _to_text(line.extra_description),
            _to_text(getattr(line.location, "code", "")),
            line.id,
        )
    )
    for line in extra_lines:
        unit_total = _to_decimal(line.extra_pu_material) + _to_decimal(line.extra_pu_labor)
        for loc_label, slice_qty in _split_line_by_exact_location(line):
            bucket(_resolve_discipline(line))["extras"].append(
                [
                    _to_text(line.extra_description),
                    loc_label,
                    _to_text(getattr(line.extra_unit, "code", None)),
                    slice_qty,
                    slice_qty * unit_total,
                    _to_text(line.justification),
                ]
            )

    ordered: OrderedDict[str, dict[str, list[list]]] = OrderedDict()
    for discipline in sorted(grouped, key=lambda name: discipline_sort_keys.get(name, (3, 0, ""))):
        data = grouped[discipline]
        data["extras"].sort(key=lambda row: (row[0], row[1].casefold()))
        data["overflow"].sort(key=lambda row: (row[0], row[2].casefold()))
        ordered[discipline] = data
    return ordered


def _build_period_data(period: MeasurementPeriod, *, detail_mode: str = DETAIL_MODE_BY_LOCATION) -> dict:
    grouped_by_discipline = group_measurement_data_by_discipline(period, detail_mode=detail_mode)
    return {
        "disciplines": grouped_by_discipline,
        "detail_mode": _normalize_detail_mode(detail_mode),
        "has_rows": any(
            section_rows
            for discipline_data in grouped_by_discipline.values()
            for section_rows in discipline_data.values()
        ),
    }


def _centered_start(num_cols: int) -> int:
    work_width = WORK_END_COL - WORK_START_COL + 1
    if num_cols >= work_width:
        return WORK_START_COL
    return WORK_START_COL + ((work_width - num_cols) // 2)


def _set_col_width(ws: Worksheet, col_index: int, width: float) -> None:
    col = get_column_letter(col_index)
    current = ws.column_dimensions[col].width
    ws.column_dimensions[col].width = max(current or 0, width)


def _set_cell_value(ws: Worksheet, row: int, column: int, value):
    cell = ws.cell(row=row, column=column)
    if isinstance(cell, MergedCell):
        for merged_range in list(ws.merged_cells.ranges):
            if cell.coordinate in merged_range:
                ws.unmerge_cells(str(merged_range))
                break
        cell = ws.cell(row=row, column=column)
    cell.value = escape_excel_formula(value)
    return cell


def _style_cell(
    cell,
    *,
    bold: bool = False,
    align: str = "center",
    fill_header: bool = False,
    wrap_text: bool = False,
    vertical: str = "center",
    font: Font | None = None,
) -> None:
    cell.font = font or (HEADER_FONT if bold else BODY_FONT)
    cell.border = TABLE_BORDER
    cell.alignment = Alignment(horizontal=align, vertical=vertical, wrap_text=wrap_text)
    if fill_header:
        cell.fill = HEADER_FILL


def _style_merged_box(
    ws: Worksheet,
    *,
    start_row: int,
    start_col: int,
    end_row: int,
    end_col: int,
    value,
    bold: bool = False,
    align: str = "center",
    fill_header: bool = False,
    wrap_text: bool = False,
    vertical: str = "center",
    number_format: str | None = None,
    font: Font | None = None,
):
    if end_row > start_row or end_col > start_col:
        ws.merge_cells(
            start_row=start_row,
            start_column=start_col,
            end_row=end_row,
            end_column=end_col,
        )
    anchor = _set_cell_value(ws, start_row, start_col, value)
    for r in range(start_row, end_row + 1):
        for c in range(start_col, end_col + 1):
            cell = ws.cell(row=r, column=c)
            _style_cell(
                cell,
                bold=bold,
                align=align,
                fill_header=fill_header,
                wrap_text=wrap_text,
                vertical=vertical,
                font=font,
            )
    if number_format and isinstance(value, (int, float, Decimal)):
        anchor.number_format = number_format
    return anchor


def _write_block_title(ws: Worksheet, row: int, text: str) -> int:
    ws.merge_cells(start_row=row, start_column=WORK_START_COL, end_row=row, end_column=WORK_END_COL)
    cell = _set_cell_value(ws, row, WORK_START_COL, text)
    cell.font = SUBTITLE_FONT
    cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[row].height = 20
    return row + 1


def _write_empty_message(ws: Worksheet, row: int, message: str) -> int:
    ws.merge_cells(start_row=row, start_column=WORK_START_COL, end_row=row, end_column=WORK_END_COL)
    cell = _set_cell_value(ws, row, WORK_START_COL, message)
    cell.font = BODY_FONT
    cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[row].height = 18
    return row + 2


def _write_spanned_table(
    ws: Worksheet,
    row: int,
    *,
    headers: list[str],
    col_spans: list[tuple[int, int]],
    rows: list[list],
    left_align_cols: set[int] | None = None,
    wrap_cols: set[int] | None = None,
    number_formats: dict[int, str] | None = None,
) -> int:
    left_align_cols = left_align_cols or set()
    wrap_cols = wrap_cols or set()
    number_formats = number_formats or {}

    for idx, header in enumerate(headers):
        c_start, c_end = col_spans[idx]
        _style_merged_box(
            ws,
            start_row=row,
            start_col=c_start,
            end_row=row,
            end_col=c_end,
            value=header,
            bold=True,
            align="center",
            fill_header=True,
            wrap_text=True,
        )
    ws.row_dimensions[row].height = 20

    current_row = row + 1
    for data_row in rows:
        max_lines = 1
        for idx, value in enumerate(data_row):
            c_start, c_end = col_spans[idx]
            align = "left" if idx in left_align_cols else "center"
            is_wrap = idx in wrap_cols
            _style_merged_box(
                ws,
                start_row=current_row,
                start_col=c_start,
                end_row=current_row,
                end_col=c_end,
                value=value,
                bold=False,
                align=align,
                fill_header=False,
                wrap_text=is_wrap,
                number_format=number_formats.get(idx),
            )
            if is_wrap and isinstance(value, str) and value:
                span_width = sum(WORK_COLUMN_WIDTHS.get(c, 12) for c in range(c_start, c_end + 1))
                est_chars = max(int(span_width * 0.85), 10)
                lines = sum(max(1, (len(part) + est_chars - 1) // est_chars) for part in value.splitlines())
                if lines > max_lines:
                    max_lines = lines
        ws.row_dimensions[current_row].height = max(20, max_lines * 14 + 6)
        current_row += 1

    return current_row + 1


def write_discipline_block(
    ws: Worksheet,
    discipline_name: str,
    grouped_data: dict,
    start_row: int,
    *,
    detail_mode: str = DETAIL_MODE_BY_LOCATION,
) -> int:
    mode = _normalize_detail_mode(detail_mode)
    include_location = mode == DETAIL_MODE_BY_LOCATION
    row = _write_block_title(ws, start_row, f"DISCIPLINA: {discipline_name}")

    if grouped_data["contracted"]:
        row = _write_block_title(ws, row, "ITENS CONTRATADOS")
        if include_location:
            row = _write_spanned_table(
                ws,
                row,
                headers=[
                    "EAP",
                    "Descrição",
                    "Local",
                    "Und",
                    "Contratado",
                    "Anterior",
                    "Período",
                    "Acumulado",
                    "%",
                    "Total Período",
                ],
                col_spans=[
                    (2, 2),   # B: EAP
                    (3, 4),   # C:D: Descricao
                    (5, 5),   # E: Local
                    (6, 6),   # F: Und
                    (7, 7),   # G: Contratado
                    (8, 8),   # H: Anterior
                    (9, 9),   # I: Periodo
                    (10, 10), # J: Acumulado
                    (11, 11), # K: %
                    (12, 12), # L: Total Periodo
                ],
                rows=grouped_data["contracted"],
                left_align_cols={1},
                wrap_cols={1, 2},
                number_formats={
                    4: QTY_FORMAT,
                    5: QTY_FORMAT,
                    6: QTY_FORMAT,
                    7: QTY_FORMAT,
                    8: PERCENT_FORMAT,
                    9: CURRENCY_FORMAT,
                },
            )
        else:
            row = _write_spanned_table(
                ws,
                row,
                headers=[
                    "EAP",
                    "Descrição",
                    "Und",
                    "Contratado",
                    "Anterior",
                    "Período",
                    "Acumulado",
                    "%",
                    "Total Período",
                ],
                col_spans=[
                    (2, 2),   # B: EAP
                    (3, 5),   # C:E: Descricao (absorve a largura de Local)
                    (6, 6),   # F: Und
                    (7, 7),   # G: Contratado
                    (8, 8),   # H: Anterior
                    (9, 9),   # I: Periodo
                    (10, 10), # J: Acumulado
                    (11, 11), # K: %
                    (12, 12), # L: Total Periodo
                ],
                rows=grouped_data["contracted"],
                left_align_cols={1},
                wrap_cols={1},
                number_formats={
                    3: QTY_FORMAT,
                    4: QTY_FORMAT,
                    5: QTY_FORMAT,
                    6: QTY_FORMAT,
                    7: PERCENT_FORMAT,
                    8: CURRENCY_FORMAT,
                },
            )

    if grouped_data["extras"]:
        row = _write_block_title(ws, row, "ITENS EXTRAS")
        if include_location:
            row = _write_spanned_table(
                ws,
                row,
                headers=["Descrição", "Local", "Und", "Qtd", "Total", "Justificativa"],
                col_spans=[
                    (2, 4),   # B:D: Descricao
                    (5, 5),   # E: Local (alinhado com Local acima)
                    (6, 6),   # F: Und (alinhado com Und acima)
                    (7, 7),   # G: Qtd
                    (8, 8),   # H: Total
                    (9, 12),  # I:L: Justificativa
                ],
                rows=grouped_data["extras"],
                left_align_cols={0, 5},
                wrap_cols={0, 1, 5},
                number_formats={3: QTY_FORMAT, 4: CURRENCY_FORMAT},
            )
        else:
            row = _write_spanned_table(
                ws,
                row,
                headers=["Descrição", "Und", "Qtd", "Total", "Justificativa"],
                col_spans=[
                    (2, 5),   # B:E: Descricao
                    (6, 6),   # F: Und (alinhado com Und acima)
                    (7, 7),   # G: Qtd
                    (8, 8),   # H: Total
                    (9, 12),  # I:L: Justificativa
                ],
                rows=grouped_data["extras"],
                left_align_cols={0, 4},
                wrap_cols={0, 4},
                number_formats={2: QTY_FORMAT, 3: CURRENCY_FORMAT},
            )

    if grouped_data["overflow"]:
        row = _write_block_title(ws, row, "ITENS COM EXCEDENTE")
        if include_location:
            row = _write_spanned_table(
                ws,
                row,
                headers=["EAP", "Descrição", "Local", "Excedente", "Total", "Justificativa"],
                col_spans=[
                    (2, 2),   # B: EAP (alinhado com EAP de Itens Contratados)
                    (3, 4),   # C:D: Descricao (alinhado com Descricao acima)
                    (5, 5),   # E: Local (alinhado com Local acima)
                    (6, 6),   # F: Excedente
                    (7, 7),   # G: Total
                    (8, 12),  # H:L: Justificativa
                ],
                rows=grouped_data["overflow"],
                left_align_cols={1, 5},
                wrap_cols={1, 2, 5},
                number_formats={3: QTY_FORMAT, 4: CURRENCY_FORMAT},
            )
        else:
            row = _write_spanned_table(
                ws,
                row,
                headers=["EAP", "Descrição", "Excedente", "Total", "Justificativa"],
                col_spans=[
                    (2, 2),   # B: EAP (alinhado com EAP de Itens Contratados)
                    (3, 5),   # C:E: Descricao (alinhado com Descricao acima)
                    (6, 6),   # F: Excedente
                    (7, 7),   # G: Total
                    (8, 12),  # H:L: Justificativa
                ],
                rows=grouped_data["overflow"],
                left_align_cols={1, 4},
                wrap_cols={1, 4},
                number_formats={2: QTY_FORMAT, 3: CURRENCY_FORMAT},
            )

    return row + 1


def _render_institutional_header(ws: Worksheet) -> None:
    """Renderiza o cabeçalho institucional idêntico ao PDF (logo + dados centralizados + razão social + linha azul)."""
    ws.merge_cells(start_row=1, start_column=2, end_row=4, end_column=3)  # B1:C4 para a logo

    for row_idx, line_text in enumerate(COMPANY_HEADER_LINES, start=1):
        ws.merge_cells(start_row=row_idx, start_column=4, end_row=row_idx, end_column=WORK_END_COL)
        cell = _set_cell_value(ws, row_idx, 4, line_text)
        cell.font = COMPANY_INFO_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[row_idx].height = 15

    # Razão social centralizada horizontalmente sob a logo (B5:C5)
    ws.merge_cells(start_row=5, start_column=2, end_row=5, end_column=3)
    legal_cell = _set_cell_value(ws, 5, 2, COMPANY_LEGAL_NAME)
    legal_cell.font = COMPANY_LEGAL_FONT
    legal_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[5].height = 18

    # Linha azul divisória abaixo do cabeçalho (B5:L5)
    divider_border = Border(bottom=HEADER_DIVIDER_SIDE)
    for col_idx in range(WORK_START_COL, WORK_END_COL + 1):
        ws.cell(row=5, column=col_idx).border = divider_border

    ws.row_dimensions[6].height = 8

    # Insere a logo centralizada horizontal e verticalmente em B1:C4
    try:
        logo_path = get_template_path(LOGO_NAME)
    except FileNotFoundError:
        return

    try:
        from openpyxl.drawing.image import Image as OpenPyxlImage
        from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor

        logo = OpenPyxlImage(str(logo_path))
    except ImportError:
        return
    except Exception as exc:
        raise ValidationError(f"Nao foi possivel carregar a logo ({logo_path.name}): {exc}") from exc

    # B1:C4 tem largura aproximada de ~206px (B=14 + C=14) e altura de ~80px (4 x 15pt).
    # Mantendo proporcao natural da logo SPATE (~3.01:1 -> ~186x62px), centralizamos dentro de B1:C4
    # logo acima de "F A ALVES VASCONCELOS LTDA." (B5:C5).
    anchor = TwoCellAnchor()
    anchor._from = AnchorMarker(col=1, colOff=95250, row=0, rowOff=85725)
    anchor.to = AnchorMarker(col=2, colOff=885825, row=3, rowOff=104775)
    logo.anchor = anchor
    ws.add_image(logo)


def _render_header(ws: Worksheet, period: MeasurementPeriod, context: dict) -> int:
    _render_institutional_header(ws)

    ws.merge_cells(start_row=7, start_column=WORK_START_COL, end_row=7, end_column=WORK_END_COL)
    title = _set_cell_value(ws, 7, WORK_START_COL, context["title"])
    title.font = TITLE_FONT
    title.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[7].height = 24
    ws.row_dimensions[8].height = 6

    incc_value = (
        f"indice={_to_text(context['index_code'])}, "
        f"base={_format_month(context['index_base_month'])}, "
        f"ref={_format_month(context['index_ref_month'])}, "
        f"fator={_format_factor(context['index_factor'])}"
    )
    metadata_pairs = [
        ("Obra", _to_text(period.project.name)),
        ("Cliente", _to_text(period.project.client.name)),
        ("Periodo", _format_period(period.start_date, period.end_date)),
        ("Medicao n", f"{period.number:02d}"),
        ("Referencia", _format_month(period.ref_month)),
        ("Status operacional", context["status_operational"]),
        ("Status financeiro", FINANCIAL_STATUS_LABELS.get(period.financial_status, _to_text(period.financial_status))),
        ("INCC", incc_value),
    ]

    row = 9
    for idx in range(0, len(metadata_pairs), 2):
        left_label, left_value = metadata_pairs[idx]
        right_label, right_value = metadata_pairs[idx + 1]

        _style_merged_box(
            ws,
            start_row=row,
            start_col=2,
            end_row=row,
            end_col=3,
            value=left_label,
            bold=True,
            align="center",
            fill_header=True,
        )
        _style_merged_box(
            ws,
            start_row=row,
            start_col=4,
            end_row=row,
            end_col=6,
            value=left_value,
            bold=False,
            align="left",
            wrap_text=True,
        )
        _style_merged_box(
            ws,
            start_row=row,
            start_col=7,
            end_row=row,
            end_col=8,
            value=right_label,
            bold=True,
            align="center",
            fill_header=True,
        )
        _style_merged_box(
            ws,
            start_row=row,
            start_col=9,
            end_row=row,
            end_col=WORK_END_COL,
            value=right_value,
            bold=False,
            align="left",
            wrap_text=True,
        )

        ws.row_dimensions[row].height = 19
        row += 1

    return row + 1


def _render_summary_and_signatures(ws: Worksheet, row: int, period: MeasurementPeriod, context: dict) -> int:
    row = _write_block_title(ws, row, "D) RESUMO FINANCEIRO E ASSINATURAS")

    summary_rows = [
        ["Total material", context["total_material"]],
        ["Total mao de obra", context["total_labor"]],
        ["Total medicao", context["total_total"]],
        ["Total corrigido (INCC)", context["total_indexed"]],
        ["INCC indice", _to_text(context["index_code"])],
        ["INCC base", _format_month(context["index_base_month"])],
        ["INCC referencia", _format_month(context["index_ref_month"])],
        ["INCC fator", _format_factor(context["index_factor"])],
        ["Vencimento", period.due_date.strftime("%d/%m/%Y") if period.due_date else "-"],
        [
            "Status financeiro",
            FINANCIAL_STATUS_LABELS.get(period.financial_status, _to_text(period.financial_status)),
        ],
        ["Recebido (ativo)", context["paid_total"]],
        ["Saldo a receber", context["balance_due"]],
    ]

    # Campo em D (col 4) e Valor em E:I (cols 5..9) para manter Valor imediatamente em col + 1
    row = _write_spanned_table(
        ws,
        row,
        headers=["Campo", "Valor"],
        col_spans=[(4, 4), (5, 9)],
        rows=summary_rows,
        left_align_cols={0},
        number_formats={1: CURRENCY_FORMAT},
    )

    row = _write_block_title(ws, row, "Assinaturas")

    client_name = _to_text(getattr(getattr(period.project, "client", None), "name", None))
    left_title = f"Responsável — {client_name}" if client_name != "-" else "Responsável contratante"
    right_title = f"Responsável — {COMPANY_LEGAL_NAME}"

    _style_merged_box(
        ws,
        start_row=row,
        start_col=2,
        end_row=row,
        end_col=6,
        value=left_title,
        bold=True,
        align="center",
        fill_header=True,
        font=SIGNATURE_TITLE_FONT,
    )
    _style_merged_box(
        ws,
        start_row=row,
        start_col=7,
        end_row=row,
        end_col=WORK_END_COL,
        value=right_title,
        bold=True,
        align="center",
        fill_header=True,
        font=SIGNATURE_TITLE_FONT,
    )
    ws.row_dimensions[row].height = 24
    row += 1

    signature_text = "______________________________________________\nAssinatura"
    _style_merged_box(
        ws,
        start_row=row,
        start_col=2,
        end_row=row,
        end_col=6,
        value=signature_text,
        bold=False,
        align="center",
        vertical="bottom",
        wrap_text=True,
        font=SIGNATURE_BODY_FONT,
    )
    _style_merged_box(
        ws,
        start_row=row,
        start_col=7,
        end_row=row,
        end_col=WORK_END_COL,
        value=signature_text,
        bold=False,
        align="center",
        vertical="bottom",
        wrap_text=True,
        font=SIGNATURE_BODY_FONT,
    )
    ws.row_dimensions[row].height = 115
    row += 1

    ws.row_dimensions[row].height = 20
    row += 1

    ws.merge_cells(start_row=row, start_column=WORK_START_COL, end_row=row, end_column=WORK_END_COL)
    date_cell = _set_cell_value(ws, row, WORK_START_COL, LOCATION_DATE_LINE)
    date_cell.font = LOCATION_DATE_FONT
    date_cell.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[row].height = 20
    return row + 1


def _prepare_sheet_for_render(ws: Worksheet) -> None:
    # Some templates ship with merged cells over the render area; writing to a non-anchor
    # merged cell raises "'MergedCell' object attribute 'value' is read-only".
    for merged_range in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(merged_range))
    # Remove pre-existing Excel table objects from template to avoid overlap/corruption
    # when we rewrite the sheet with custom merged rows and blocks.
    for table_name in list(ws.tables.keys()):
        del ws.tables[table_name]
    ws.auto_filter.ref = None
    # Remove pre-existing images from template if any
    ws._images.clear()
    # Unhide template columns (boletim_template.xlsx ships with columns A and B hidden)
    for col_dim in ws.column_dimensions.values():
        col_dim.hidden = False
    # Remove all residual rows/columns from template (avoids ghost borders and A1:AO60 print area)
    if ws.max_row:
        ws.delete_rows(1, ws.max_row)
    if ws.max_column > WORK_END_COL:
        ws.delete_cols(WORK_END_COL + 1, ws.max_column - WORK_END_COL)
    ws.sheet_view.topLeftCell = "A1"


def _apply_column_widths(ws: Worksheet) -> None:
    for col_index, width in WORK_COLUMN_WIDTHS.items():
        col_letter = get_column_letter(col_index)
        ws.column_dimensions[col_letter].hidden = False
        ws.column_dimensions[col_letter].width = width


def _render_sheet(ws: Worksheet, period: MeasurementPeriod, data: dict, context: dict) -> None:
    _prepare_sheet_for_render(ws)
    _apply_column_widths(ws)
    ws.sheet_view.zoomScale = 100
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = 0.4
    ws.page_margins.right = 0.4
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5

    row = _render_header(ws, period, context)

    detail_mode = data.get("detail_mode", DETAIL_MODE_BY_LOCATION)
    for discipline_name, discipline_data in data["disciplines"].items():
        row = write_discipline_block(ws, discipline_name, discipline_data, row, detail_mode=detail_mode)

    end_row = _render_summary_and_signatures(ws, row, period, context) - 1
    ws.print_area = f"{get_column_letter(WORK_START_COL)}1:{get_column_letter(WORK_END_COL)}{end_row}"


def generate_xlsx_boletim(
    period_id: int,
    *,
    detail_mode: str = DETAIL_MODE_BY_LOCATION,
    created_by=None,
):
    mode = _normalize_detail_mode(detail_mode)
    period = (
        MeasurementPeriod.objects.select_related("project", "project__client")
        .prefetch_related(
            "lines__item__unit",
            "lines__item__discipline",
            "lines__location",
            "lines__extra_unit",
            "lines__histories",
        )
        .get(pk=period_id)
    )

    project_id = period.project_id
    slug_project = slugify(period.project.name) or f"project-{project_id}"
    mode_suffix = "consolidado" if mode == DETAIL_MODE_CONSOLIDATED else "por_local"
    filename = f"Boletim_Medicao_{period.number:02d}_{period.ref_month:%Y-%m}_{slug_project}_{mode_suffix}.xlsx"

    exports_dir = get_exports_dir()
    export_dir = exports_dir / str(project_id)
    export_dir.mkdir(parents=True, exist_ok=True)
    output_path = export_dir / filename
    relative_file_path = str(output_path.relative_to(exports_dir))

    workbook = None
    try:
        try:
            template_path = get_template_path(TEMPLATE_NAME)
        except FileNotFoundError as exc:
            raise ValidationError(
                "Template do boletim nao encontrado: assets/templates/boletim_template.xlsx."
            ) from exc

        data = _build_period_data(period, detail_mode=mode)
        if not data["has_rows"]:
            raise ValidationError("Nao ha linhas contratadas ou extras para gerar o boletim.")
        context = _build_render_context(period)

        workbook = load_workbook(template_path)
        sheet = workbook[workbook.sheetnames[0]]
        _render_sheet(sheet, period, data, context)
        atomic_save_workbook(workbook, output_path)
        workbook = None

        export_record = MeasurementExport.objects.create(
            project=period.project,
            period=period,
            export_type=ExportType.XLSX_BOLETIM,
            file_path=relative_file_path,
            status=ExportStatus.OK,
            created_by=created_by,
        )
        return export_record, output_path

    except Exception as exc:
        if workbook is not None:
            workbook.close()
        export_record = MeasurementExport.objects.create(
            project=period.project,
            period=period,
            export_type=ExportType.XLSX_BOLETIM,
            file_path=relative_file_path,
            status=ExportStatus.ERROR,
            error_message=f"[xlsx_boletim] {exc}",
            created_by=created_by,
        )
        return export_record, None
