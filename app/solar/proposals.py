from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import slugify
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.shared import Inches, Pt

from utils.pdf import convert_docx_to_pdf


FINANCING_FACTORS = {
    24: Decimal("0.0588281"),
    36: Decimal("0.0416719"),
    48: Decimal("0.0327813"),
    60: Decimal("0.0281719"),
}
TEMPLATE = Path(__file__).parent / "assets" / "proposta_solar.docx"
PDF_TEMPLATE = TEMPLATE.with_name("proposta_solar_pdf.docx")
CENT = Decimal("0.01")


def decimal_br(value):
    return format(value, ",.2f").translate(str.maketrans(",.", ".,"))


def money(value):
    return f"R$ {decimal_br(value.quantize(CENT, rounding=ROUND_HALF_UP))}"


def add_simulation_table(document, columns, rows):
    table = document.add_table(rows=1, cols=len(columns), style="Table Grid")
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for column, (_, width) in zip(table.columns, columns):
        column.width = Inches(width)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for cell, (label, _) in zip(table.rows[0].cells, columns):
        cell.paragraphs[0].add_run(label).bold = True
    for values, highlighted in rows:
        row = table.add_row()
        for cell, value in zip(row.cells, values):
            cell.paragraphs[0].add_run(value).bold = highlighted
    for row in table.rows:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for cell, (_, width) in zip(row.cells, columns):
            cell.width = Inches(width)


def append_simulation(document, simulation):
    for paragraph in reversed(document.paragraphs):
        if paragraph.text.strip() or paragraph._element.xpath(".//w:pict | .//w:drawing"):
            break
        paragraph._p.getparent().remove(paragraph._p)

    def add_line(text, *, before=0, after=5):
        paragraph = document.add_paragraph(text)
        paragraph.paragraph_format.left_indent = Inches(0.48)
        paragraph.paragraph_format.right_indent = Inches(0.32)
        paragraph.paragraph_format.space_before = Pt(before)
        paragraph.paragraph_format.space_after = Pt(after)
        return paragraph

    heading = add_line("", after=12)
    heading.paragraph_format.page_break_before = True
    title = heading.add_run("Estimativas de geração e payback")
    title.bold = True
    title.font.size = Pt(14)

    payback = simulation["payback"]
    payback_text = f"{payback} meses" if payback is not None else "investimento não recuperado em 25 anos"
    for line in (
        f"Início estimado da operação: {simulation['start']:%m/%Y}",
        f"Produtividade média adotada: {decimal_br(simulation['yield_factor'])} kWh/kWp por mês",
        f"Geração estimada nos primeiros 12 meses: {decimal_br(simulation['annual'])} kWh",
        f"Investimento à vista: {money(simulation['investment'])}",
        f"Economia nas contas nos primeiros 12 meses: {money(simulation['savings'])}",
        f"Payback simples estimado: {payback_text}",
    ):
        add_line(line)

    caption = add_line("Energia e economia por unidade nos primeiros 12 meses", before=12)
    caption.runs[0].bold = True
    caption.paragraph_format.keep_with_next = True
    unit_rows = []
    for unit in simulation["units"]:
        share = f"{decimal_br(unit['share'])}%" if unit["share"] is not None else "—"
        unit_rows.append(((
            unit["name"], share, decimal_br(unit["allocated"]), decimal_br(unit["compensated"]), money(unit["savings"]),
        ), False))
    add_simulation_table(document, (
        ("Unidade", 1.68), ("Rateio", 0.72), ("Destinada (kWh)", 1.22), ("Compensada (kWh)", 1.33), ("Economia", 1.14),
    ), unit_rows)

    add_line(
        f"Perfil sazonal de Sobral, com autoconsumo de {simulation['direct_share']:.0f}% do consumo da geradora, "
        f"limitado à produção do mês. A economia considera iluminação pública residencial, mínimo de "
        f"{simulation['minimum_kwh']} kWh e tarifa estimada de {money(simulation['tariff'])}/kWh. "
        f"O Fio B integral estimado é de {money(simulation['fio_b'])}/kWh, com hipótese de incidência de "
        f"{simulation['future_share']:.0f}% a partir de 2029. O retorno usa a economia conjunta nas "
        "faturas, com tarifas de referência constantes.", before=10,
    )

    caption = add_line("Retorno do investimento mês a mês", before=12)
    caption.runs[0].bold = True
    caption.paragraph_format.keep_with_next = True
    timeline_rows = []
    for row in simulation["cash_flow"]:
        period = f"{row['month']:%m/%Y}" if row["month"] else "Investimento inicial"
        if row["payback"]:
            period += "\nInvestimento recuperado"
        timeline_rows.append(((period, money(row["savings"]), money(row["remaining"]), money(row["balance"])), row["payback"]))
    add_simulation_table(document, (
        ("Período", 1.95), ("Economia do mês", 1.25), ("Saldo a recuperar", 1.33), ("Resultado acumulado", 1.56),
    ), timeline_rows)


def build_proposal(data, *, template=TEMPLATE, simulation=None):
    today = timezone.localdate(timezone=ZoneInfo("America/Fortaleza"))
    total = data["total"]
    discount = data["discount"]
    cash = total * (1 - discount / 100)
    panel_count = data["panel_count"]
    inverter_count = (panel_count + 3) // 4
    discount_text = decimal_br(discount).rstrip("0").rstrip(",")
    issue_date = date_format(today, r"d \d\e F \d\e Y")
    replacements = {
        "{{data}}": f"Sobral – Ceará, {issue_date}",
        "{{cliente}}": f"AO CLIENTE {data['customer']}",
        "{{potencia}}": f"01-Potência instalada = {decimal_br(panel_count * data['panel_power'] / 1000)} kWp.",
        "{{paineis}}": f"02-Painéis: {panel_count} painéis fotovoltaicos, marca {data['panel_brand']}.",
        "{{microinversores}}": (
            f"03-Microinversores: {inverter_count} microinversores de "
            f"{decimal_br(data['inverter_power'])} kW, marca {data['inverter_brand']}."
        ),
        "{{local}}": f"Local da obra / serviço: {data['site']}.",
        "{{valor}}": f"Valor da obra / serviço: {money(total)}",
        "{{pagamento}}": (
            f"Condições de pagamento: {money(cash)} à vista ({discount_text}% de desconto) "
            f"ou 10x de {money(total / 10)} sem juros."
        ),
    }
    document = Document(template)
    for paragraph in document.paragraphs:
        for run in paragraph.runs:
            if run.text in replacements:
                run.text = replacements[run.text]

    table = document.tables[0]
    if data["financing"]:
        for row in tuple(table.rows)[1:]:
            term = int(row.cells[0].text)
            if data[f"include_{term}"]:
                payment = data[f"amount_{term}"]
                if payment is None:
                    payment = Decimal(round(total * FINANCING_FACTORS[term]))
                row.cells[1].paragraphs[0].runs[0].text = money(payment)
            else:
                row._tr.getparent().remove(row._tr)
    else:
        heading = next(p for p in document.paragraphs if p.text == "OPÇÃO DE FINANCIAMENTO")
        heading._p.getparent().remove(heading._p)
        table._tbl.getparent().remove(table._tbl)

    if simulation is not None:
        append_simulation(document, simulation)

    output = BytesIO()
    document.save(output)
    output.seek(0)
    customer_slug = slugify(data["customer"]) or "cliente"
    return output, f"proposta-solar-{customer_slug}-{today:%d-%m-%Y}.docx"


def build_proposal_pdf(data, *, simulation=None):
    # The original Word model uses floating artwork that LibreOffice positions differently.
    output, filename = build_proposal(data, template=PDF_TEMPLATE, simulation=simulation)
    with TemporaryDirectory(prefix="obrasys-solar-") as directory:
        outdir = Path(directory)
        source = outdir / "proposta.docx"
        source.write_bytes(output.getbuffer())
        pdf = convert_docx_to_pdf(source, outdir, timeout=45).read_bytes()
    return BytesIO(pdf), Path(filename).with_suffix(".pdf").name
