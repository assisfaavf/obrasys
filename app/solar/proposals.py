from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import slugify
from docx import Document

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


def build_proposal(data, *, template=TEMPLATE):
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

    output = BytesIO()
    document.save(output)
    output.seek(0)
    customer_slug = slugify(data["customer"]) or "cliente"
    return output, f"proposta-solar-{customer_slug}-{today:%d-%m-%Y}.docx"


def build_proposal_pdf(data):
    # The original Word model uses floating artwork that LibreOffice positions differently.
    output, filename = build_proposal(data, template=PDF_TEMPLATE)
    with TemporaryDirectory(prefix="obrasys-solar-") as directory:
        outdir = Path(directory)
        source = outdir / "proposta.docx"
        source.write_bytes(output.getbuffer())
        pdf = convert_docx_to_pdf(source, outdir, timeout=45).read_bytes()
    return BytesIO(pdf), Path(filename).with_suffix(".pdf").name
