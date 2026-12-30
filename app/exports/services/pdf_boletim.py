import os
import shutil
import tempfile
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils.text import slugify

from billing.models import (
    FinancialStatus,
    MeasurementLineKind,
    MeasurementPeriod,
    SettlementStatus,
    WorkflowStatus,
)
from billing.services.measurement_calc import _format_br_decimal, get_items_cumulative_map
from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from exports.models import ExportStatus, ExportType, MeasurementExport
from utils.paths import get_exports_dir, get_template_path
from utils.pdf import convert_docx_to_pdf

TABLE_WIDTH_PCT = 4750
HEADER_FONT_SIZE_PT = 8
BODY_FONT_SIZE_PT = 7.5
PDF_FONT_FAMILY = "Liberation Sans"
PORTRAIT_TEMPLATE_NAME = "modelo_boletim.docx"
LANDSCAPE_TEMPLATE_NAME = "modelo_boletim_landscape.docx"
DEFAULT_PDF_TIMEOUT_SECONDS = 60

COMPANY_HEADER_LINES = (
    "RUA CONSELHEIRO RODRIGUES JUNIOR, 359, CENTRO - SOBRAL - CE.",
    "FONE: (88) 988021038 - EMAIL: spateeng@gmail.com",
    "C.G.C.: 23.471.824/0001 - 45",
    "C.G.F. : 06.853.399 - 3",
)
COMPANY_LEGAL_NAME = "F A ALVES VASCONCELOS LTDA."
SIGNATURE_BOX_HEIGHT_TWIPS = 2600  # ~4.6 cm tall signature area
LOCATION_DATE_LINE = "__________________, _____ de ___________________ de _____"
LOGO_LEFT_CM = -0.59
LOGO_WIDTH_CM = 4.64
LOGO_RIGHT_CM = LOGO_LEFT_CM + LOGO_WIDTH_CM  # 4.05 cm

FINANCIAL_STATUS_LABELS = {
    FinancialStatus.OPEN: "Em aberto",
    FinancialStatus.PARTIALLY_PAID: "Parcialmente pago",
    FinancialStatus.OVERDUE: "Vencido",
    FinancialStatus.PAID: "Quitado",
}


def _to_str(value) -> str:
    if value is None:
        return "-"
    text = str(value).strip()
    return text or "-"


def _format_money_br(value: Decimal | None) -> str:
    return f"R$ {_format_br_decimal(value or Decimal('0'), 2)}"


def _location_str(line) -> str:
    location = _to_str(getattr(line.location, "code", "-"))
    refs: list[str] = []
    for history in line.histories.all():
        ref = (getattr(history, "application_reference", "") or "").strip()
        if ref and ref not in refs:
            refs.append(ref)
    if not refs:
        line_ref = (getattr(line, "application_reference", "") or "").strip()
        if line_ref:
            refs.append(line_ref)
    reference = " / ".join(refs)
    if not reference:
        return location
    if location == "-":
        return reference
    return f"{location} | {reference}"


def _apply_document_font(document: Document) -> None:
    normal_style = document.styles["Normal"]
    normal_style.font.name = PDF_FONT_FAMILY
    normal_style.font.size = Pt(9)


def _configure_header(document: Document, layout: str) -> None:
    """Centraliza verticalmente logo + dados institucionais e centraliza a razão social sob a logo."""
    if not document.sections:
        return

    section = document.sections[0]
    if layout == "portrait" and section.right_margin < Cm(1.0):
        section.right_margin = Cm(1.2)
    section.header_distance = Cm(0.75)
    section.top_margin = Cm(3.75) if layout == "landscape" else Cm(3.85)

    header = section.header
    if not header.paragraphs:
        return

    logo_para = header.paragraphs[0]
    logo_para.alignment = WD_ALIGN_PARAGRAPH.LEFT
    logo_para.paragraph_format.left_indent = Cm(4.65)
    logo_para.paragraph_format.space_before = Pt(4)
    logo_para.paragraph_format.space_after = Pt(4)
    logo_para.paragraph_format.line_spacing = 1.15

    # Centraliza a logo verticalmente em relação ao bloco de 4 linhas institucionais
    for anchor in logo_para._p.findall(".//" + qn("wp:anchor")):
        pos_v = anchor.find(qn("wp:positionV"))
        if pos_v is not None:
            offset_el = pos_v.find(qn("wp:posOffset"))
            if offset_el is not None:
                offset_el.text = str(int(Cm(-0.08)))

    for idx, line_text in enumerate(COMPANY_HEADER_LINES):
        run = logo_para.add_run(line_text)
        run.bold = True
        run.font.name = PDF_FONT_FAMILY
        run.font.size = Pt(8.5)
        if idx < len(COMPANY_HEADER_LINES) - 1:
            run.add_break()

    # Centraliza o nome fantasia/razão social exatamente sob a largura da logo ([-0.59cm .. +4.05cm])
    usable_width = section.page_width - section.left_margin - section.right_margin
    legal_para = header.paragraphs[1] if len(header.paragraphs) > 1 else header.add_paragraph("")
    legal_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    legal_para.paragraph_format.left_indent = Cm(LOGO_LEFT_CM)
    legal_para.paragraph_format.right_indent = max(int(usable_width - Cm(LOGO_RIGHT_CM)), 0)
    legal_para.paragraph_format.space_before = Pt(4)
    legal_para.paragraph_format.space_after = Pt(4)
    legal_run = legal_para.add_run(COMPANY_LEGAL_NAME)
    legal_run.bold = False
    legal_run.font.name = PDF_FONT_FAMILY
    legal_run.font.size = Pt(8.0)

    # Posiciona a linha divisória logo abaixo da razão social, balanceando a margem superior e inferior do cabeçalho
    for anchor in legal_para._p.findall(".//" + qn("wp:anchor")):
        pos_v = anchor.find(qn("wp:positionV"))
        if pos_v is not None:
            offset_el = pos_v.find(qn("wp:posOffset"))
            if offset_el is not None:
                offset_el.text = str(int(Cm(0.58)))


def _add_signature_table(document: Document, period: MeasurementPeriod, layout: str) -> None:
    table = document.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False

    tbl_pr = table._tbl.tblPr
    existing_tbl_w = tbl_pr.find(qn("w:tblW"))
    if existing_tbl_w is not None:
        tbl_pr.remove(existing_tbl_w)
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:type"), "pct")
    tbl_w.set(qn("w:w"), "5000")  # 100% da largura útil da página
    tbl_pr.append(tbl_w)

    existing_tbl_ind = tbl_pr.find(qn("w:tblInd"))
    if existing_tbl_ind is not None:
        tbl_pr.remove(existing_tbl_ind)

    _set_table_borders(table)

    # Linha de título das assinaturas
    header_row = table.rows[0]
    tr_pr_0 = header_row._tr.get_or_add_trPr()
    tr_height_0 = OxmlElement("w:trHeight")
    tr_height_0.set(qn("w:val"), "480")
    tr_height_0.set(qn("w:hRule"), "atLeast")
    tr_pr_0.append(tr_height_0)

    client_name = _to_str(getattr(getattr(period.project, "client", None), "name", None))
    titles = (
        f"Responsável — {client_name}" if client_name != "-" else "Responsável contratante",
        f"Responsável — {COMPANY_LEGAL_NAME}",
    )
    for col_idx, title_text in enumerate(titles):
        cell = header_row.cells[col_idx]
        cell.text = title_text
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _remove_cell_shading(cell)
        _set_cell_borders(cell)
        _set_cell_padding(cell, padding_pt=6)
        _set_cell_width_pct(cell, 50)
        for paragraph in cell.paragraphs:
            _format_cell_paragraph(
                paragraph,
                font_size_pt=10,
                bold=True,
                alignment=WD_ALIGN_PARAGRAPH.CENTER,
            )

    # Linha ampla para assinatura física ou carimbo digital
    sig_row = table.rows[1]
    tr_pr_1 = sig_row._tr.get_or_add_trPr()
    tr_height_1 = OxmlElement("w:trHeight")
    tr_height_1.set(qn("w:val"), str(SIGNATURE_BOX_HEIGHT_TWIPS))
    tr_height_1.set(qn("w:hRule"), "atLeast")
    tr_pr_1.append(tr_height_1)

    sig_line = "_" * (62 if layout == "landscape" else 44)
    for col_idx in range(2):
        cell = sig_row.cells[col_idx]
        cell.text = ""
        cell.vertical_alignment = WD_ALIGN_VERTICAL.BOTTOM
        _remove_cell_shading(cell)
        _set_cell_borders(cell)
        _set_cell_padding(cell, padding_pt=10)
        _set_cell_width_pct(cell, 50)

        p_line = cell.paragraphs[0]
        p_line.add_run(sig_line)
        _format_cell_paragraph(
            p_line,
            font_size_pt=9,
            bold=False,
            alignment=WD_ALIGN_PARAGRAPH.CENTER,
        )
        p_line.paragraph_format.space_before = Pt(36)
        p_line.paragraph_format.space_after = Pt(3)

        p_label = cell.add_paragraph("Assinatura")
        _format_cell_paragraph(
            p_label,
            font_size_pt=8.5,
            bold=False,
            alignment=WD_ALIGN_PARAGRAPH.CENTER,
        )

    date_para = document.add_paragraph(LOCATION_DATE_LINE)
    date_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    date_para.paragraph_format.space_before = Pt(14)
    date_para.paragraph_format.space_after = Pt(0)
    for run in date_para.runs:
        run.font.name = PDF_FONT_FAMILY
        run.font.size = Pt(9.5)


def _clear_body_keep_sectpr(document: Document) -> None:
    body = document._body._element
    sect_pr = None
    for child in list(body):
        if child.tag.endswith("}sectPr"):
            sect_pr = child
        body.remove(child)
    if sect_pr is not None:
        body.append(sect_pr)


def _add_heading(document: Document, text: str, *, font_size_pt: float = 10.5) -> None:
    paragraph = document.add_paragraph(text)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for run in paragraph.runs:
        run.bold = True
        run.font.name = PDF_FONT_FAMILY
        run.font.size = Pt(font_size_pt)


def _add_top_body_spacing(document: Document) -> None:
    paragraph = document.add_paragraph("")
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(6)


def _set_table_width_and_indent(table) -> None:
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    tbl_pr = table._tbl.tblPr

    existing_tbl_w = tbl_pr.find(qn("w:tblW"))
    if existing_tbl_w is not None:
        tbl_pr.remove(existing_tbl_w)
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:type"), "pct")
    tbl_w.set(qn("w:w"), str(TABLE_WIDTH_PCT))
    tbl_pr.append(tbl_w)

    existing_tbl_ind = tbl_pr.find(qn("w:tblInd"))
    if existing_tbl_ind is not None:
        tbl_pr.remove(existing_tbl_ind)


def _set_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    shading = tbl_pr.find(qn("w:shd"))
    if shading is not None:
        tbl_pr.remove(shading)

    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)

    tbl_borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge_el = OxmlElement(f"w:{edge}")
        edge_el.set(qn("w:val"), "single")
        edge_el.set(qn("w:sz"), "8")
        edge_el.set(qn("w:space"), "0")
        edge_el.set(qn("w:color"), "000000")
        tbl_borders.append(edge_el)
    tbl_pr.append(tbl_borders)


def _set_cell_borders(cell) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcBorders"))
    if existing is not None:
        tc_pr.remove(existing)

    tc_borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        edge_el = OxmlElement(f"w:{edge}")
        edge_el.set(qn("w:val"), "single")
        edge_el.set(qn("w:sz"), "8")
        edge_el.set(qn("w:space"), "0")
        edge_el.set(qn("w:color"), "000000")
        tc_borders.append(edge_el)
    tc_pr.append(tc_borders)


def _remove_cell_shading(cell) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = tc_pr.find(qn("w:shd"))
    if shading is not None:
        tc_pr.remove(shading)


def _set_cell_padding(cell, padding_pt: int = 2) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcMar"))
    if existing is not None:
        tc_pr.remove(existing)

    tc_mar = OxmlElement("w:tcMar")
    for edge in ("top", "left", "bottom", "right"):
        edge_el = OxmlElement(f"w:{edge}")
        edge_el.set(qn("w:w"), str(padding_pt * 20))
        edge_el.set(qn("w:type"), "dxa")
        tc_mar.append(edge_el)
    tc_pr.append(tc_mar)


def _set_cell_width_pct(cell, width_pct: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcW"))
    if existing is not None:
        tc_pr.remove(existing)

    tc_w = OxmlElement("w:tcW")
    tc_w.set(qn("w:type"), "pct")
    tc_w.set(qn("w:w"), str(width_pct * 50))
    tc_pr.append(tc_w)


def _format_cell_paragraph(paragraph, *, font_size_pt: float, bold: bool, alignment) -> None:
    paragraph.alignment = alignment
    paragraph_format = paragraph.paragraph_format
    paragraph_format.space_before = Pt(0)
    paragraph_format.space_after = Pt(0)
    paragraph_format.left_indent = Pt(0)
    paragraph_format.right_indent = Pt(0)
    for run in paragraph.runs:
        run.bold = bold
        run.font.name = PDF_FONT_FAMILY
        run.font.size = Pt(font_size_pt)


def _style_table(table, *, column_widths: list[int] | None, description_columns: set[int]) -> None:
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_width_and_indent(table)
    _set_table_borders(table)

    for row in table.rows:
        for col_idx, cell in enumerate(row.cells):
            _remove_cell_shading(cell)
            _set_cell_borders(cell)
            _set_cell_padding(cell, padding_pt=2)
            if column_widths is not None and col_idx < len(column_widths):
                _set_cell_width_pct(cell, column_widths[col_idx])

    for row_idx, row in enumerate(table.rows):
        is_header = row_idx == 0
        font_size = HEADER_FONT_SIZE_PT if is_header else BODY_FONT_SIZE_PT
        is_bold = is_header
        for col_idx, cell in enumerate(row.cells):
            alignment = WD_ALIGN_PARAGRAPH.CENTER
            if col_idx in description_columns and not is_header:
                alignment = WD_ALIGN_PARAGRAPH.LEFT
            for paragraph in cell.paragraphs:
                _format_cell_paragraph(
                    paragraph,
                    font_size_pt=font_size,
                    bold=is_bold,
                    alignment=alignment,
                )


def _add_table(
    document: Document,
    headers: list[str],
    rows: list[list[str]],
    *,
    column_widths: list[int] | None = None,
    description_columns: set[int] | None = None,
) -> None:
    table = document.add_table(rows=1, cols=len(headers))
    header_cells = table.rows[0].cells
    for idx, header in enumerate(headers):
        header_cells[idx].text = header

    for row_values in rows:
        row = table.add_row().cells
        for idx, value in enumerate(row_values):
            row[idx].text = value

    _style_table(
        table,
        column_widths=column_widths,
        description_columns=description_columns or set(),
    )


def _build_period_data(period: MeasurementPeriod) -> dict:
    lines = list(
        period.lines.select_related("item__unit", "location", "extra_unit")
        .prefetch_related("histories")
        .order_by("id")
    )
    contracted_lines = [line for line in lines if line.line_kind == MeasurementLineKind.CONTRACTED and line.item_id]
    extra_lines = [line for line in lines if line.line_kind == MeasurementLineKind.EXTRA]

    contracted_lines_by_item: dict[int, list] = {}
    for line in contracted_lines:
        contracted_lines_by_item.setdefault(line.item_id, []).append(line)

    previous_by_item = get_items_cumulative_map(
        period.project,
        set(contracted_lines_by_item.keys()),
        period.number - 1,
    )

    effective_by_line: dict[int, Decimal] = {}
    excess_by_line: dict[int, Decimal] = {}
    period_effective_by_item: dict[int, Decimal] = {}

    for item_id, item_lines in contracted_lines_by_item.items():
        previous = previous_by_item.get(item_id, Decimal("0"))
        contracted_qty = item_lines[0].item.qty_contracted or Decimal("0")
        remaining = contracted_qty - previous
        total_effective = Decimal("0")

        for line in sorted(item_lines, key=lambda current: current.id):
            qty_period = line.qty_period or Decimal("0")
            available = max(remaining, Decimal("0"))
            effective_qty = min(qty_period, available)
            excess_qty = max(qty_period - effective_qty, Decimal("0"))
            remaining -= effective_qty
            total_effective += effective_qty
            effective_by_line[line.id] = effective_qty
            excess_by_line[line.id] = excess_qty

        period_effective_by_item[item_id] = total_effective

    contracted_rows: list[list[str]] = []
    excedentes_rows: list[list[str]] = []

    for line in contracted_lines:
        effective_qty = effective_by_line.get(line.id, Decimal("0"))
        excess_qty = excess_by_line.get(line.id, Decimal("0"))
        previous = previous_by_item.get(line.item_id, Decimal("0"))
        accumulated = previous + period_effective_by_item.get(line.item_id, Decimal("0"))
        contracted_qty = line.item.qty_contracted or Decimal("0")
        balance = contracted_qty - accumulated
        percent = (accumulated / contracted_qty * Decimal("100")) if contracted_qty > 0 else Decimal("0")
        unit_price = (line.item.pu_material or Decimal("0")) + (line.item.pu_labor or Decimal("0"))
        line_value = effective_qty * unit_price

        contracted_rows.append(
            [
                _to_str(line.item.eap_code),
                _to_str(line.item.description),
                _location_str(line),
                _format_br_decimal(effective_qty, 3),
                _format_br_decimal(previous, 3),
                _format_br_decimal(accumulated, 3),
                _format_br_decimal(contracted_qty, 3),
                _format_br_decimal(balance, 3),
                f"{_format_br_decimal(percent, 2)}%",
                _format_money_br(line_value),
                _to_str(line.excess_justification or line.note or "-"),
            ]
        )

        if excess_qty > 0:
            excedentes_rows.append(
                [
                    _to_str(line.item.eap_code),
                    _to_str(line.item.description),
                    _location_str(line),
                    _format_br_decimal(contracted_qty, 3),
                    _format_br_decimal(excess_qty, 3),
                    _format_money_br(excess_qty * unit_price),
                    _to_str(line.excess_justification or "-"),
                ]
            )

    extra_rows: list[list[str]] = []
    for line in extra_lines:
        total_line = (line.qty_period or Decimal("0")) * (
            (line.extra_pu_material or Decimal("0")) + (line.extra_pu_labor or Decimal("0"))
        )
        extra_rows.append(
            [
                _to_str(line.extra_description),
                _to_str(getattr(line.extra_unit, "code", "-")),
                _to_str(getattr(line.location, "code", "-")),
                _format_br_decimal(line.qty_period or Decimal("0"), 3),
                _format_money_br(line.extra_pu_material or Decimal("0")),
                _format_money_br(line.extra_pu_labor or Decimal("0")),
                _format_money_br(total_line),
                _to_str(line.justification or "-"),
            ]
        )

    paid = (
        period.settlements.filter(status=SettlementStatus.ACTIVE)
        .aggregate(total=Coalesce(Sum("amount"), Decimal("0")))
        .get("total")
        or Decimal("0")
    )
    total_due = (
        period.total_indexed_snapshot
        if (period.total_indexed_snapshot or Decimal("0")) > 0
        else (period.total_total_snapshot or Decimal("0"))
    )
    balance_due = max(total_due - paid, Decimal("0"))

    return {
        "contracted_rows": contracted_rows,
        "extra_rows": extra_rows,
        "excedentes_rows": excedentes_rows,
        "paid": paid,
        "total_due": total_due,
        "balance_due": balance_due,
    }


def _column_config(layout: str) -> dict:
    if layout == "landscape":
        return {
            "contracted": [6, 33, 8, 6, 6, 6, 6, 6, 5, 8, 10],
            "extras": [36, 6, 6, 7, 9, 9, 9, 18],
            "excedentes": [8, 34, 10, 10, 10, 11, 17],
            "summary": [45, 55],
            "signatures": [50, 50],
        }
    return {
        "contracted": [7, 25, 8, 7, 7, 7, 7, 7, 6, 9, 10],
        "extras": [28, 7, 7, 8, 10, 10, 10, 20],
        "excedentes": [9, 30, 11, 10, 10, 12, 18],
        "summary": [45, 55],
        "signatures": [50, 50],
    }


def _render_docx_content(document: Document, period: MeasurementPeriod, layout: str) -> None:
    data = _build_period_data(period)
    columns = _column_config(layout)

    _add_top_body_spacing(document)
    _add_heading(document, f"BOLETIM DE MEDIÇÃO — {period.project.name}", font_size_pt=12)
    _add_heading(
        document,
        (
            f"MEDIÇÃO {period.number:02d} | REF {period.ref_month:%m/%Y} | "
            f"PERÍODO {period.start_date:%d/%m/%Y} A {period.end_date:%d/%m/%Y}"
        ),
        font_size_pt=10,
    )
    document.add_paragraph("")

    _add_heading(document, "A) ITENS CONTRATADOS")
    if data["contracted_rows"]:
        _add_table(
            document,
            [
                "EAP",
                "Descrição",
                "Local",
                "Qtd período",
                "Anterior",
                "Acumulado",
                "Contratado",
                "Saldo",
                "%",
                "Valor período",
                "Observação / Justif.",
            ],
            data["contracted_rows"],
            column_widths=columns["contracted"],
            description_columns={1, 10},
        )
    else:
        document.add_paragraph("Sem itens contratados.")
    document.add_page_break()

    _add_heading(document, "B) ITENS EXTRAS")
    if data["extra_rows"]:
        _add_table(
            document,
            [
                "Descrição",
                "Unidade",
                "Local",
                "Qtd",
                "PU material",
                "PU mão de obra",
                "Total",
                "Justificativa",
            ],
            data["extra_rows"],
            column_widths=columns["extras"],
            description_columns={0, 7},
        )
    else:
        document.add_paragraph("Sem itens extras.")
    document.add_page_break()

    if data["excedentes_rows"]:
        _add_heading(document, "C) EXCEDENTES")
        _add_table(
            document,
            ["EAP", "Descrição", "Local", "Contratado", "Excedente", "Valor excedente", "Justificativa"],
            data["excedentes_rows"],
            column_widths=columns["excedentes"],
            description_columns={1, 6},
        )
        document.add_page_break()

    _add_heading(document, "D) RESUMO FINANCEIRO E ASSINATURAS")
    _add_table(
        document,
        ["Campo", "Valor"],
        [
            ["Total material", _format_money_br(period.total_material_snapshot)],
            ["Total mão de obra", _format_money_br(period.total_labor_snapshot)],
            ["Total medição", _format_money_br(period.total_total_snapshot)],
            ["Total corrigido (INCC)", _format_money_br(data["total_due"])],
            ["INCC código", _to_str(period.index_code_snapshot or "-")],
            ["INCC fator", _format_br_decimal(period.index_factor_snapshot or Decimal("1"), 6)],
            ["Vencimento", period.due_date.strftime("%d/%m/%Y") if period.due_date else "-"],
            [
                "Status financeiro",
                FINANCIAL_STATUS_LABELS.get(period.financial_status, period.financial_status),
            ],
            ["Recebido (ativo)", _format_money_br(data["paid"])],
            ["Saldo a receber", _format_money_br(data["balance_due"])],
        ],
        column_widths=columns["summary"],
        description_columns={0},
    )

    document.add_paragraph("")
    _add_signature_table(document, period, layout)


def _atomic_write_pdf(source_pdf_path: Path, target_pdf_path: Path) -> None:
    target_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target_pdf_path.with_name(f".{target_pdf_path.name}.{os.getpid()}.tmp")
    try:
        shutil.copy2(str(source_pdf_path), str(tmp_target))
        os.replace(str(tmp_target), str(target_pdf_path))
    finally:
        if tmp_target.exists():
            tmp_target.unlink(missing_ok=True)


def generate_pdf_boletim(period_id: int, layout: str = "landscape", *, created_by=None):
    period = MeasurementPeriod.objects.select_related("project__client").get(pk=period_id)

    normalized_layout = (layout or "landscape").strip().lower()
    is_valid_layout = normalized_layout in {"portrait", "landscape"}
    layout_token = normalized_layout if is_valid_layout else "invalid"

    template_name = LANDSCAPE_TEMPLATE_NAME if normalized_layout == "landscape" else PORTRAIT_TEMPLATE_NAME

    project_id = period.project_id
    slug_project = slugify(period.project.name) or f"project-{project_id}"
    filename = f"Medicao_{period.number:02d}_{period.ref_month:%Y-%m}_{slug_project}_{layout_token}.pdf"
    exports_root = get_exports_dir()
    export_dir = exports_root / str(project_id)
    target_pdf_path = export_dir / filename
    relative_file_path = str(target_pdf_path.relative_to(exports_root))
    pdf_timeout = int(getattr(settings, "OBRASYS_PDF_TIMEOUT_SECONDS", DEFAULT_PDF_TIMEOUT_SECONDS))

    try:
        if not is_valid_layout:
            raise ValidationError("Layout invalido. Use 'portrait' ou 'landscape'.")

        if period.workflow_status in {WorkflowStatus.DRAFT, WorkflowStatus.CANCELLED}:
            raise ValidationError("O Boletim PDF timbrado so pode ser gerado para medicoes finalizadas (fora de DRAFT/CANCELLED).")

        try:
            template_path = get_template_path(template_name)
        except FileNotFoundError as exc:
            if normalized_layout == "landscape":
                raise ValidationError(
                    "Template landscape ausente. Crie/copie "
                    "assets/templates/modelo_boletim_landscape.docx."
                ) from exc
            raise ValidationError("Template portrait ausente: assets/templates/modelo_boletim.docx.") from exc

        with tempfile.TemporaryDirectory(prefix="obrasys-boletim-") as temp_dir:
            tmp_dir_path = Path(temp_dir)
            temp_docx_path = tmp_dir_path / f"boletim_{period.id}.docx"

            document = Document(str(template_path))
            _apply_document_font(document)
            _configure_header(document, normalized_layout)
            _clear_body_keep_sectpr(document)
            _render_docx_content(document, period, normalized_layout)
            document.save(str(temp_docx_path))

            generated_pdf = convert_docx_to_pdf(temp_docx_path, tmp_dir_path, timeout=pdf_timeout)
            _atomic_write_pdf(generated_pdf, target_pdf_path)

        export_record = MeasurementExport.objects.create(
            project=period.project,
            period=period,
            export_type=ExportType.PDF_TIMBRADO,
            file_path=relative_file_path,
            status=ExportStatus.OK,
            summary_json={"layout": normalized_layout},
            created_by=created_by if getattr(created_by, "is_authenticated", False) else None,
        )
        return export_record, target_pdf_path

    except Exception as exc:
        export_record = MeasurementExport.objects.create(
            project=period.project,
            period=period,
            export_type=ExportType.PDF_TIMBRADO,
            file_path=relative_file_path,
            status=ExportStatus.ERROR,
            error_message=str(exc),
            summary_json={"layout": normalized_layout},
            created_by=created_by if getattr(created_by, "is_authenticated", False) else None,
        )
        return export_record, None
