import html
import io
import re
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from django.utils import timezone
from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from PIL import Image, ImageDraw

from utils.pdf import convert_docx_to_pdf

NS = {"n": "http://www.portalfiscal.inf.br/nfe"}
FONT_FAMILY = "Liberation Serif"
DEFAULT_TIMEOUT_SECONDS = 45
PAGE_WIDTH_CM = 21.0
PAGE_HEIGHT_CM = 29.7
MARGIN_CM = 0.5
USABLE_WIDTH_CM = PAGE_WIDTH_CM - (2 * MARGIN_CM)  # 20.0 cm

FREIGHT_MODES = {
    "0": "0-Por conta do Rem",
    "1": "1-Por conta do Dest",
    "2": "2-Por conta Terceiros",
    "3": "3-Próprio Remetente",
    "4": "4-Próprio Destinat.",
    "9": "9-Sem Transporte",
}

# ISO/IEC 15417 Code 128 bar/space width patterns for symbol values 0..106
CODE128_PATTERNS = (
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312",
    "132212", "221213", "221312", "231212", "112232", "122132", "122231", "113222",
    "123122", "123221", "223211", "221132", "221231", "213212", "223112", "312131",
    "311222", "321122", "321221", "312212", "322112", "322211", "212123", "212321",
    "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121",
    "313121", "211331", "231131", "213113", "213311", "213131", "311123", "311321",
    "331121", "312113", "312311", "332111", "314111", "221411", "431111", "111224",
    "111422", "121124", "121421", "141122", "141221", "112214", "112412", "122114",
    "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112",
    "421211", "212141", "214121", "412121", "111143", "111341", "131141", "114113",
    "114311", "411113", "411311", "113141", "114131", "311141", "411131", "211412",
    "211214", "211232", "2331112",
)


def generate_code128c_png(digits_str: str, *, module_px: int = 2, height_px: int = 64, quiet_modules: int = 8) -> bytes | None:
    """Gera imagem PNG nítida de código de barras Code-128C para chave numérica de comprimento par (44 dígitos)."""
    digits = re.sub(r"\D", "", digits_str or "")
    if not digits or len(digits) % 2 != 0:
        return None

    symbols = [105]  # Start Code C
    checksum = 105
    for idx in range(0, len(digits), 2):
        val = int(digits[idx : idx + 2])
        symbols.append(val)
        checksum += ((idx // 2) + 1) * val
    symbols.append(checksum % 103)
    symbols.append(106)  # Stop

    patterns = "".join(CODE128_PATTERNS[s] for s in symbols)
    total_modules = sum(int(w) for w in patterns) + (2 * quiet_modules)
    img = Image.new("1", (total_modules * module_px, height_px), 1)  # 1 = white
    draw = ImageDraw.Draw(img)

    x = quiet_modules * module_px
    is_bar = True
    for ch in patterns:
        width = int(ch) * module_px
        if is_bar:
            draw.rectangle((x, 0, x + width - 1, height_px - 1), fill=0)
        x += width
        is_bar = not is_bar

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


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
    return doc or ""


def _format_cep(cep: str) -> str:
    digits = re.sub(r"\D", "", cep or "")
    if len(digits) == 8:
        return f"{digits[:5]}-{digits[5:]}"
    return cep or ""


def _format_nfe_number(number: str) -> str:
    digits = re.sub(r"\D", "", number or "")
    if not digits:
        return number or ""
    padded = digits.zfill(9)
    return f"{padded[:-6]}.{padded[-6:-3]}.{padded[-3:]}"


def _format_series(series: str) -> str:
    digits = re.sub(r"\D", "", series or "")
    if not digits:
        return series or "001"
    return digits.zfill(3)


def _format_access_key(key: str) -> str:
    digits = re.sub(r"\D", "", key or "")
    if len(digits) == 44:
        return " ".join(digits[i : i + 4] for i in range(0, 44, 4))
    return key or ""


def _split_iso_date_time(raw: str) -> tuple[str, str]:
    text = _clean_text(raw)
    if not text:
        return "", ""
    try:
        parsed = datetime.fromisoformat(text)
        if "T" in text:
            return parsed.strftime("%d/%m/%Y"), parsed.strftime("%H:%M:%S")
        return parsed.strftime("%d/%m/%Y"), ""
    except ValueError:
        if len(text) >= 10:
            try:
                parsed_date = datetime.strptime(text[:10], "%Y-%m-%d")
                time_part = text[11:19] if len(text) >= 19 else ""
                return parsed_date.strftime("%d/%m/%Y"), time_part
            except ValueError:
                pass
    return text, ""


def _to_decimal(raw, default: Decimal | None = Decimal("0")) -> Decimal | None:
    if raw is None or raw == "":
        return default
    try:
        return Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return default


def _format_br(value: Decimal | None, decimals: int = 2, *, empty_if_none: bool = False) -> str:
    if value is None:
        return "" if empty_if_none else f"0,{('0' * decimals)}"
    quant = Decimal("1").scaleb(-decimals)
    quantized = Decimal(value).quantize(quant, rounding=ROUND_HALF_UP)
    formatted = f"{quantized:,.{decimals}f}"
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


def _format_money_prefixed(value: Decimal | None) -> str:
    return f"R$ {_format_br(value or Decimal('0'), 2)}"


def _parse_address_fields(node, tag: str) -> dict:
    empty = {"street": "", "district": "", "cep": "", "city": "", "uf": "", "phone": ""}
    if node is None:
        return empty
    addr = node.find(f"n:{tag}", NS) if tag else node
    if addr is None:
        return empty

    def f(name: str) -> str:
        return _clean_text(addr.findtext(f"n:{name}", namespaces=NS))

    x_lgr = f("xLgr")
    nro = f("nro")
    x_cpl = f("xCpl")
    parts = [p for p in (x_lgr, nro, x_cpl) if p]
    street = ", ".join(parts)
    return {
        "street": street,
        "district": f("xBairro"),
        "cep": _format_cep(f("CEP")),
        "city": f("xMun"),
        "uf": f("UF"),
        "phone": f("fone"),
    }


def _extract_item_taxes(det) -> dict:
    """Extrai O/CST (ou O/CSOSN), B.CÁLC ICMS, VALOR ICMS, ALÍQ ICMS, VALOR IPI, ALÍQ IPI e DIFAL."""
    result = {
        "cst_label": "O/CST",
        "o_cst": "",
        "v_bc_icms": None,
        "v_icms": None,
        "p_icms": None,
        "v_ipi": None,
        "p_ipi": None,
        "difal_note": "",
    }
    imposto = det.find("n:imposto", NS)
    if imposto is None:
        return result

    def child_text(parent, name: str) -> str:
        if parent is None:
            return ""
        return _clean_text(parent.findtext(f"n:{name}", namespaces=NS))

    icms_container = imposto.find("n:ICMS", NS)
    if icms_container is not None:
        for group in list(icms_container):
            orig = child_text(group, "orig")
            cst = child_text(group, "CST")
            csosn = child_text(group, "CSOSN")
            if csosn:
                result["cst_label"] = "O/CSOSN"
                result["o_cst"] = f"{orig}{csosn}"
            elif cst:
                result["o_cst"] = f"{orig}{cst}"
            result["v_bc_icms"] = _to_decimal(child_text(group, "vBC"), Decimal("0"))
            result["v_icms"] = _to_decimal(child_text(group, "vICMS"), Decimal("0"))
            raw_picms = child_text(group, "pICMS")
            result["p_icms"] = _to_decimal(raw_picms, Decimal("0")) if raw_picms else Decimal("0")
            break

    ipi_container = imposto.find("n:IPI", NS)
    if ipi_container is not None:
        ipi_trib = ipi_container.find("n:IPITrib", NS)
        if ipi_trib is not None:
            raw_vipi = child_text(ipi_trib, "vIPI")
            raw_pipi = child_text(ipi_trib, "pIPI")
            if raw_vipi:
                result["v_ipi"] = _to_decimal(raw_vipi, None)
            if raw_pipi:
                result["p_ipi"] = _to_decimal(raw_pipi, None)

    uf_dest = imposto.find("n:ICMSUFDest", NS)
    if uf_dest is not None:
        pairs = []
        for tag, pct in (
            ("pFCPUFDest", True),
            ("pICMSUFDest", True),
            ("pICMSInterPart", True),
            ("vFCPUFDest", False),
            ("vICMSUFDest", False),
            ("vICMSUFRemet", False),
        ):
            raw = child_text(uf_dest, tag)
            if raw:
                dec = _to_decimal(raw, Decimal("0"))
                suffix = "%" if pct else ""
                pairs.append(f"{tag}={_format_br(dec, 2)}{suffix}")
        if pairs:
            result["difal_note"] = " ".join(pairs)

    return result


def extract_nfe_pdf_data(receipt) -> dict:
    """Extrai todos os campos oficiais da NF-e (padrão DANFE SEFAZ/FSist) a partir do XML ou do banco."""
    raw_number = _clean_text(receipt.invoice_number)
    data = {
        "has_xml": False,
        "number": raw_number or "-",
        "number_formatted": _format_nfe_number(raw_number) if raw_number else "-",
        "series": "001",
        "tp_nf": "1",
        "operation_type": "1 - Saída",
        "nature": "",
        "access_key": _clean_text(receipt.access_key),
        "access_key_formatted": _format_access_key(receipt.access_key or ""),
        "protocol": "",
        "issued_date": receipt.issued_on.strftime("%d/%m/%Y") if receipt.issued_on else "",
        "issued_time": "",
        "issued_at": receipt.issued_on.strftime("%d/%m/%Y") if receipt.issued_on else "-",
        "exit_date": "",
        "exit_time": "",
        "received_on": receipt.received_on.strftime("%d/%m/%Y") if receipt.received_on else "",
        "emitter_name": _clean_text(receipt.source),
        "emitter_fantasy": "",
        "emitter_doc": _format_document(receipt.supplier_document or ""),
        "emitter_ie": "",
        "emitter_im": "",
        "emitter_iest": "",
        "emitter_addr": {"street": "", "district": "", "cep": "", "city": "", "uf": "", "phone": ""},
        "dest_name": _clean_text(getattr(receipt.destination, "name", "")),
        "dest_doc": "",
        "dest_ie": "",
        "dest_email": "",
        "dest_addr": {"street": "", "district": "", "cep": "", "city": "", "uf": "", "phone": ""},
        "delivery": None,
        "freight_mode": "",
        "carrier_name": "",
        "carrier_doc": "",
        "carrier_ie": "",
        "carrier_address": "",
        "carrier_city": "",
        "carrier_uf": "",
        "vehicle_antt": "",
        "vehicle_plate": "",
        "vehicle_uf": "",
        "vol_qty": "",
        "vol_species": "",
        "vol_brand": "",
        "vol_num": "",
        "vol_gross_weight": None,
        "vol_net_weight": None,
        "totals": {
            "vBC": Decimal("0"),
            "vICMS": Decimal("0"),
            "vBCST": Decimal("0"),
            "vST": Decimal("0"),
            "vII": Decimal("0"),
            "vICMSUFRemet": Decimal("0"),
            "vFCPUFDest": Decimal("0"),
            "vPIS": Decimal("0"),
            "vProd": Decimal("0"),
            "vFrete": Decimal("0"),
            "vSeg": Decimal("0"),
            "vDesc": Decimal("0"),
            "vOutro": Decimal("0"),
            "vIPI": Decimal("0"),
            "vICMSUFDest": Decimal("0"),
            "vTotTrib": Decimal("0"),
            "vCOFINS": Decimal("0"),
            "vNF": Decimal("0"),
        },
        "cst_header": "O/CST",
        "items": [],
        "inf_cpl": "",
        "inf_fisco": "",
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

                n_nf = field(info, "n:ide/n:nNF") or raw_number
                data["number"] = n_nf or "-"
                data["number_formatted"] = _format_nfe_number(n_nf)
                data["series"] = _format_series(field(info, "n:ide/n:serie") or "1")
                tp_nf = field(info, "n:ide/n:tpNF") or "1"
                data["tp_nf"] = tp_nf
                data["operation_type"] = "0 - Entrada" if tp_nf == "0" else "1 - Saída"
                data["nature"] = field(info, "n:ide/n:natOp")

                dh_emi = field(info, "n:ide/n:dhEmi") or field(info, "n:ide/n:dEmi")
                emi_d, emi_t = _split_iso_date_time(dh_emi)
                if emi_d:
                    data["issued_date"] = emi_d
                    data["issued_time"] = emi_t
                    data["issued_at"] = f"{emi_d} {emi_t[:5]}" if emi_t else emi_d

                dh_sai = field(info, "n:ide/n:dhSaiEnt") or field(info, "n:ide/n:dSaiEnt")
                sai_d, sai_t = _split_iso_date_time(dh_sai)
                data["exit_date"] = sai_d
                data["exit_time"] = sai_t or field(info, "n:ide/n:hSaiEnt")

                if protocol is not None:
                    ch = field(protocol, "n:chNFe") or data["access_key"]
                    data["access_key"] = ch
                    data["access_key_formatted"] = _format_access_key(ch)
                    n_prot = field(protocol, "n:nProt")
                    rec_d, rec_t = _split_iso_date_time(field(protocol, "n:dhRecbto"))
                    rec_str = f"{rec_d} {rec_t}".strip()
                    if n_prot:
                        data["protocol"] = f"{n_prot} - {rec_str}" if rec_str else n_prot
                    else:
                        c_stat = field(protocol, "n:cStat")
                        if c_stat:
                            data["protocol"] = f"Status SEFAZ {c_stat}"

                emit = info.find("n:emit", NS)
                if emit is not None:
                    data["emitter_name"] = field(emit, "n:xNome") or data["emitter_name"]
                    data["emitter_fantasy"] = field(emit, "n:xFant")
                    emit_doc = field(emit, "n:CNPJ") or field(emit, "n:CPF")
                    if emit_doc:
                        data["emitter_doc"] = _format_document(emit_doc)
                    data["emitter_ie"] = field(emit, "n:IE")
                    data["emitter_im"] = field(emit, "n:IM")
                    data["emitter_iest"] = field(emit, "n:IEST")
                    data["emitter_addr"] = _parse_address_fields(emit, "enderEmit")

                dest = info.find("n:dest", NS)
                if dest is not None:
                    data["dest_name"] = field(dest, "n:xNome") or data["dest_name"]
                    dest_doc = field(dest, "n:CNPJ") or field(dest, "n:CPF")
                    if dest_doc:
                        data["dest_doc"] = _format_document(dest_doc)
                    data["dest_ie"] = field(dest, "n:IE")
                    data["dest_email"] = field(dest, "n:email")
                    data["dest_addr"] = _parse_address_fields(dest, "enderDest")

                entrega = info.find("n:entrega", NS)
                if entrega is not None:
                    ent_doc = field(entrega, "n:CNPJ") or field(entrega, "n:CPF")
                    ent_addr = _parse_address_fields(entrega, "")
                    data["delivery"] = {
                        "name": field(entrega, "n:xNome"),
                        "doc": _format_document(ent_doc) if ent_doc else "",
                        "ie": field(entrega, "n:IE"),
                        **ent_addr,
                    }

                transp = info.find("n:transp", NS)
                if transp is not None:
                    mod_frete = field(transp, "n:modFrete")
                    data["freight_mode"] = FREIGHT_MODES.get(mod_frete, mod_frete)
                    transporta = transp.find("n:transporta", NS)
                    if transporta is not None:
                        data["carrier_name"] = field(transporta, "n:xNome")
                        c_doc = field(transporta, "n:CNPJ") or field(transporta, "n:CPF")
                        data["carrier_doc"] = _format_document(c_doc) if c_doc else ""
                        data["carrier_ie"] = field(transporta, "n:IE")
                        data["carrier_address"] = field(transporta, "n:xEnder")
                        data["carrier_city"] = field(transporta, "n:xMun")
                        data["carrier_uf"] = field(transporta, "n:UF")
                    veic = transp.find("n:veicTransp", NS)
                    if veic is not None:
                        data["vehicle_plate"] = field(veic, "n:placa")
                        data["vehicle_uf"] = field(veic, "n:UF")
                        data["vehicle_antt"] = field(veic, "n:RNTC")
                    vol = transp.find("n:vol", NS)
                    if vol is not None:
                        data["vol_qty"] = field(vol, "n:qVol")
                        data["vol_species"] = field(vol, "n:esp")
                        data["vol_brand"] = field(vol, "n:marca")
                        data["vol_num"] = field(vol, "n:nVol")
                        raw_gross = field(vol, "n:pesoB")
                        raw_net = field(vol, "n:pesoL")
                        data["vol_gross_weight"] = _to_decimal(raw_gross, None) if raw_gross else None
                        data["vol_net_weight"] = _to_decimal(raw_net, None) if raw_net else None

                computed_vprod = Decimal("0")
                for det in info.findall("n:det", NS):
                    n_item = det.get("nItem", "")
                    code = field(det, "n:prod/n:cProd")
                    desc = field(det, "n:prod/n:xProd")
                    ncm = field(det, "n:prod/n:NCM")
                    cfop = field(det, "n:prod/n:CFOP")
                    unit = field(det, "n:prod/n:uCom")
                    qty = _to_decimal(field(det, "n:prod/n:qCom"), Decimal("0"))
                    raw_u = field(det, "n:prod/n:vUnCom")
                    raw_t = field(det, "n:prod/n:vProd")
                    raw_d = field(det, "n:prod/n:vDesc")
                    unit_price = _to_decimal(raw_u, None) if raw_u else None
                    line_total = _to_decimal(raw_t, None) if raw_t else None
                    line_desc = _to_decimal(raw_d, Decimal("0")) if raw_d else Decimal("0")
                    if line_total is None and unit_price is not None:
                        line_total = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if unit_price is None and line_total is not None and qty > 0:
                        unit_price = (line_total / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    if line_total is not None:
                        computed_vprod += line_total

                    taxes = _extract_item_taxes(det)
                    if taxes["cst_label"] == "O/CSOSN":
                        data["cst_header"] = "O/CSOSN"

                    inf_ad_prod = field(det, "n:infAdProd")
                    desc_lines = [desc]
                    if inf_ad_prod:
                        desc_lines.append(inf_ad_prod)
                    if taxes["difal_note"] and taxes["difal_note"] not in inf_ad_prod:
                        desc_lines.append(taxes["difal_note"])

                    data["items"].append(
                        {
                            "number": n_item or str(len(data["items"]) + 1),
                            "code": code,
                            "description": desc,
                            "full_description": "\n".join(line for line in desc_lines if line),
                            "ncm": ncm,
                            "o_cst": taxes["o_cst"],
                            "cfop": cfop,
                            "unit": unit,
                            "qty": qty,
                            "unit_price": unit_price,
                            "total": line_total,
                            "desc": line_desc,
                            "v_bc_icms": taxes["v_bc_icms"],
                            "v_icms": taxes["v_icms"],
                            "v_ipi": taxes["v_ipi"],
                            "p_icms": taxes["p_icms"],
                            "p_ipi": taxes["p_ipi"],
                        }
                    )

                icms_tot = info.find("n:total/n:ICMSTot", NS)
                if icms_tot is not None:
                    for key in data["totals"]:
                        raw_val = field(icms_tot, f"n:{key}")
                        if raw_val:
                            data["totals"][key] = _to_decimal(raw_val, Decimal("0"))
                    if data["totals"]["vProd"] == 0 and computed_vprod > 0:
                        data["totals"]["vProd"] = computed_vprod
                    if data["totals"]["vNF"] == 0 and computed_vprod > 0:
                        data["totals"]["vNF"] = computed_vprod
                else:
                    data["totals"]["vProd"] = computed_vprod
                    data["totals"]["vNF"] = computed_vprod

                data["inf_cpl"] = html.unescape(field(info, "n:infAdic/n:infCpl"))
                data["inf_fisco"] = html.unescape(field(info, "n:infAdic/n:infAdFisco"))
                info_parts = []
                if data["inf_cpl"]:
                    cpl = data["inf_cpl"]
                    if data["dest_email"] and data["dest_email"] not in cpl:
                        cpl = f"{cpl} Email do Destinatário: {data['dest_email']}"
                    info_parts.append(f"Inf. Contribuinte: {cpl}")
                elif data["dest_email"]:
                    info_parts.append(f"Email do Destinatário: {data['dest_email']}")
                if data["inf_fisco"]:
                    info_parts.append(f"Inf. fisco: {data['inf_fisco']}")
                data["additional_info"] = "\n".join(info_parts)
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
                    "code": item.supplier_code or "",
                    "description": item.description,
                    "full_description": item.description,
                    "ncm": "",
                    "o_cst": "",
                    "cfop": "",
                    "unit": item.original_unit,
                    "qty": item.original_quantity,
                    "unit_price": unit_price,
                    "total": line_total,
                    "desc": Decimal("0"),
                    "v_bc_icms": Decimal("0"),
                    "v_icms": Decimal("0"),
                    "v_ipi": None,
                    "p_icms": None,
                    "p_ipi": None,
                }
            )
        data["totals"]["vProd"] = computed_total
        data["totals"]["vNF"] = computed_total
        data["additional_info"] = (
            "Espelho gerado a partir dos dados cadastrados no Obrasys (XML original não anexado)."
        )

    return data


# --- XML helpers for python-docx ---

def _cm_to_dxa(cm_val: float) -> int:
    return int(round(cm_val * 566.929))


def _set_cell_margins(cell, top=28, bottom=28, left=45, right=45) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcMar"))
    if existing is not None:
        tc_pr.remove(existing)
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table, *, color: str = "000000", size: str = "4", inside_h_style: str = "single") -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), inside_h_style if edge == "insideH" else "single")
        el.set(qn("w:sz"), size)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def _set_cell_border(cell, **edges) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_borders = tc_pr.find(qn("w:tcBorders"))
    if tc_borders is None:
        tc_borders = OxmlElement("w:tcBorders")
        tc_pr.append(tc_borders)
    for edge, spec in edges.items():
        existing = tc_borders.find(qn(f"w:{edge}"))
        if existing is not None:
            tc_borders.remove(existing)
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), spec.get("val", "single"))
        el.set(qn("w:sz"), str(spec.get("sz", 4)))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), spec.get("color", "000000"))
        tc_borders.append(el)


def _set_table_fixed_widths(table, col_widths_cm: list[float]) -> None:
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout"):
        existing = tbl_pr.find(qn(tag))
        if existing is not None:
            tbl_pr.remove(existing)
    total_dxa = sum(_cm_to_dxa(w) for w in col_widths_cm)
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
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(_cm_to_dxa(w)))
        tbl_grid.append(gc)
    tbl_pr.addnext(tbl_grid)

    for row in table.rows:
        for cell, width in zip(row.cells, col_widths_cm):
            cell.width = Cm(width)
            tc_pr = cell._tc.get_or_add_tcPr()
            existing_tc_w = tc_pr.find(qn("w:tcW"))
            if existing_tc_w is not None:
                tc_pr.remove(existing_tc_w)
            tc_w = OxmlElement("w:tcW")
            tc_w.set(qn("w:w"), str(_cm_to_dxa(width)))
            tc_w.set(qn("w:type"), "dxa")
            tc_pr.append(tc_w)


def _set_row_height(row, height_pt: float, rule: str = "atLeast") -> None:
    tr_pr = row._tr.get_or_add_trPr()
    existing = tr_pr.find(qn("w:trHeight"))
    if existing is not None:
        tr_pr.remove(existing)
    tr_h = OxmlElement("w:trHeight")
    tr_h.set(qn("w:val"), str(int(round(height_pt * 20))))
    tr_h.set(qn("w:hRule"), rule)
    tr_pr.append(tr_h)


def _add_field_run(paragraph, field_name: str, *, size: float = 7.5, italic: bool = True, bold: bool = False) -> None:
    r_begin = paragraph.add_run()
    r_begin.font.name = FONT_FAMILY
    r_begin.font.size = Pt(size)
    r_begin.font.italic = italic
    r_begin.font.bold = bold
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    r_begin._r.append(fld_begin)

    r_instr = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_name} "
    r_instr._r.append(instr)

    r_sep = paragraph.add_run()
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    r_sep._r.append(fld_sep)

    r_val = paragraph.add_run("1")
    r_val.font.name = FONT_FAMILY
    r_val.font.size = Pt(size)
    r_val.font.italic = italic
    r_val.font.bold = bold

    r_end = paragraph.add_run()
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_end._r.append(fld_end)


def _fill_box(
    cell,
    label: str,
    value: str = "",
    *,
    bold_value: bool = True,
    value_size: float = 8.5,
    label_size: float = 5.5,
    value_align=WD_ALIGN_PARAGRAPH.LEFT,
    top_margin: int = 20,
    bottom_margin: int = 22,
) -> None:
    cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    _set_cell_margins(cell, top=top_margin, bottom=bottom_margin, left=40, right=40)
    p_lbl = cell.paragraphs[0]
    p_lbl.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p_lbl.paragraph_format.space_before = Pt(0)
    p_lbl.paragraph_format.space_after = Pt(0.5)
    p_lbl.paragraph_format.line_spacing = 1.0
    r_lbl = p_lbl.add_run(label.upper())
    r_lbl.font.name = FONT_FAMILY
    r_lbl.font.size = Pt(label_size)
    r_lbl.font.bold = False

    p_val = cell.add_paragraph()
    p_val.alignment = value_align
    p_val.paragraph_format.space_before = Pt(0)
    p_val.paragraph_format.space_after = Pt(0)
    p_val.paragraph_format.line_spacing = 1.05
    r_val = p_val.add_run(value or "")
    r_val.font.name = FONT_FAMILY
    r_val.font.size = Pt(value_size)
    r_val.font.bold = bold_value


def _add_section_label(doc: Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(3.5)
    p.paragraph_format.space_after = Pt(0.5)
    p.paragraph_format.line_spacing = 1.0
    p.paragraph_format.keep_with_next = True
    r = p.add_run(title)
    r.font.name = FONT_FAMILY
    r.font.size = Pt(6.5)
    r.font.bold = True


def _add_dashed_cut_line(doc: Document) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.line_spacing = 1.0
    p_pr = p._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "dashed")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "444444")
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_table_separator(doc: Document) -> None:
    """Paragrafo minimo entre tabelas adjacentes para evitar fusao incorreta de estilos pelo LibreOffice."""
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p_pr = p._p.get_or_add_pPr()
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    spacing.set(qn("w:line"), "10")
    spacing.set(qn("w:lineRule"), "exact")
    p_pr.append(spacing)
    r = p.add_run()
    r.font.size = Pt(1)


def _build_canhoto(doc: Document, data: dict) -> None:
    dest_addr = data["dest_addr"]
    dest_summary = " ".join(
        part
        for part in (
            dest_addr["street"],
            dest_addr["district"],
            f"{dest_addr['city']}-{dest_addr['uf']}" if dest_addr["city"] or dest_addr["uf"] else "",
        )
        if part
    )
    dest_text = f"{data['dest_name']} - {dest_summary}".strip(" -")
    receipt_phrase = (
        f"RECEBEMOS DE {data['emitter_name']} OS PRODUTOS E/OU SERVIÇOS CONSTANTES DA NOTA FISCAL "
        f"ELETRÔNICA INDICADA ABAIXO. EMISSÃO: {data['issued_date'] or '-'} "
        f"VALOR TOTAL: {_format_money_prefixed(data['totals']['vNF'])} "
        f"DESTINATÁRIO: {dest_text}"
    )

    tbl = doc.add_table(rows=2, cols=3)
    _set_table_borders(tbl)
    _set_table_fixed_widths(tbl, [4.2, 12.2, 3.6])
    _set_row_height(tbl.rows[0], 20)
    _set_row_height(tbl.rows[1], 22)

    top_left = tbl.cell(0, 0).merge(tbl.cell(0, 1))
    _set_cell_margins(top_left, top=22, bottom=22, left=45, right=45)
    p0 = top_left.paragraphs[0]
    p0.paragraph_format.space_before = Pt(0)
    p0.paragraph_format.space_after = Pt(0)
    p0.paragraph_format.line_spacing = 1.05
    r0 = p0.add_run(receipt_phrase)
    r0.font.name = FONT_FAMILY
    r0.font.size = Pt(6.2)

    _fill_box(tbl.cell(1, 0), "DATA DE RECEBIMENTO", "", value_size=7.0)
    _fill_box(tbl.cell(1, 1), "IDENTIFICAÇÃO E ASSINATURA DO RECEBEDOR", "", value_size=7.0)

    nfe_box = tbl.cell(0, 2).merge(tbl.cell(1, 2))
    nfe_box.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    _set_cell_margins(nfe_box, top=24, bottom=24, left=35, right=35)
    p_nfe = nfe_box.paragraphs[0]
    p_nfe.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_nfe.paragraph_format.space_before = Pt(0)
    p_nfe.paragraph_format.space_after = Pt(0)
    p_nfe.paragraph_format.line_spacing = 1.1
    r_nf1 = p_nfe.add_run("NF-e\n")
    r_nf1.font.name = FONT_FAMILY
    r_nf1.font.size = Pt(12.0)
    r_nf1.font.bold = True
    r_nf2 = p_nfe.add_run(f"Nº. {data['number_formatted']}\nSérie {data['series']}")
    r_nf2.font.name = FONT_FAMILY
    r_nf2.font.size = Pt(8.5)
    r_nf2.font.bold = True

    _add_dashed_cut_line(doc)


def _build_danfe_header(doc: Document, data: dict) -> None:
    # Bloco principal (Emitente 8.0cm | DANFE 3.3cm | Barcode + Chave + Consulta 8.7cm)
    hdr = doc.add_table(rows=3, cols=3)
    _set_table_borders(hdr)
    _set_table_fixed_widths(hdr, [8.0, 3.3, 8.7])
    _set_row_height(hdr.rows[0], 38)
    _set_row_height(hdr.rows[1], 22)
    _set_row_height(hdr.rows[2], 24)

    emit_cell = hdr.cell(0, 0).merge(hdr.cell(2, 0))
    emit_cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    _set_cell_margins(emit_cell, top=24, bottom=28, left=55, right=55)
    p_e_lbl = emit_cell.paragraphs[0]
    p_e_lbl.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_e_lbl.paragraph_format.space_before = Pt(0)
    p_e_lbl.paragraph_format.space_after = Pt(6)
    r_e_lbl = p_e_lbl.add_run("IDENTIFICAÇÃO DO EMITENTE")
    r_e_lbl.font.name = FONT_FAMILY
    r_e_lbl.font.size = Pt(5.8)

    p_e_name = emit_cell.add_paragraph()
    p_e_name.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_e_name.paragraph_format.space_before = Pt(0)
    p_e_name.paragraph_format.space_after = Pt(2)
    p_e_name.paragraph_format.line_spacing = 1.05
    r_e_name = p_e_name.add_run(data["emitter_name"])
    r_e_name.font.name = FONT_FAMILY
    r_e_name.font.size = Pt(10.5)
    r_e_name.font.bold = True

    ea = data["emitter_addr"]
    addr_lines = []
    if ea["street"]:
        addr_lines.append(ea["street"])
    if ea["district"] or ea["cep"]:
        addr_lines.append(" - ".join(p for p in (ea["district"], ea["cep"]) if p))
    city_uf = " - ".join(p for p in (ea["city"], ea["uf"]) if p)
    fone_str = f"Fone/Fax: {ea['phone']}" if ea["phone"] else ""
    last_line = " ".join(p for p in (city_uf, fone_str) if p)
    if last_line:
        addr_lines.append(last_line)
    if addr_lines:
        p_e_addr = emit_cell.add_paragraph()
        p_e_addr.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_e_addr.paragraph_format.space_before = Pt(0)
        p_e_addr.paragraph_format.space_after = Pt(0)
        p_e_addr.paragraph_format.line_spacing = 1.08
        r_e_addr = p_e_addr.add_run("\n".join(addr_lines))
        r_e_addr.font.name = FONT_FAMILY
        r_e_addr.font.size = Pt(7.5)

    # Coluna central DANFE
    danfe_cell = hdr.cell(0, 1).merge(hdr.cell(2, 1))
    danfe_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    _set_cell_margins(danfe_cell, top=22, bottom=22, left=35, right=35)
    p_d1 = danfe_cell.paragraphs[0]
    p_d1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_d1.paragraph_format.space_before = Pt(0)
    p_d1.paragraph_format.space_after = Pt(0)
    p_d1.paragraph_format.line_spacing = 1.02
    r_d_title = p_d1.add_run("DANFE\n")
    r_d_title.font.name = FONT_FAMILY
    r_d_title.font.size = Pt(11.5)
    r_d_title.font.bold = True
    r_d_sub = p_d1.add_run("Documento Auxiliar da Nota\nFiscal Eletrônica")
    r_d_sub.font.name = FONT_FAMILY
    r_d_sub.font.size = Pt(6.5)

    # Sub-tabela 0-ENTRADA / 1-SAÍDA + caixinha [1]
    inner_tbl = danfe_cell.add_table(rows=1, cols=2)
    _set_table_fixed_widths(inner_tbl, [2.1, 0.7])
    _set_cell_border(inner_tbl.cell(0, 0), top={"val": "none"}, bottom={"val": "none"}, left={"val": "none"}, right={"val": "none"})
    _set_cell_border(inner_tbl.cell(0, 1), top={"val": "single", "sz": 6}, bottom={"val": "single", "sz": 6}, left={"val": "single", "sz": 6}, right={"val": "single", "sz": 6})
    _set_cell_margins(inner_tbl.cell(0, 0), top=15, bottom=15, left=10, right=10)
    _set_cell_margins(inner_tbl.cell(0, 1), top=15, bottom=15, left=10, right=10)
    inner_tbl.cell(0, 0).vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    inner_tbl.cell(0, 1).vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    p_io = inner_tbl.cell(0, 0).paragraphs[0]
    p_io.paragraph_format.space_before = Pt(0)
    p_io.paragraph_format.space_after = Pt(0)
    p_io.paragraph_format.line_spacing = 1.05
    r_io = p_io.add_run("0 - ENTRADA\n1 - SAÍDA")
    r_io.font.name = FONT_FAMILY
    r_io.font.size = Pt(6.3)

    p_tp = inner_tbl.cell(0, 1).paragraphs[0]
    p_tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_tp.paragraph_format.space_before = Pt(0)
    p_tp.paragraph_format.space_after = Pt(0)
    r_tp = p_tp.add_run(data["tp_nf"])
    r_tp.font.name = FONT_FAMILY
    r_tp.font.size = Pt(10.0)
    r_tp.font.bold = True

    p_num = danfe_cell.add_paragraph()
    p_num.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_num.paragraph_format.space_before = Pt(3)
    p_num.paragraph_format.space_after = Pt(0)
    p_num.paragraph_format.line_spacing = 1.05
    r_num = p_num.add_run(f"Nº. {data['number_formatted']}\nSérie {data['series']}\n")
    r_num.font.name = FONT_FAMILY
    r_num.font.size = Pt(8.2)
    r_num.font.bold = True
    r_folha_lbl = p_num.add_run("Folha ")
    r_folha_lbl.font.name = FONT_FAMILY
    r_folha_lbl.font.size = Pt(7.2)
    r_folha_lbl.font.italic = True
    _add_field_run(p_num, "PAGE", size=7.2, italic=True)
    r_slash = p_num.add_run("/")
    r_slash.font.name = FONT_FAMILY
    r_slash.font.size = Pt(7.2)
    r_slash.font.italic = True
    _add_field_run(p_num, "NUMPAGES", size=7.2, italic=True)

    # Direita linha 0: Código de barras Code-128C
    bc_cell = hdr.cell(0, 2)
    bc_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    _set_cell_margins(bc_cell, top=30, bottom=25, left=45, right=45)
    p_bc = bc_cell.paragraphs[0]
    p_bc.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_bc.paragraph_format.space_before = Pt(0)
    p_bc.paragraph_format.space_after = Pt(0)
    barcode_png = generate_code128c_png(data["access_key"])
    if barcode_png:
        p_bc.add_run().add_picture(io.BytesIO(barcode_png), width=Cm(8.1), height=Cm(1.05))
    else:
        r_nobc = p_bc.add_run("CÓDIGO DE BARRAS INDISPONÍVEL")
        r_nobc.font.name = FONT_FAMILY
        r_nobc.font.size = Pt(7.0)

    # Direita linha 1: Chave de acesso
    _fill_box(
        hdr.cell(1, 2),
        "CHAVE DE ACESSO",
        data["access_key_formatted"],
        bold_value=True,
        value_size=7.4,
        value_align=WD_ALIGN_PARAGRAPH.CENTER,
    )

    # Direita linha 2: Consulta de autenticidade
    cons_cell = hdr.cell(2, 2)
    cons_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    _set_cell_margins(cons_cell, top=22, bottom=22, left=45, right=45)
    p_cons = cons_cell.paragraphs[0]
    p_cons.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cons.paragraph_format.space_before = Pt(0)
    p_cons.paragraph_format.space_after = Pt(0)
    p_cons.paragraph_format.line_spacing = 1.1
    r_cons = p_cons.add_run(
        "Consulta de autenticidade no portal nacional da NF-e\n"
        "www.nfe.fazenda.gov.br/portal ou no site da Sefaz Autorizadora"
    )
    r_cons.font.name = FONT_FAMILY
    r_cons.font.size = Pt(7.0)

    # Faixa Natureza da Operação + Protocolo de Autorização
    _add_table_separator(doc)
    nat_tbl = doc.add_table(rows=1, cols=2)
    _set_table_borders(nat_tbl)
    _set_table_fixed_widths(nat_tbl, [11.3, 8.7])
    _set_row_height(nat_tbl.rows[0], 20)
    _fill_box(nat_tbl.cell(0, 0), "NATUREZA DA OPERAÇÃO", data["nature"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(nat_tbl.cell(0, 1), "PROTOCOLO DE AUTORIZAÇÃO DE USO", data["protocol"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)

    # Faixa IE | IM | IE Subst. Trib. | CNPJ / CPF
    _add_table_separator(doc)
    ie_tbl = doc.add_table(rows=1, cols=4)
    _set_table_borders(ie_tbl)
    _set_table_fixed_widths(ie_tbl, [5.0, 5.0, 5.0, 5.0])
    _set_row_height(ie_tbl.rows[0], 20)
    _fill_box(ie_tbl.cell(0, 0), "INSCRIÇÃO ESTADUAL", data["emitter_ie"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(ie_tbl.cell(0, 1), "INSCRIÇÃO MUNICIPAL", data["emitter_im"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(ie_tbl.cell(0, 2), "INSCRIÇÃO ESTADUAL DO SUBST. TRIBUT.", data["emitter_iest"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(ie_tbl.cell(0, 3), "CNPJ / CPF", data["emitter_doc"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)


def _build_recipient_and_delivery(doc: Document, data: dict) -> None:
    _add_section_label(doc, "DESTINATÁRIO / REMETENTE")
    da = data["dest_addr"]

    # Linha 1 (12.2 | 4.5 | 3.3)
    t1 = doc.add_table(rows=1, cols=3)
    _set_table_borders(t1)
    _set_table_fixed_widths(t1, [12.2, 4.5, 3.3])
    _set_row_height(t1.rows[0], 20)
    _fill_box(t1.cell(0, 0), "NOME / RAZÃO SOCIAL", data["dest_name"], value_size=8.2)
    _fill_box(t1.cell(0, 1), "CNPJ / CPF", data["dest_doc"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(t1.cell(0, 2), "DATA DA EMISSÃO", data["issued_date"], value_size=8.2, value_align=WD_ALIGN_PARAGRAPH.CENTER)

    # Linha 2 (9.4 | 4.6 | 2.7 | 3.3)
    _add_table_separator(doc)
    t2 = doc.add_table(rows=1, cols=4)
    _set_table_borders(t2)
    _set_table_fixed_widths(t2, [9.4, 4.6, 2.7, 3.3])
    _set_row_height(t2.rows[0], 20)
    _fill_box(t2.cell(0, 0), "ENDEREÇO", da["street"], value_size=8.0)
    _fill_box(t2.cell(0, 1), "BAIRRO / DISTRITO", da["district"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(t2.cell(0, 2), "CEP", da["cep"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(t2.cell(0, 3), "DATA DA SAÍDA/ENTRADA", data["exit_date"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)

    # Linha 3 (9.4 | 0.9 | 3.1 | 3.3 | 3.3)
    _add_table_separator(doc)
    t3 = doc.add_table(rows=1, cols=5)
    _set_table_borders(t3)
    _set_table_fixed_widths(t3, [9.4, 0.9, 3.1, 3.3, 3.3])
    _set_row_height(t3.rows[0], 20)
    _fill_box(t3.cell(0, 0), "MUNICÍPIO", da["city"], value_size=8.0)
    _fill_box(t3.cell(0, 1), "UF", da["uf"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(t3.cell(0, 2), "FONE / FAX", da["phone"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(t3.cell(0, 3), "INSCRIÇÃO ESTADUAL", data["dest_ie"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(t3.cell(0, 4), "HORA DA SAÍDA/ENTRADA", data["exit_time"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)

    if data["delivery"]:
        dlv = data["delivery"]
        _add_section_label(doc, "INFORMAÇÕES DO LOCAL DE ENTREGA")
        e1 = doc.add_table(rows=1, cols=3)
        _set_table_borders(e1)
        _set_table_fixed_widths(e1, [12.2, 4.5, 3.3])
        _set_row_height(e1.rows[0], 19)
        _fill_box(e1.cell(0, 0), "NOME / RAZÃO SOCIAL", dlv["name"], value_size=8.0)
        _fill_box(e1.cell(0, 1), "CNPJ / CPF", dlv["doc"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
        _fill_box(e1.cell(0, 2), "INSCRIÇÃO ESTADUAL", dlv["ie"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)

        _add_table_separator(doc)
        e2 = doc.add_table(rows=1, cols=3)
        _set_table_borders(e2)
        _set_table_fixed_widths(e2, [10.4, 6.3, 3.3])
        _set_row_height(e2.rows[0], 19)
        _fill_box(e2.cell(0, 0), "ENDEREÇO", dlv["street"], value_size=8.0)
        _fill_box(e2.cell(0, 1), "BAIRRO / DISTRITO", dlv["district"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
        _fill_box(e2.cell(0, 2), "CEP", dlv["cep"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)

        _add_table_separator(doc)
        e3 = doc.add_table(rows=1, cols=3)
        _set_table_borders(e3)
        _set_table_fixed_widths(e3, [15.8, 0.9, 3.3])
        _set_row_height(e3.rows[0], 19)
        _fill_box(e3.cell(0, 0), "MUNICÍPIO", dlv["city"], value_size=8.0)
        _fill_box(e3.cell(0, 1), "UF", dlv["uf"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)
        _fill_box(e3.cell(0, 2), "FONE / FAX", dlv["phone"], value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.CENTER)


def _build_tax_block(doc: Document, data: dict) -> None:
    _add_section_label(doc, "CÁLCULO DO IMPOSTO")
    totals = data["totals"]
    widths = [2.22, 2.22, 2.22, 2.22, 2.22, 2.22, 2.22, 2.22, 2.24]  # = 20.00 cm
    tbl = doc.add_table(rows=2, cols=9)
    _set_table_borders(tbl)
    _set_table_fixed_widths(tbl, widths)
    _set_row_height(tbl.rows[0], 20)
    _set_row_height(tbl.rows[1], 20)

    row0 = (
        ("BASE DE CÁLC. DO ICMS", totals["vBC"]),
        ("VALOR DO ICMS", totals["vICMS"]),
        ("BASE DE CÁLC. ICMS S.T.", totals["vBCST"]),
        ("VALOR DO ICMS SUBST.", totals["vST"]),
        ("V. IMP. IMPORTAÇÃO", totals["vII"]),
        ("V. ICMS UF REMET.", totals["vICMSUFRemet"]),
        ("V. FCP UF DEST.", totals["vFCPUFDest"]),
        ("VALOR DO PIS", totals["vPIS"]),
        ("V. TOTAL PRODUTOS", totals["vProd"]),
    )
    row1 = (
        ("VALOR DO FRETE", totals["vFrete"]),
        ("VALOR DO SEGURO", totals["vSeg"]),
        ("DESCONTO", totals["vDesc"]),
        ("OUTRAS DESPESAS", totals["vOutro"]),
        ("VALOR TOTAL IPI", totals["vIPI"]),
        ("V. ICMS UF DEST.", totals["vICMSUFDest"]),
        ("V. TOT. TRIB.", totals["vTotTrib"]),
        ("VALOR DA COFINS", totals["vCOFINS"]),
        ("V. TOTAL DA NOTA", totals["vNF"]),
    )
    for idx, (lbl, val) in enumerate(row0):
        _fill_box(
            tbl.cell(0, idx), lbl, _format_br(val, 2),
            label_size=4.5, value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.RIGHT,
        )
    for idx, (lbl, val) in enumerate(row1):
        _fill_box(
            tbl.cell(1, idx), lbl, _format_br(val, 2),
            label_size=4.5, value_size=8.0, value_align=WD_ALIGN_PARAGRAPH.RIGHT,
        )


def _build_transport_block(doc: Document, data: dict) -> None:
    _add_section_label(doc, "TRANSPORTADOR / VOLUMES TRANSPORTADOS")

    # Linha 1 (5.8 | 3.0 | 3.0 | 3.0 | 0.8 | 4.4)
    tr1 = doc.add_table(rows=1, cols=6)
    _set_table_borders(tr1)
    _set_table_fixed_widths(tr1, [5.8, 3.0, 3.0, 3.0, 0.8, 4.4])
    _set_row_height(tr1.rows[0], 20)
    _fill_box(tr1.cell(0, 0), "NOME / RAZÃO SOCIAL", data["carrier_name"], value_size=7.6)
    _fill_box(tr1.cell(0, 1), "FRETE", data["freight_mode"], value_size=7.6)
    _fill_box(tr1.cell(0, 2), "CÓDIGO ANTT", data["vehicle_antt"], value_size=7.6, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr1.cell(0, 3), "PLACA DO VEÍCULO", data["vehicle_plate"], value_size=7.6, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr1.cell(0, 4), "UF", data["vehicle_uf"], value_size=7.6, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr1.cell(0, 5), "CNPJ / CPF", data["carrier_doc"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)

    # Linha 2 (8.8 | 6.0 | 0.8 | 4.4)
    _add_table_separator(doc)
    tr2 = doc.add_table(rows=1, cols=4)
    _set_table_borders(tr2)
    _set_table_fixed_widths(tr2, [8.8, 6.0, 0.8, 4.4])
    _set_row_height(tr2.rows[0], 20)
    _fill_box(tr2.cell(0, 0), "ENDEREÇO", data["carrier_address"], value_size=7.8)
    _fill_box(tr2.cell(0, 1), "MUNICÍPIO", data["carrier_city"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr2.cell(0, 2), "UF", data["carrier_uf"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr2.cell(0, 3), "INSCRIÇÃO ESTADUAL", data["carrier_ie"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)

    # Linha 3 (2.1 | 3.4 | 3.3 | 3.4 | 3.9 | 3.9)
    _add_table_separator(doc)
    tr3 = doc.add_table(rows=1, cols=6)
    _set_table_borders(tr3)
    _set_table_fixed_widths(tr3, [2.1, 3.4, 3.3, 3.4, 3.9, 3.9])
    _set_row_height(tr3.rows[0], 20)
    _fill_box(tr3.cell(0, 0), "QUANTIDADE", data["vol_qty"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr3.cell(0, 1), "ESPÉCIE", data["vol_species"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr3.cell(0, 2), "MARCA", data["vol_brand"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(tr3.cell(0, 3), "NUMERAÇÃO", data["vol_num"], value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.CENTER)
    _fill_box(
        tr3.cell(0, 4), "PESO BRUTO",
        _format_br(data["vol_gross_weight"], 3, empty_if_none=True),
        value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.RIGHT,
    )
    _fill_box(
        tr3.cell(0, 5), "PESO LÍQUIDO",
        _format_br(data["vol_net_weight"], 3, empty_if_none=True),
        value_size=7.8, value_align=WD_ALIGN_PARAGRAPH.RIGHT,
    )


def _build_items_table(doc: Document, data: dict) -> None:
    _add_section_label(doc, "DADOS DOS PRODUTOS / SERVIÇOS")
    col_widths = [1.65, 5.10, 1.25, 0.85, 0.75, 0.85, 1.45, 1.30, 1.20, 0.95, 1.15, 1.00, 0.90, 0.80, 0.80]
    headers = [
        "CÓDIGO PRODUTO",
        "DESCRIÇÃO DO PRODUTO / SERVIÇO",
        "NCM/SH",
        data["cst_header"],
        "CFOP",
        "UN",
        "QUANT",
        "VALOR\nUNIT",
        "VALOR\nTOTAL",
        "VALOR\nDESC",
        "B.CÁLC\nICMS",
        "VALOR\nICMS",
        "VALOR\nIPI",
        "ALÍQ.\nICMS",
        "ALÍQ.\nIPI",
    ]
    tbl = doc.add_table(rows=1, cols=len(headers))
    _set_table_borders(tbl, inside_h_style="dashed")

    hdr_row = tbl.rows[0]
    hdr_row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    hdr_row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    _set_row_height(hdr_row, 18)
    for idx, (cell, text) in enumerate(zip(hdr_row.cells, headers)):
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_margins(cell, top=22, bottom=22, left=22, right=22)
        _set_cell_border(cell, bottom={"val": "single", "sz": 4, "color": "000000"})
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.0
        r = p.add_run(text)
        r.font.name = FONT_FAMILY
        r.font.size = Pt(5.6)

    for item in data["items"]:
        row = tbl.add_row()
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        values = [
            item["code"],
            item["full_description"],
            item["ncm"],
            item["o_cst"],
            item["cfop"],
            item["unit"],
            _format_br(item["qty"], 4),
            _format_br(item["unit_price"], 4, empty_if_none=True),
            _format_br(item["total"], 2, empty_if_none=True),
            _format_br(item["desc"], 2),
            _format_br(item["v_bc_icms"], 2, empty_if_none=True),
            _format_br(item["v_icms"], 2, empty_if_none=True),
            _format_br(item["v_ipi"], 2, empty_if_none=True),
            _format_br(item["p_icms"], 2, empty_if_none=True),
            _format_br(item["p_ipi"], 2, empty_if_none=True),
        ]
        for idx, (cell, val) in enumerate(zip(row.cells, values)):
            cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
            _set_cell_margins(cell, top=24, bottom=24, left=24, right=24)
            p = cell.paragraphs[0]
            if idx == 1:
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            elif idx >= 6:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            else:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.04
            r = p.add_run(str(val))
            r.font.name = FONT_FAMILY
            r.font.size = Pt(6.3 if idx == 1 else 6.5)

    _set_table_fixed_widths(tbl, col_widths)


def _build_additional_data(doc: Document, data: dict) -> None:
    _add_section_label(doc, "DADOS ADICIONAIS")
    tbl = doc.add_table(rows=1, cols=2)
    _set_table_borders(tbl)
    _set_table_fixed_widths(tbl, [13.2, 6.8])
    _set_row_height(tbl.rows[0], 68)

    extra_text = data["additional_info"]
    obrasys_ref = (
        f"Recebimento Obrasys #{data['receipt_id']} · {data['project_name']} "
        f"({data['destination_label']}) · {data['confirmed_label']}"
    )
    full_info = f"{extra_text}\n{obrasys_ref}".strip() if extra_text else obrasys_ref
    _fill_box(
        tbl.cell(0, 0),
        "INFORMAÇÕES COMPLEMENTARES",
        full_info,
        bold_value=False,
        value_size=6.5,
    )
    _fill_box(tbl.cell(0, 1), "RESERVADO AO FISCO", "", bold_value=False, value_size=6.5)


def _configure_footer(section) -> None:
    footer = section.footer
    p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    printed_at = timezone.localtime(timezone.now()).strftime("%d/%m/%Y as %H:%M:%S")

    tbl = footer.add_table(rows=1, cols=2, width=Cm(USABLE_WIDTH_CM))
    _set_table_fixed_widths(tbl, [10.0, 10.0])
    for col in range(2):
        _set_cell_border(
            tbl.cell(0, col),
            top={"val": "none"}, bottom={"val": "none"}, left={"val": "none"}, right={"val": "none"},
        )
        _set_cell_margins(tbl.cell(0, col), top=0, bottom=0, left=0, right=0)

    p_left = tbl.cell(0, 0).paragraphs[0]
    p_left.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p_left.paragraph_format.space_before = Pt(0)
    p_left.paragraph_format.space_after = Pt(0)
    r_l = p_left.add_run(f"Impresso em {printed_at}")
    r_l.font.name = FONT_FAMILY
    r_l.font.size = Pt(6.0)
    r_l.font.italic = True

    p_right = tbl.cell(0, 1).paragraphs[0]
    p_right.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_right.paragraph_format.space_before = Pt(0)
    p_right.paragraph_format.space_after = Pt(0)
    r_r = p_right.add_run("Gerado no Obrasys")
    r_r.font.name = FONT_FAMILY
    r_r.font.size = Pt(6.0)
    r_r.font.italic = True


def build_nfe_docx(data: dict) -> Document:
    """Monta documento DOCX no padrão oficial DANFE SEFAZ/FSist pronto para conversão em PDF."""
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(PAGE_WIDTH_CM)
    section.page_height = Cm(PAGE_HEIGHT_CM)
    section.left_margin = Cm(MARGIN_CM)
    section.right_margin = Cm(MARGIN_CM)
    section.top_margin = Cm(MARGIN_CM)
    section.bottom_margin = Cm(0.8)
    section.footer_distance = Cm(0.25)

    normal = doc.styles["Normal"]
    normal.font.name = FONT_FAMILY
    normal.font.size = Pt(7.5)

    _build_canhoto(doc, data)
    _build_danfe_header(doc, data)
    _build_recipient_and_delivery(doc, data)
    _build_tax_block(doc, data)
    _build_transport_block(doc, data)
    _build_items_table(doc, data)
    _build_additional_data(doc, data)
    _configure_footer(section)

    return doc


def generate_nfe_pdf_bytes(receipt, *, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> tuple[bytes, str]:
    """Gera o PDF (DANFE padrão SEFAZ) da NF-e em memória e retorna (bytes, filename)."""
    data = extract_nfe_pdf_data(receipt)
    doc = build_nfe_docx(data)
    number_slug = re.sub(r"[^0-9A-Za-z_-]", "", data["number"] or "") or str(receipt.pk)
    key_suffix = re.sub(r"\D", "", data["access_key"] or "")[:8]
    filename = f"DANFE_NFe_{number_slug}_{key_suffix}.pdf" if key_suffix else f"DANFE_NFe_{number_slug}.pdf"

    with tempfile.TemporaryDirectory(prefix="obrasys-nfe-pdf-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        docx_path = tmp_path / "danfe.docx"
        doc.save(docx_path)
        pdf_path = convert_docx_to_pdf(docx_path, tmp_path, timeout=timeout)
        return pdf_path.read_bytes(), filename
