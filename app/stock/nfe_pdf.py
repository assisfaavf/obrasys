import re
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from django.utils import timezone

from utils.pdf import convert_docx_to_pdf

NS = {"n": "http://www.portalfiscal.inf.br/nfe"}
FONT_FAMILY = "Liberation Sans"
DEFAULT_TIMEOUT_SECONDS = 45

FREIGHT_MODES = {
    "0": "0 - Por conta do Emitente (CIF)",
    "1": "1 - Por conta do Destinatário (FOB)",
    "2": "2 - Por conta de Terceiros",
    "3": "3 - Transporte Próprio pelo Remetente",
    "4": "4 - Transporte Próprio pelo Destinatário",
    "9": "9 - Sem Ocorrência de Transporte",
}


def _clean_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _format_document(doc: str) -> str:
    digits = re.sub(r"\D", "", doc or "")
    if len(digits) == 14:
        return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}"
    if len(digits) == 11:
        return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"
    return doc or "-"


def _format_cep(cep: str) -> str:
    digits = re.sub(r"\D", "", cep or "")
    if len(digits) == 8:
        return f"{digits[:5]}-{digits[5:]}"
    return cep or ""


def _format_access_key(key: str) -> str:
    digits = re.sub(r"\D", "", key or "")
    if len(digits) == 44:
        return " ".join(digits[i : i + 4] for i in range(0, 44, 4))
    return key or "-"


def _format_iso_datetime(raw: str) -> str:
    text = _clean_text(raw)
    if not text:
        return "-"
    try:
        parsed = datetime.fromisoformat(text)
        if "T" in text:
            return parsed.strftime("%d/%m/%Y %H:%M")
        return parsed.strftime("%d/%m/%Y")
    except ValueError:
        if len(text) >= 10:
            try:
                parsed_date = datetime.strptime(text[:10], "%Y-%m-%d")
                return parsed_date.strftime("%d/%m/%Y")
            except ValueError:
                pass
    return text


def _to_decimal(raw, default: Decimal = Decimal("0")) -> Decimal:
    if raw is None or raw == "":
        return default
    try:
        return Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


def _format_money(value: Decimal | None) -> str:
    if value is None:
        return "-"
    quantized = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    formatted = f"{quantized:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"R$ {formatted}"


def _format_qty(value: Decimal | None) -> str:
    if value is None:
        return "-"
    dec = Decimal(value)
    if dec == dec.to_integral_value():
        return f"{int(dec):,}".replace(",", ".")
    formatted = f"{dec.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP):,.3f}"
    formatted = formatted.replace(",", "_").replace(".", ",").replace("_", ".")
    return formatted.rstrip("0").rstrip(",")


def _format_address(node, tag: str) -> str:
    if node is None:
        return "-"
    addr = node.find(f"n:{tag}", NS)
    if addr is None:
        return "-"

    def f(name: str) -> str:
        return _clean_text(addr.findtext(f"n:{name}", namespaces=NS))

    street = f("xLgr")
    number = f("nro")
    comp = f("xCpl")
    district = f("xBairro")
    city = f("xMun")
    uf = f("UF")
    cep = _format_cep(f("CEP"))
    phone = f("fone")

    parts = []
    if street:
        parts.append(f"{street}, {number}" if number else street)
    if comp:
        parts.append(comp)
    if district:
        parts.append(district)
    if city or uf:
        parts.append(f"{city} - {uf}" if city and uf else (city or uf))
    if cep:
        parts.append(f"CEP {cep}")
    if phone:
        parts.append(f"Fone: {phone}")
    return " · ".join(parts) if parts else "-"


def extract_nfe_pdf_data(receipt) -> dict:
    """Extrai dados completos da NF-e a partir do XML original ou dos registros do recebimento."""
    data = {
        "has_xml": False,
        "number": _clean_text(receipt.invoice_number) or "-",
        "series": "-",
        "operation_type": "1 - Saída",
        "nature": "-",
        "access_key": _clean_text(receipt.access_key),
        "access_key_formatted": _format_access_key(receipt.access_key or ""),
        "protocol": "-",
        "protocol_date": "-",
        "protocol_status": "",
        "issued_at": receipt.issued_on.strftime("%d/%m/%Y") if receipt.issued_on else "-",
        "received_on": receipt.received_on.strftime("%d/%m/%Y") if receipt.received_on else "-",
        "emitter_name": _clean_text(receipt.source) or "-",
        "emitter_fantasy": "",
        "emitter_doc": _format_document(receipt.supplier_document or ""),
        "emitter_ie": "-",
        "emitter_address": "-",
        "dest_name": _clean_text(getattr(receipt.destination, "name", "")) or "-",
        "dest_doc": "-",
        "dest_ie": "-",
        "dest_address": "-",
        "freight_mode": "-",
        "carrier_name": "",
        "totals": {
            "vProd": Decimal("0"),
            "vFrete": Decimal("0"),
            "vDesc": Decimal("0"),
            "vOutro": Decimal("0"),
            "vIPI": Decimal("0"),
            "vICMS": Decimal("0"),
            "vNF": Decimal("0"),
        },
        "items": [],
        "additional_info": "",
        "receipt_id": receipt.pk,
        "destination_label": str(receipt.destination),
        "project_name": str(receipt.destination.project) if receipt.destination.project_id else "Estoque Central",
        "confirmed_label": (
            f"Confirmado em {timezone.localtime(receipt.confirmed_at):%d/%m/%Y %H:%M}"
            + (f" por {receipt.confirmed_by}" if receipt.confirmed_by_id else "")
            if receipt.confirmed_at
            else "Pendente de confirmação"
        ),
    }

    xml_bytes = bytes(receipt.original_xml) if receipt.original_xml else b""
    parsed_xml = False
    if xml_bytes:
        try:
            root = fromstring(xml_bytes, forbid_dtd=True)
            info = root.find("n:NFe/n:infNFe", NS)
            protocol = root.find("n:protNFe/n:infProt", NS)
            if info is not None:
                parsed_xml = True
                data["has_xml"] = True

                def field(node, path: str) -> str:
                    if node is None:
                        return ""
                    return _clean_text(node.findtext(path, namespaces=NS))

                data["number"] = field(info, "n:ide/n:nNF") or data["number"]
                data["series"] = field(info, "n:ide/n:serie") or "-"
                tp_nf = field(info, "n:ide/n:tpNF")
                if tp_nf == "0":
                    data["operation_type"] = "0 - Entrada"
                elif tp_nf == "1":
                    data["operation_type"] = "1 - Saída"
                data["nature"] = field(info, "n:ide/n:natOp") or "-"
                dh_emi = field(info, "n:ide/n:dhEmi") or field(info, "n:ide/n:dEmi")
                if dh_emi:
                    data["issued_at"] = _format_iso_datetime(dh_emi)

                if protocol is not None:
                    ch = field(protocol, "n:chNFe") or data["access_key"]
                    data["access_key"] = ch
                    data["access_key_formatted"] = _format_access_key(ch)
                    n_prot = field(protocol, "n:nProt")
                    dh_rec = _format_iso_datetime(field(protocol, "n:dhRecbto"))
                    c_stat = field(protocol, "n:cStat")
                    x_motivo = field(protocol, "n:xMotivo")
                    if n_prot:
                        data["protocol"] = f"{n_prot} - {dh_rec}" if dh_rec != "-" else n_prot
                    elif c_stat:
                        data["protocol"] = f"Status SEFAZ {c_stat}" + (f" ({x_motivo})" if x_motivo else "")
                    data["protocol_status"] = x_motivo

                emit = info.find("n:emit", NS)
                if emit is not None:
                    data["emitter_name"] = field(emit, "n:xNome") or data["emitter_name"]
                    data["emitter_fantasy"] = field(emit, "n:xFant")
                    emit_doc = field(emit, "n:CNPJ") or field(emit, "n:CPF")
                    if emit_doc:
                        data["emitter_doc"] = _format_document(emit_doc)
                    data["emitter_ie"] = field(emit, "n:IE") or "-"
                    data["emitter_address"] = _format_address(emit, "enderEmit")

                dest = info.find("n:dest", NS)
                if dest is not None:
                    data["dest_name"] = field(dest, "n:xNome") or data["dest_name"]
                    dest_doc = field(dest, "n:CNPJ") or field(dest, "n:CPF")
                    if dest_doc:
                        data["dest_doc"] = _format_document(dest_doc)
                    data["dest_ie"] = field(dest, "n:IE") or "-"
                    data["dest_address"] = _format_address(dest, "enderDest")

                transp = info.find("n:transp", NS)
                if transp is not None:
                    mod_frete = field(transp, "n:modFrete")
                    data["freight_mode"] = FREIGHT_MODES.get(mod_frete, mod_frete or "-")
                    data["carrier_name"] = field(transp, "n:transporta/n:xNome")

                computed_vprod = Decimal("0")
                for det in info.findall("n:det", NS):
                    n_item = det.get("nItem", "")
                    code = field(det, "n:prod/n:cProd") or "-"
                    desc = field(det, "n:prod/n:xProd") or "-"
                    ncm = field(det, "n:prod/n:NCM") or "-"
                    cfop = field(det, "n:prod/n:CFOP") or "-"
                    unit = field(det, "n:prod/n:uCom") or "-"
                    qty = _to_decimal(field(det, "n:prod/n:qCom"))
                    raw_unit_price = field(det, "n:prod/n:vUnCom")
                    raw_total = field(det, "n:prod/n:vProd")
                    unit_price = _to_decimal(raw_unit_price) if raw_unit_price else None
                    line_total = _to_decimal(raw_total) if raw_total else None
                    if line_total is None and unit_price is not None:
                        line_total = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if unit_price is None and line_total is not None and qty > 0:
                        unit_price = (line_total / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    if line_total is not None:
                        computed_vprod += line_total
                    data["items"].append(
                        {
                            "number": n_item or str(len(data["items"]) + 1),
                            "code": code,
                            "description": desc,
                            "ncm": ncm,
                            "cfop": cfop,
                            "unit": unit,
                            "qty": qty,
                            "unit_price": unit_price,
                            "total": line_total,
                        }
                    )

                icms_tot = info.find("n:total/n:ICMSTot", NS)
                if icms_tot is not None:
                    data["totals"]["vProd"] = _to_decimal(field(icms_tot, "n:vProd"), computed_vprod)
                    data["totals"]["vFrete"] = _to_decimal(field(icms_tot, "n:vFrete"))
                    data["totals"]["vDesc"] = _to_decimal(field(icms_tot, "n:vDesc"))
                    data["totals"]["vOutro"] = _to_decimal(field(icms_tot, "n:vOutro"))
                    data["totals"]["vIPI"] = _to_decimal(field(icms_tot, "n:vIPI"))
                    data["totals"]["vICMS"] = _to_decimal(field(icms_tot, "n:vICMS"))
                    data["totals"]["vNF"] = _to_decimal(field(icms_tot, "n:vNF"), data["totals"]["vProd"])
                else:
                    data["totals"]["vProd"] = computed_vprod
                    data["totals"]["vNF"] = computed_vprod

                data["additional_info"] = field(info, "n:infAdic/n:infCpl")
        except (ParseError, DefusedXmlException, ValueError):
            parsed_xml = False

    if not parsed_xml:
        computed_total = Decimal("0")
        for item in receipt.items.all().order_by("number"):
            unit_price = item.original_unit_price
            line_total = (
                (item.original_quantity * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if unit_price is not None
                else None
            )
            if line_total is not None:
                computed_total += line_total
            data["items"].append(
                {
                    "number": str(item.number),
                    "code": item.supplier_code or "-",
                    "description": item.description,
                    "ncm": "-",
                    "cfop": "-",
                    "unit": item.original_unit,
                    "qty": item.original_quantity,
                    "unit_price": unit_price,
                    "total": line_total,
                }
            )
        data["totals"]["vProd"] = computed_total
        data["totals"]["vNF"] = computed_total
        data["additional_info"] = "Espelho gerado a partir dos dados cadastrados no Obrasys (XML original não anexado)."

    return data


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _set_cell_margins(cell, top=55, bottom=55, left=80, right=80) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table, color: str = "444444", size: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), size)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def _set_table_width_cm(table, col_widths_cm: list[float]) -> None:
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout"):
        existing = tbl_pr.find(qn(tag))
        if existing is not None:
            tbl_pr.remove(existing)
    total_dxa = sum(int(round(w * 566.929)) for w in col_widths_cm)
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)
    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)

    existing_grid = table._tbl.find(qn("w:tblGrid"))
    if existing_grid is not None:
        table._tbl.remove(existing_grid)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in col_widths_cm:
        grid_col = OxmlElement("w:gridCol")
        grid_col.set(qn("w:w"), str(int(round(w * 566.929))))
        tbl_grid.append(grid_col)
    tbl_pr.addnext(tbl_grid)

    for row in table.rows:
        for cell, width in zip(row.cells, col_widths_cm):
            cell.width = Cm(width)
            tc_pr = cell._tc.get_or_add_tcPr()
            existing_tc_w = tc_pr.find(qn("w:tcW"))
            if existing_tc_w is not None:
                tc_pr.remove(existing_tc_w)
            tc_w = OxmlElement("w:tcW")
            tc_w.set(qn("w:w"), str(int(round(width * 566.929))))
            tc_w.set(qn("w:type"), "dxa")
            tc_pr.append(tc_w)


def _add_label_value(cell, label: str, value: str, *, bold_value: bool = False, size: float = 8.0, align=WD_ALIGN_PARAGRAPH.LEFT) -> None:
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    _set_cell_margins(cell, top=45, bottom=45, left=75, right=75)
    p = cell.paragraphs[0]
    p.alignment = align
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.12
    lbl_run = p.add_run(label.upper())
    lbl_run.font.name = FONT_FAMILY
    lbl_run.font.size = Pt(6.2)
    lbl_run.font.bold = True
    lbl_run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    lbl_run.add_break()
    val_run = p.add_run(value or "-")
    val_run.font.name = FONT_FAMILY
    val_run.font.size = Pt(size)
    val_run.font.bold = bold_value


def _add_section_heading(document: Document, title: str) -> None:
    p = document.add_paragraph()
    p.paragraph_format.space_before = Pt(7)
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title)
    run.font.name = FONT_FAMILY
    run.font.size = Pt(8.0)
    run.font.bold = True
    run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x5F)


def build_nfe_docx(data: dict) -> Document:
    """Monta documento DOCX em formato DANFE simplificado pronto para conversão em PDF."""
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(1.0)
    section.right_margin = Cm(1.0)
    section.top_margin = Cm(1.0)
    section.bottom_margin = Cm(1.0)

    normal = doc.styles["Normal"]
    normal.font.name = FONT_FAMILY
    normal.font.size = Pt(8.0)

    # 1. Cabeçalho DANFE (19.0 cm útil = 7.4 + 3.6 + 8.0)
    header_tbl = doc.add_table(rows=2, cols=3)
    _set_table_borders(header_tbl)
    _set_table_width_cm(header_tbl, [7.4, 3.6, 8.0])

    emit_cell = header_tbl.cell(0, 0).merge(header_tbl.cell(1, 0))
    _set_cell_margins(emit_cell, top=60, bottom=60, left=80, right=80)
    emit_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    p_emit = emit_cell.paragraphs[0]
    p_emit.paragraph_format.space_before = Pt(0)
    p_emit.paragraph_format.space_after = Pt(0)
    p_emit.paragraph_format.line_spacing = 1.15
    r_title = p_emit.add_run("IDENTIFICAÇÃO DO EMITENTE\n")
    r_title.font.name = FONT_FAMILY
    r_title.font.size = Pt(6.2)
    r_title.font.bold = True
    r_title.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    r_name = p_emit.add_run(data["emitter_name"])
    r_name.font.name = FONT_FAMILY
    r_name.font.size = Pt(9.5)
    r_name.font.bold = True
    if data["emitter_fantasy"] and data["emitter_fantasy"].casefold() != data["emitter_name"].casefold():
        r_fant = p_emit.add_run(f"\n{data['emitter_fantasy']}")
        r_fant.font.name = FONT_FAMILY
        r_fant.font.size = Pt(7.5)
    r_meta = p_emit.add_run(f"\nCNPJ/CPF: {data['emitter_doc']}  ·  IE: {data['emitter_ie']}")
    r_meta.font.name = FONT_FAMILY
    r_meta.font.size = Pt(7.5)
    if data["emitter_address"] and data["emitter_address"] != "-":
        r_addr = p_emit.add_run(f"\n{data['emitter_address']}")
        r_addr.font.name = FONT_FAMILY
        r_addr.font.size = Pt(7.0)

    danfe_cell = header_tbl.cell(0, 1).merge(header_tbl.cell(1, 1))
    _set_cell_margins(danfe_cell, top=60, bottom=60, left=60, right=60)
    _set_cell_shading(danfe_cell, "F3F6FA")
    danfe_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    p_danfe = danfe_cell.paragraphs[0]
    p_danfe.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_danfe.paragraph_format.space_before = Pt(0)
    p_danfe.paragraph_format.space_after = Pt(0)
    p_danfe.paragraph_format.line_spacing = 1.15
    r_d1 = p_danfe.add_run("DANFE\n")
    r_d1.font.name = FONT_FAMILY
    r_d1.font.size = Pt(12.0)
    r_d1.font.bold = True
    r_d1.font.color.rgb = RGBColor(0x1E, 0x3A, 0x5F)
    r_d2 = p_danfe.add_run("Documento Auxiliar da\nNota Fiscal Eletrônica\n")
    r_d2.font.name = FONT_FAMILY
    r_d2.font.size = Pt(6.5)
    r_d3 = p_danfe.add_run(f"\n{data['operation_type']}\n")
    r_d3.font.name = FONT_FAMILY
    r_d3.font.size = Pt(7.2)
    r_d4 = p_danfe.add_run(f"Nº {data['number']}\nSérie {data['series']}")
    r_d4.font.name = FONT_FAMILY
    r_d4.font.size = Pt(9.0)
    r_d4.font.bold = True

    key_cell = header_tbl.cell(0, 2)
    _add_label_value(key_cell, "Chave de acesso", data["access_key_formatted"], bold_value=True, size=7.8)

    prot_cell = header_tbl.cell(1, 2)
    _add_label_value(
        prot_cell,
        "Protocolo de autorização de uso",
        f"{data['protocol']}\nConsulta de autenticidade: www.nfe.fazenda.gov.br",
        size=7.0,
    )

    # 2. Natureza da operação + datas (19.0 cm = 10.6 + 4.2 + 4.2)
    nat_tbl = doc.add_table(rows=1, cols=3)
    _set_table_borders(nat_tbl)
    _set_table_width_cm(nat_tbl, [10.6, 4.2, 4.2])
    _add_label_value(nat_tbl.cell(0, 0), "Natureza da operação", data["nature"], size=8.0)
    _add_label_value(nat_tbl.cell(0, 1), "Data / Hora de emissão", data["issued_at"], size=8.0, align=WD_ALIGN_PARAGRAPH.CENTER)
    _add_label_value(nat_tbl.cell(0, 2), "Data de recebimento", data["received_on"], size=8.0, align=WD_ALIGN_PARAGRAPH.CENTER)

    # 3. Destinatário / Remetente
    _add_section_heading(doc, "DESTINATÁRIO / REMETENTE")
    dest_tbl = doc.add_table(rows=2, cols=3)
    _set_table_borders(dest_tbl)
    _set_table_width_cm(dest_tbl, [11.0, 4.5, 3.5])
    _add_label_value(dest_tbl.cell(0, 0), "Nome / Razão social", data["dest_name"], bold_value=True, size=8.0)
    _add_label_value(dest_tbl.cell(0, 1), "CNPJ / CPF", data["dest_doc"], size=8.0)
    _add_label_value(dest_tbl.cell(0, 2), "Inscrição estadual", data["dest_ie"], size=8.0)
    addr_merged = dest_tbl.cell(1, 0).merge(dest_tbl.cell(1, 2))
    _add_label_value(addr_merged, "Endereço", data["dest_address"], size=7.5)

    # 4. Totais da NF-e
    _add_section_heading(doc, "CÁLCULO DO IMPOSTO / TOTAIS DA NOTA")
    tot_tbl = doc.add_table(rows=1, cols=6)
    _set_table_borders(tot_tbl)
    _set_table_width_cm(tot_tbl, [3.2, 2.8, 2.8, 3.0, 3.2, 4.0])
    totals = data["totals"]
    _add_label_value(tot_tbl.cell(0, 0), "Valor dos produtos", _format_money(totals["vProd"]), size=8.0, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _add_label_value(tot_tbl.cell(0, 1), "Valor do frete", _format_money(totals["vFrete"]), size=8.0, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _add_label_value(tot_tbl.cell(0, 2), "Desconto", _format_money(totals["vDesc"]), size=8.0, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _add_label_value(tot_tbl.cell(0, 3), "Outras despesas", _format_money(totals["vOutro"]), size=8.0, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _add_label_value(tot_tbl.cell(0, 4), "Valor IPI / ICMS", f"{_format_money(totals['vIPI'])} / {_format_money(totals['vICMS'])}", size=7.3, align=WD_ALIGN_PARAGRAPH.RIGHT)
    _set_cell_shading(tot_tbl.cell(0, 5), "E8EEF5")
    _add_label_value(tot_tbl.cell(0, 5), "Valor total da NF-e", _format_money(totals["vNF"]), bold_value=True, size=9.0, align=WD_ALIGN_PARAGRAPH.RIGHT)

    # 5. Dados dos Produtos / Serviços (19.0 cm = 0.8 + 2.0 + 6.9 + 1.5 + 1.1 + 1.0 + 1.5 + 2.0 + 2.2)
    _add_section_heading(doc, f"DADOS DOS PRODUTOS / SERVIÇOS ({len(data['items'])} ITEM(NS))")
    col_widths = [0.8, 2.0, 6.9, 1.5, 1.1, 1.0, 1.5, 2.0, 2.2]
    headers = ["#", "Código", "Descrição do produto / serviço", "NCM", "CFOP", "Und", "Qtd.", "V. Unit.", "V. Total"]
    items_tbl = doc.add_table(rows=1, cols=len(headers))
    _set_table_borders(items_tbl)

    hdr_row = items_tbl.rows[0]
    hdr_row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    hdr_row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    for idx, (cell, text) in enumerate(zip(hdr_row.cells, headers)):
        cell.width = Cm(col_widths[idx])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(cell, "E8EEF5")
        _set_cell_margins(cell, top=50, bottom=50, left=45, right=45)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT if idx == 2 else (WD_ALIGN_PARAGRAPH.RIGHT if idx >= 6 else WD_ALIGN_PARAGRAPH.CENTER)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(text)
        r.font.name = FONT_FAMILY
        r.font.size = Pt(7.0)
        r.font.bold = True

    for item in data["items"]:
        row = items_tbl.add_row()
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        values = [
            item["number"],
            item["code"],
            item["description"],
            item["ncm"],
            item["cfop"],
            item["unit"],
            _format_qty(item["qty"]),
            _format_money(item["unit_price"]),
            _format_money(item["total"]),
        ]
        for idx, (cell, val) in enumerate(zip(row.cells, values)):
            cell.width = Cm(col_widths[idx])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_margins(cell, top=40, bottom=40, left=45, right=45)
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT if idx in (1, 2) else (WD_ALIGN_PARAGRAPH.RIGHT if idx >= 6 else WD_ALIGN_PARAGRAPH.CENTER)
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.08
            r = p.add_run(str(val))
            r.font.name = FONT_FAMILY
            r.font.size = Pt(7.0)

    _set_table_width_cm(items_tbl, col_widths)

    # 6. Transporte & Dados do Recebimento Obrasys
    _add_section_heading(doc, "DADOS ADICIONAIS E REGISTRO NO OBRASYS")
    info_tbl = doc.add_table(rows=2, cols=2)
    _set_table_borders(info_tbl)
    _set_table_width_cm(info_tbl, [9.5, 9.5])
    freight_text = data["freight_mode"]
    if data["carrier_name"]:
        freight_text = f"{freight_text} · Transportadora: {data['carrier_name']}"
    _add_label_value(info_tbl.cell(0, 0), "Modalidade do frete", freight_text, size=7.5)
    _add_label_value(
        info_tbl.cell(0, 1),
        "Recebimento no Obrasys",
        f"Recebimento #{data['receipt_id']} · {data['project_name']} ({data['destination_label']}) · {data['confirmed_label']}",
        size=7.5,
    )
    add_merged = info_tbl.cell(1, 0).merge(info_tbl.cell(1, 1))
    _add_label_value(add_merged, "Informações complementares", data["additional_info"] or "-", size=7.0)

    return doc


def generate_nfe_pdf_bytes(receipt, *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> tuple[bytes, str]:
    """Gera o PDF (DANFE simplificado) da NF-e em memória e retorna (bytes, filename)."""
    data = extract_nfe_pdf_data(receipt)
    doc = build_nfe_docx(data)
    number_slug = re.sub(r"[^0-9A-Za-z_-]", "", data["number"] or "") or str(receipt.pk)
    key_suffix = re.sub(r"\D", "", data["access_key"] or "")[:8]
    filename = f"NFe_{number_slug}_{key_suffix}.pdf" if key_suffix else f"NFe_{number_slug}.pdf"

    with tempfile.TemporaryDirectory(prefix="obrasys-nfe-pdf-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        docx_path = tmp_path / "nfe.docx"
        doc.save(docx_path)
        pdf_path = convert_docx_to_pdf(docx_path, tmp_path, timeout=timeout)
        return pdf_path.read_bytes(), filename
