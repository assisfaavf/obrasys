import re
import unicodedata
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from catalog.units import canonical_unit_code
from stock.material_classifier import infer_material_attributes
from stock.material_matching import description_key, identification_unit
from stock.models import (
    Material, MaterialAlias, MaterialEapReference, MaterialSupplierReference, MaterialUnitConversion, StockLocation, StockMovementType,
    StockReceipt, StockReceiptItem,
)
from stock.purchase_import import normalize_description
from stock.receipt_conversion_history import confirmed_receipt_items, historical_factor
from stock.services import register_stock_movement

MAX_XML_BYTES = 2 * 1024 * 1024
MAX_RECEIPT_ITEMS = 200
NS = {"n": "http://www.portalfiscal.inf.br/nfe"}
NEW_MATERIAL_ATTRIBUTES = {"item_type": "Tipo de material", "category": "Categoria", "brand": "Marca"}


def parse_invoice(content):
    if len(content) > MAX_XML_BYTES:
        raise ValidationError("O XML deve ter no maximo 2 MB.")
    try:
        root = fromstring(content, forbid_dtd=True)
    except (ParseError, DefusedXmlException, ValueError, LookupError) as exc:
        raise ValidationError("XML invalido ou com declaracoes nao permitidas.") from exc
    if root.tag != f"{{{NS['n']}}}nfeProc":
        raise ValidationError("Envie o XML completo da NF-e com protocolo de autorizacao.")

    info = root.find("n:NFe/n:infNFe", NS)
    protocol = root.find("n:protNFe/n:infProt", NS)
    if info is None or protocol is None:
        raise ValidationError("Nota ou protocolo ausente no XML.")

    def field(node, path):
        return (node.findtext(path, namespaces=NS) or "").strip()

    key = field(protocol, "n:chNFe")
    if (not re.fullmatch(r"[0-9]{44}", key) or info.get("Id") != f"NFe{key}"
            or field(protocol, "n:cStat") not in {"100", "150"}
            or field(info, "n:ide/n:mod") != "55"
            or field(info, "n:ide/n:tpAmb") != "1"
            or field(protocol, "n:tpAmb") != "1"):
        raise ValidationError("NF-e de producao sem protocolo valido ou com chave divergente.")

    number = field(info, "n:ide/n:nNF")
    supplier = field(info, "n:emit/n:xNome")
    document = field(info, "n:emit/n:CNPJ") or field(info, "n:emit/n:CPF")
    try:
        issued_on = date.fromisoformat(field(info, "n:ide/n:dhEmi")[:10])
    except ValueError as exc:
        raise ValidationError("Data de emissao invalida.") from exc
    if not re.fullmatch(r"[0-9]{1,9}", number) or not 1 <= len(supplier) <= 255 or not re.fullmatch(
        r"(?:[0-9]{11}|[0-9]{14})", document,
    ):
        raise ValidationError("Numero da nota ou dados do emitente invalidos.")

    lines = info.findall("n:det", NS)
    if not 1 <= len(lines) <= MAX_RECEIPT_ITEMS:
        raise ValidationError(f"O XML deve conter de 1 a {MAX_RECEIPT_ITEMS} itens.")
    items = []
    numbers = set()
    for line in lines:
        raw_number = line.get("nItem", "")
        if not re.fullmatch(r"[0-9]{1,3}", raw_number) or int(raw_number) in numbers or int(raw_number) == 0:
            raise ValidationError("O XML contem numero de item invalido ou repetido.")
        line_number = int(raw_number)
        numbers.add(line_number)
        code = field(line, "n:prod/n:cProd")
        description = field(line, "n:prod/n:xProd")
        unit = field(line, "n:prod/n:uCom")
        quantity = field(line, "n:prod/n:qCom")
        raw_unit_price = field(line, "n:prod/n:vUnCom")
        raw_total_price = field(line, "n:prod/n:vProd")
        if (not 1 <= len(code) <= 80 or not 1 <= len(description) <= 255 or not 1 <= len(unit) <= 40
                or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,4})?", quantity) or Decimal(quantity) <= 0):
            raise ValidationError(f"Item {line_number}: codigo, descricao, unidade ou quantidade invalida.")
        original_quantity = Decimal(quantity)
        original_unit_price = None
        if raw_unit_price and re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,10})?", raw_unit_price):
            original_unit_price = Decimal(raw_unit_price).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        elif raw_total_price and re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,4})?", raw_total_price):
            original_unit_price = (Decimal(raw_total_price) / original_quantity).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP,
            )
        items.append(dict(number=line_number, supplier_code=code, description=description,
                          original_unit=unit, original_quantity=original_quantity,
                          original_unit_price=original_unit_price))
    return dict(access_key=key, invoice_number=number, source=supplier, supplier_document=document,
                issued_on=issued_on, original_xml=content), items


def same_unit(material, unit):
    return normalize_description(unit) in {
        normalize_description(material.unit.code), normalize_description(material.unit.name),
    }


def registered_conversions():
    return MaterialUnitConversion.objects.filter(is_active=True, target_unit_id=F("material__unit_id"))


def conversion_choices(materials):
    choices = {}
    for conversion in registered_conversions().filter(material__in=materials).select_related("target_unit"):
        description = f"Regra cadastrada: × {conversion.factor.normalize():f} para {conversion.target_unit.code}."
        choices.setdefault(str(conversion.material_id), {})[conversion.normalized_source_unit] = {
            "token": conversion.review_token,
            "description": description,
            "factor": f"{conversion.factor.normalize():f}",
        }
    return choices


def _format_money_br(value: Decimal) -> str:
    quantized = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    formatted = f"{quantized:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"R$ {formatted}"


def latest_material_prices(materials, *, exclude_receipt_id=None) -> dict[str, dict]:
    """Retorna o último preço unitário pago (na unidade de estoque) por material em 1 única query."""
    material_ids = [mat.pk if hasattr(mat, "pk") else mat for mat in materials]
    if not material_ids:
        return {}

    qs = StockReceiptItem.objects.filter(
        material_id__in=material_ids,
        receipt__confirmed_at__isnull=False,
        original_unit_price__isnull=False,
        original_unit_price__gt=0,
        original_quantity__gt=0,
        confirmed_quantity__gt=0,
    )
    if exclude_receipt_id is not None:
        qs = qs.exclude(receipt_id=exclude_receipt_id)

    rows = qs.order_by("-receipt__received_on", "-receipt__confirmed_at", "-id").values(
        "material_id",
        "original_quantity",
        "original_unit_price",
        "confirmed_quantity",
        "confirmed_unit",
        "material__unit__code",
        "receipt_id",
        "receipt__invoice_number",
        "receipt__received_on",
        "receipt__source",
    )

    latest: dict[str, dict] = {}
    for row in rows:
        key = str(row["material_id"])
        if key in latest:
            continue
        effective_price = (
            (row["original_quantity"] * row["original_unit_price"]) / row["confirmed_quantity"]
        ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if effective_price <= 0:
            continue
        received_on = row["receipt__received_on"]
        latest[key] = {
            "unit_price": f"{effective_price:.4f}",
            "formatted_price": _format_money_br(effective_price),
            "unit_code": row["confirmed_unit"] or row["material__unit__code"] or "",
            "received_on": received_on.strftime("%d/%m/%Y") if received_on else "",
            "invoice_number": row["receipt__invoice_number"] or "",
            "receipt_id": row["receipt_id"],
            "source": row["receipt__source"] or "",
        }
    return latest


def compute_item_price_comparison(
    item,
    *,
    material_id=None,
    last_prices: dict[str, dict] | None = None,
    quantity: Decimal | None = None,
    factor: Decimal | None = None,
    conversion_factor: Decimal | None = None,
) -> dict | None:
    if item.original_unit_price is None or item.original_quantity <= 0:
        return None

    effective_qty = item.original_quantity
    if quantity is not None and quantity > 0:
        effective_qty = quantity
    elif factor is not None and factor > 0:
        effective_qty = item.original_quantity * factor
    elif conversion_factor is not None and conversion_factor > 0:
        effective_qty = item.original_quantity * conversion_factor

    current_price = (
        (item.original_quantity * item.original_unit_price) / effective_qty
    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    result = {
        "current_price": current_price,
        "current_formatted": _format_money_br(current_price),
        "raw_unit_formatted": _format_money_br(item.original_unit_price),
        "has_history": False,
    }
    if not material_id or not last_prices:
        return result

    last = last_prices.get(str(material_id))
    if not last:
        return result

    last_price = Decimal(last["unit_price"])
    if last_price <= 0:
        return result

    delta_pct = (((current_price - last_price) / last_price) * Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )
    sign = "+" if delta_pct > 0 else ""
    delta_formatted = f"{sign}{str(delta_pct).replace('.', ',')}%"
    direction = "up" if delta_pct > 0 else ("down" if delta_pct < 0 else "equal")
    result.update(
        {
            "has_history": True,
            "last_price": last_price,
            "last_formatted": last["formatted_price"],
            "last_unit_code": last["unit_code"],
            "last_received_on": last["received_on"],
            "last_invoice_number": last["invoice_number"],
            "delta_pct": delta_pct,
            "delta_formatted": delta_formatted,
            "direction": direction,
        }
    )
    return result


def _description_tokens(description):
    description = unicodedata.normalize("NFKD", description.casefold())
    description = "".join(char for char in description if not unicodedata.combining(char))
    description = re.sub(r"(?<=\d)\s*/\s*(?=\d)", "/", description)
    tokens = re.findall(r"[0-9]+(?:[.,/][0-9]+)*|[a-z]+|[\"″]", description)
    return tuple(token.replace(",", ".").replace("″", '"') for token in tokens)


def _equivalent_description(tokens, material):
    brand = _description_tokens(material.brand)
    # Keep digits even if they also appear in the brand name.
    brand_words = {word for word in brand if word.isalpha()}
    source = [token for token in tokens if token not in brand_words]
    target = [token for token in _description_tokens(material.name) if token not in brand_words]
    source_sizes = [token for token in source if token[0].isdigit()]
    target_sizes = [token for token in target if token[0].isdigit()]
    return bool(source) and source_sizes == target_sizes and sorted(source) == sorted(target)


def destination_materials(destination):
    if destination is None:
        return Material.objects.none()
    return Material.objects.filter(is_active=True, project_id=destination.project_id)


def description_reference_ids(description, unit, materials):
    key = description_key(description)
    if not key:
        return set(), set()
    unit = identification_unit(unit)
    confirmed = {
        material_id
        for material_id, original_unit in confirmed_receipt_items(materials).filter(
            match_description_key=key,
        ).values_list("material_id", "original_unit").distinct()
        if identification_unit(original_unit) == unit
    }
    references = {
        material_id
        for material_id, source_unit in MaterialEapReference.objects.filter(
            description_key=key, material__in=materials,
        ).values_list("material_id", "source_unit").distinct()
        if identification_unit(source_unit) == unit
    }
    return confirmed, references


MATCH_STOPWORDS = frozenset({
    "de", "da", "do", "das", "dos", "p", "para", "com", "c", "em", "a", "o", "e", "ou",
    "mm", "mm2", "cm", "m", "mt", "un", "pc", "vr", "kg", "l", "lt", "gl", "rl", "v", "kv",
    "qa", "fab", "marca", "tipo", "serie", "normal", "padrao", "comum", "conjunto",
})
COLOR_TOKENS = frozenset({
    "preto", "preta", "azul", "verde", "branco", "branca", "amarelo", "amarela",
    "vermelho", "vermelha", "cinza", "marrom", "laranja", "bege",
})
POLE_TOKENS = frozenset({"monopolar", "bipolar", "tripolar", "tetrapolar", "unipolar"})


def _normalize_size_tokens(tokens: list[str]) -> set[str]:
    sizes = set()
    for token in tokens:
        if not token or not token[0].isdigit():
            continue
        cleaned = token.strip()
        # Normalize trailing zeros on decimals like 4.0 -> 4, while keeping fractions like 3/4 intact
        if "/" not in cleaned and "." in cleaned:
            cleaned = cleaned.rstrip("0").rstrip(".")
        if cleaned:
            sizes.add(cleaned)
    return sizes


WORD_SYNONYMS = {
    "tee": "te",
    "joel": "joelho",
    "adapt": "adaptador",
    "sold": "soldavel",
    "rosc": "roscavel",
    "curt": "curto",
    "red": "reducao",
    "esg": "esgoto",
    "eletr": "eletroduto",
    "reg": "registro",
    "torn": "torneira",
    "inter": "interruptor",
    "medid": "medidor",
    "monoc": "monocomando",
    "chuv": "chuveiro",
    "buc": "bucha",
    "bols": "bolsa",
}


def _normalize_word_tokens(tokens: list[str], brand_words: frozenset[str]) -> set[str]:
    words = set()
    for token in tokens:
        if not token or not token.isalpha():
            continue
        canonical = WORD_SYNONYMS.get(token, token)
        if canonical in MATCH_STOPWORDS or canonical in brand_words or len(canonical) <= 1:
            continue
        words.add(canonical)
    return words


def _material_match_signature(material):
    brand = _description_tokens(material.brand)
    brand_words = frozenset(word for word in brand if word.isalpha())
    target = [token for token in _description_tokens(material.name) if token not in brand_words]
    target_sizes = [token for token in target if token[0].isdigit()]
    return brand_words, target_sizes, sorted(target)


def suggest_materials_for_items(receipt, items, *, destination=None, materials=None) -> dict[int, Material]:
    items = list(items)
    if not items:
        return {}

    target_destination = destination or receipt.destination
    eligible = destination_materials(target_destination)
    if materials is None:
        materials_list = list(eligible.only("id", "name", "brand"))
    else:
        materials_list = list(materials)
    if not materials_list:
        return {}

    materials_by_id = {material.pk: material for material in materials_list}
    eligible_ids = list(materials_by_id.keys())

    # 1. Preload supplier_code history & supplier references in bulk (at most 2 queries)
    supplier_hist_map: dict[str, set[int]] = defaultdict(set)
    supplier_ref_map: dict[str, set[int]] = defaultdict(set)
    supplier_codes = {item.supplier_code for item in items if item.supplier_code}
    if receipt.supplier_document and supplier_codes:
        for supplier_code, material_id in (
            confirmed_receipt_items(eligible_ids)
            .filter(receipt__supplier_document=receipt.supplier_document, supplier_code__in=supplier_codes)
            .values_list("supplier_code", "material_id")
            .distinct()
        ):
            supplier_hist_map[supplier_code].add(material_id)
        for supplier_code, material_id in (
            MaterialSupplierReference.objects.filter(
                supplier_document=receipt.supplier_document,
                supplier_code__in=supplier_codes,
                material_id__in=eligible_ids,
            )
            .values_list("supplier_code", "material_id")
            .distinct()
        ):
            supplier_ref_map[supplier_code].add(material_id)

    # 2. Preload description-key history & EAP references in bulk (at most 2 queries)
    desc_hist_map: dict[tuple[str, str], set[int]] = defaultdict(set)
    desc_ref_map: dict[tuple[str, str], set[int]] = defaultdict(set)
    item_desc_keys = {}
    for item in items:
        key = getattr(item, "match_description_key", "") or description_key(item.description)
        item_desc_keys[id(item)] = key
    unique_desc_keys = {key for key in item_desc_keys.values() if key}
    if unique_desc_keys:
        for key, original_unit, material_id in (
            confirmed_receipt_items(eligible_ids)
            .filter(match_description_key__in=unique_desc_keys)
            .values_list("match_description_key", "original_unit", "material_id")
            .distinct()
        ):
            desc_hist_map[(key, identification_unit(original_unit))].add(material_id)
        for key, source_unit, material_id in (
            MaterialEapReference.objects.filter(
                description_key__in=unique_desc_keys,
                material_id__in=eligible_ids,
            )
            .values_list("description_key", "source_unit", "material_id")
            .distinct()
        ):
            desc_ref_map[(key, identification_unit(source_unit))].add(material_id)

    # 3. Preload aliases in bulk (at most 1 query)
    item_norm_descs = {id(item): normalize_description(item.description) for item in items}
    unique_norm_descs = {desc for desc in item_norm_descs.values() if desc}
    alias_map: dict[tuple[str, str], set[int]] = defaultdict(set)
    source_cf = (receipt.source or "").casefold()
    if unique_norm_descs:
        supplier_filter = Q(supplier="")
        if receipt.source:
            supplier_filter |= Q(supplier__iexact=receipt.source)
        for supplier, norm_alias, material_id in (
            MaterialAlias.objects.filter(
                supplier_filter,
                normalized_alias__in=unique_norm_descs,
                material_id__in=eligible_ids,
            )
            .values_list("supplier", "normalized_alias", "material_id")
            .distinct()
        ):
            alias_map[(supplier.casefold(), norm_alias)].add(material_id)

    # 4. Lazily built in-memory indexes for exact & equivalent name fallback
    exact_name_map: dict[tuple[str, tuple[str, ...]], list[Material]] | None = None
    equiv_index: list[tuple[Material, frozenset[str], list[str], list[str]]] | None = None
    containment_index: list[tuple[Material, str, set[str], set[str], set[str], set[str]]] | None = None
    known_brands = tuple({material.brand for material in materials_list if getattr(material, "brand", "")})

    suggestions: dict[int, Material] = {}
    for item in items:
        item_key = item.pk if item.pk is not None else id(item)

        # Priority 1: supplier document + supplier code
        if receipt.supplier_document and item.supplier_code:
            matches = supplier_hist_map.get(item.supplier_code, set()) | supplier_ref_map.get(item.supplier_code, set())
            if matches:
                if len(matches) == 1:
                    matched = materials_by_id.get(next(iter(matches)))
                    if matched is not None:
                        suggestions[item_key] = matched
                continue

        # Priority 2: description key + identification unit
        key = item_desc_keys[id(item)]
        if key:
            unit = identification_unit(item.original_unit)
            matches = desc_hist_map.get((key, unit), set()) | desc_ref_map.get((key, unit), set())
            if matches:
                if len(matches) == 1:
                    matched = materials_by_id.get(next(iter(matches)))
                    if matched is not None:
                        suggestions[item_key] = matched
                continue

        # Priority 3: MaterialAlias (supplier-specific, then generic)
        norm_desc = item_norm_descs[id(item)]
        alias_resolved = False
        supplier_order = (source_cf, "") if source_cf else ("",)
        for supplier_key in supplier_order:
            matches = alias_map.get((supplier_key, norm_desc))
            if matches:
                if len(matches) == 1:
                    matched = materials_by_id.get(next(iter(matches)))
                    if matched is not None:
                        suggestions[item_key] = matched
                alias_resolved = True
                break
        if alias_resolved:
            continue

        # Priority 4: exact normalized name & tokens
        if exact_name_map is None:
            exact_name_map = defaultdict(list)
            for material in materials_list:
                exact_name_map[(normalize_description(material.name), _description_tokens(material.name))].append(material)

        source_tokens = _description_tokens(item.description)
        exact_matches = exact_name_map.get((norm_desc, source_tokens))
        if exact_matches:
            if len(exact_matches) == 1:
                suggestions[item_key] = exact_matches[0]
            continue

        # Priority 5: equivalent description ignoring brand words (with brand/type tie-breaker)
        if equiv_index is None:
            equiv_index = [(material, *_material_match_signature(material)) for material in materials_list]

        equiv_matches = []
        for material, brand_words, target_sizes, sorted_target in equiv_index:
            source = [token for token in source_tokens if token not in brand_words]
            if not source:
                continue
            source_sizes = [token for token in source if token[0].isdigit()]
            if source_sizes == target_sizes and sorted(source) == sorted_target:
                equiv_matches.append(material)
        if len(equiv_matches) > 1:
            inferred = infer_material_attributes(
                item.description,
                raw_unit=item.original_unit,
                source=receipt.source,
                known_brands=known_brands,
            )
            if inferred["brand"]:
                brand_cf = inferred["brand"].casefold()
                by_brand = [m for m in equiv_matches if (getattr(m, "brand", "") or "").strip().casefold() == brand_cf]
                if len(by_brand) == 1:
                    equiv_matches = by_brand
            if len(equiv_matches) > 1 and inferred["item_type"]:
                type_cf = inferred["item_type"].casefold()
                by_type = [m for m in equiv_matches if (getattr(m, "item_type", "") or "").strip().casefold() == type_cf]
                if len(by_type) == 1:
                    equiv_matches = by_type
        if len(equiv_matches) == 1:
            suggestions[item_key] = equiv_matches[0]
            continue

        # Priority 6: safe attribute + containment match for real commercial NF-e descriptions
        # (e.g. "CABO FLEXIVEL 750V 2,5MM2 PRETO ROLO 100M COBRECOM" -> "Cabo Flexivel 2,5mm Preto")
        item_inferred = infer_material_attributes(
            item.description,
            raw_unit=item.original_unit,
            source=receipt.source,
            known_brands=known_brands,
        )
        item_type_cf = item_inferred["item_type"].casefold()
        if not item_type_cf:
            continue

        if containment_index is None:
            containment_index = []
            for material in materials_list:
                mat_inferred = infer_material_attributes(material.name, known_brands=known_brands)
                mat_type = (getattr(material, "item_type", "") or mat_inferred["item_type"]).strip().casefold()
                if not mat_type:
                    continue
                mat_brand_words = frozenset(w for w in _description_tokens(material.brand) if w.isalpha())
                mat_tokens = list(_description_tokens(material.name))
                mat_words = _normalize_word_tokens(mat_tokens, mat_brand_words)
                mat_sizes = _normalize_size_tokens(mat_tokens)
                mat_colors = mat_words & COLOR_TOKENS
                mat_poles = mat_words & POLE_TOKENS
                containment_index.append((material, mat_type, mat_words, mat_sizes, mat_colors, mat_poles))

        src_tokens_list = list(source_tokens)
        src_words = _normalize_word_tokens(src_tokens_list, frozenset())
        src_sizes = _normalize_size_tokens(src_tokens_list)
        src_colors = src_words & COLOR_TOKENS
        src_poles = src_words & POLE_TOKENS

        contained_matches = []
        for material, mat_type, mat_words, mat_sizes, mat_colors, mat_poles in containment_index:
            if mat_type != item_type_cf:
                continue
            if not mat_words or not mat_sizes:
                continue
            # Every numeric measurement in the catalog material must appear in the NF-e description
            if not mat_sizes.issubset(src_sizes):
                continue
            # Every significant catalog word must appear in the NF-e description
            if not mat_words.issubset(src_words):
                continue
            # Never cross conflicting colors or pole counts
            if mat_colors and src_colors and mat_colors != src_colors:
                continue
            if mat_poles and src_poles and mat_poles != src_poles:
                continue
            contained_matches.append(material)

        if len(contained_matches) > 1 and item_inferred["brand"]:
            brand_cf = item_inferred["brand"].casefold()
            by_brand = [m for m in contained_matches if (getattr(m, "brand", "") or "").strip().casefold() == brand_cf]
            if len(by_brand) == 1:
                contained_matches = by_brand
        if len(contained_matches) == 1:
            suggestions[item_key] = contained_matches[0]

    return suggestions


def infer_new_material_suggestions(items, *, units, source: str = "", known_brands=()) -> dict[int, dict[str, str]]:
    units_by_canonical = {}
    for unit in units:
        units_by_canonical.setdefault(canonical_unit_code(unit.code).casefold(), unit)
        units_by_canonical.setdefault(unit.code.casefold(), unit)

    result: dict[int, dict[str, str]] = {}
    for item in items:
        inferred = infer_material_attributes(
            item.description,
            raw_unit=item.original_unit,
            source=source,
            known_brands=known_brands,
        )
        unit_obj = None
        if inferred["unit_code"]:
            unit_obj = units_by_canonical.get(inferred["unit_code"].casefold())
        summary_parts = [p for p in (inferred["item_type"], inferred["category"], inferred["brand"]) if p]
        result[item.pk] = {
            "name": inferred["name"],
            "unit_id": str(unit_obj.pk) if unit_obj else "",
            "unit_code": unit_obj.code if unit_obj else inferred["unit_code"],
            "item_type": inferred["item_type"],
            "category": inferred["category"],
            "brand": inferred["brand"],
            "summary": " · ".join(summary_parts),
        }
    return result


def suggest_material(receipt, item, *, destination=None, materials=None):
    suggestions = suggest_materials_for_items(
        receipt,
        [item],
        destination=destination,
        materials=materials,
    )
    item_key = item.pk if item.pk is not None else id(item)
    return suggestions.get(item_key)


@transaction.atomic
def create_receipt(*, data, lines, user):
    lookup = {"access_key": data["access_key"]} if data.get("access_key") else {"request_id": data["request_id"]}
    receipt, created = StockReceipt.objects.defer("original_xml").get_or_create(
        **lookup, defaults={**data, "created_by": user},
    )
    if created:
        items = [
            StockReceiptItem(receipt=receipt, match_description_key=description_key(line["description"]), **line)
            for line in lines
        ]
        eligible = destination_materials(receipt.destination)
        if receipt.access_key:
            materials = list(eligible.only("id", "name", "brand"))
            suggestions = suggest_materials_for_items(receipt, items, materials=materials)
            for item in items:
                item.material = suggestions.get(id(item))
        else:
            selected = {item.material_id for item in items if item.material_id}
            if selected != set(eligible.filter(pk__in=selected).values_list("pk", flat=True)):
                raise ValidationError("Selecione apenas materiais do destino.")
            if any(item.new_material_unit_id for item in items) and not user.has_perm("stock.add_material"):
                raise ValidationError("Voce nao tem permissao para cadastrar materiais.")
        StockReceiptItem.objects.bulk_create(items)
    return receipt, created


def review_quantity(item, material, quantity, factor, reason):
    if quantity is not None and factor is not None:
        raise ValidationError("Informe a quantidade conferida ou o fator, apenas um deles.")
    unit_changed = not same_unit(material, item.original_unit)
    if unit_changed and quantity is None and factor is None:
        raise ValidationError("Informe a quantidade convertida ou o fator para a unidade do material.")
    result = factor * item.original_quantity if factor is not None else quantity
    if result is None:
        result = item.original_quantity
    try:
        rounded = result.quantize(Decimal("0.001"))
    except InvalidOperation as exc:
        raise ValidationError("Quantidade final fora do limite do estoque.") from exc
    if not Decimal("0.001") <= rounded <= Decimal("99999999999.999"):
        raise ValidationError("Quantidade final fora do limite do estoque.")
    if (unit_changed or result != item.original_quantity or rounded != result) and not reason:
        raise ValidationError("Informe o motivo da conversao, da divergencia ou do arredondamento.")
    return rounded


def resolve_quantity(item, material, quantity, factor, reason, conversion_token="", *, lock_rule=False):
    conversion = None
    learned_from = None
    if conversion_token and quantity is None and factor is None:
        if not item.receipt.access_key or not material.pk or same_unit(material, item.original_unit):
            raise ValidationError("A conversão cadastrada não corresponde a este item.")
        rules = registered_conversions().filter(
            material=material, normalized_source_unit=normalize_description(item.original_unit),
            target_unit_id=material.unit_id,
        )
        if lock_rule:
            rules = rules.select_for_update(of=("self",))
        conversion = rules.first()
        if conversion_token.startswith("historico:"):
            if conversion is None:
                learned_from, factor = historical_factor(item, material, conversion_token)
            if learned_from is None:
                raise ValidationError("O histórico de conversão mudou. Reabra a conferência e confira o fator.")
            reason = reason or f"Histórico de conversão da NF-e {learned_from.receipt.invoice_number}, item {learned_from.number}."
        elif conversion is None or conversion.review_token != conversion_token:
            raise ValidationError("A regra de conversão mudou. Reabra a conferência e confira o fator.")
        else:
            factor = conversion.factor
            reason = reason or conversion.reason
    return review_quantity(item, material, quantity, factor, reason), factor, reason, conversion, learned_from


@transaction.atomic
def save_receipt_draft(receipt_id, drafts, user, *, destination_id, split_destinations=False):
    """Salva rascunho parcial da conferência sem criar materiais ou movimentar saldos."""
    receipt = StockReceipt.objects.defer("original_xml").select_for_update().get(pk=receipt_id)
    if receipt.confirmed_at:
        raise ValidationError("Recebimento ja confirmado.")

    items = list(receipt.items.all())
    if not items:
        raise ValidationError("Recebimento sem itens.")

    destination = StockLocation.objects.filter(pk=destination_id, is_active=True).first()
    if destination is None:
        raise ValidationError("O almoxarifado de destino esta inativo ou indisponivel.")
    if receipt.destination.project_id and destination.project_id != receipt.destination.project_id:
        raise ValidationError("Selecione um almoxarifado da mesma obra do recebimento.")

    split_enabled = bool(split_destinations and receipt.access_key and destination.project_id is not None)
    valid_item_destinations = set()
    if split_enabled:
        valid_item_destinations = set(
            StockLocation.objects.filter(
                project_id=destination.project_id, is_active=True,
            ).values_list("pk", flat=True)
        )

    eligible_material_ids = set(destination_materials(destination).values_list("pk", flat=True))
    can_add_material = user.has_perm("stock.add_material")

    for item in items:
        draft = drafts.get(item.pk)
        if draft is None:
            continue
        selected = draft.get("material")
        selected_id = selected.pk if selected and selected.pk in eligible_material_ids else None

        name = (draft.get("new_material_name") or "").strip()
        unit = draft.get("new_material_unit")
        raw_attrs = draft.get("new_material_attributes") or {}
        attributes = {
            field: (raw_attrs.get(field) or "").strip()
            for field in NEW_MATERIAL_ATTRIBUTES
            if (raw_attrs.get(field) or "").strip()
        }

        if selected_id:
            item.material_id = selected_id
            item.draft_new_material_name = ""
            item.new_material_unit = None
            item.new_material_attributes = {}
        else:
            item.material_id = None
            if can_add_material:
                item.draft_new_material_name = name
                item.new_material_unit = unit
                item.new_material_attributes = attributes
            else:
                item.draft_new_material_name = ""
                item.new_material_unit = None
                item.new_material_attributes = {}

        item_dest = draft.get("item_destination") if split_enabled else None
        item.draft_destination_id = (
            item_dest.pk if item_dest and item_dest.pk in valid_item_destinations else None
        )
        item.draft_conversion_token = (draft.get("conversion_token") or "").strip()
        item.draft_quantity = draft.get("quantity")
        item.draft_factor = draft.get("factor")
        item.draft_reason = (draft.get("reason") or "").strip()
        item.save(
            update_fields=[
                "material",
                "draft_new_material_name",
                "new_material_unit",
                "new_material_attributes",
                "draft_destination",
                "draft_conversion_token",
                "draft_quantity",
                "draft_factor",
                "draft_reason",
            ]
        )

    receipt.destination = destination
    receipt.draft_split_destinations = split_enabled
    receipt.draft_saved_at = timezone.now()
    receipt.save(update_fields=["destination", "draft_split_destinations", "draft_saved_at"])
    return receipt


@transaction.atomic
def confirm_receipt(receipt_id, reviews, user, *, destination_id):
    receipt = StockReceipt.objects.defer("original_xml").select_for_update().get(pk=receipt_id)
    if receipt.confirmed_at:
        raise ValidationError("Recebimento ja confirmado.")
    items = list(receipt.items.all())
    if not items or set(reviews) != {item.pk for item in items}:
        raise ValidationError("Confira todos os itens do recebimento.")
    item_destinations = {
        item_id: review["item_destination"].pk if review.get("item_destination") else destination_id
        for item_id, review in reviews.items()
    }
    location_ids = {destination_id, *item_destinations.values()}
    locations = {
        location.pk: location for location in StockLocation.objects.select_for_update()
        .filter(pk__in=location_ids, is_active=True).order_by("pk")
    }
    if locations.keys() != location_ids:
        raise ValidationError("Um dos almoxarifados de destino está inativo ou indisponível.")
    destination = locations[destination_id]
    if len(location_ids) > 1 and (
        not receipt.access_key or destination.project_id is None
        or destination.project_id != receipt.destination.project_id
        or any(location.project_id != destination.project_id for location in locations.values())
    ):
        raise ValidationError("Distribua os itens da NF-e somente entre almoxarifados da mesma obra.")

    def material_order(item):
        material = reviews[item.pk].get("material")
        return (material is None, material.pk if material else item.number)

    eligible = destination_materials(destination)
    created = {}
    for item in sorted(items, key=material_order):
        review = reviews[item.pk]
        selected = review.get("material")
        name = review.get("new_material_name", "").strip()
        unit = review.get("new_material_unit")
        draft_attributes = review.get("new_material_attributes", {})
        attributes = {field: draft_attributes.get(field, "").strip() for field in NEW_MATERIAL_ATTRIBUTES}
        if selected:
            if name or unit or any(attributes.values()):
                raise ValidationError(f"Item {item.number}: escolha um material existente ou cadastre um novo.")
            material = eligible.select_related("unit").select_for_update(of=("self",)).filter(pk=selected.pk).first()
            if material is None:
                raise ValidationError(f"Item {item.number}: material indisponivel no catalogo do destino.")
            if material.unit_id != selected.unit_id:
                raise ValidationError(f"Item {item.number}: a unidade mudou. Reabra a conferencia.")
        else:
            if not name or not unit or not user.has_perm("stock.add_material"):
                raise ValidationError(f"Item {item.number}: selecione um material ou informe o nome e a unidade do novo cadastro.")
            key = (name.casefold(), unit.pk)
            material = created.get(key)
            if material is None:
                if eligible.filter(name__iexact=name, unit=unit).exists():
                    raise ValidationError(f"Item {item.number}: este material ja existe no destino. Selecione o cadastro existente.")
                material = Material(code=f"MAT-{uuid4().hex.upper()}", name=name, unit=unit,
                                    project_id=destination.project_id, **attributes)
                material.full_clean()
                material.save()
                created[key] = material
            elif any(getattr(material, field) != value for field, value in attributes.items()):
                raise ValidationError(f"Item {item.number}: repita a classificação do mesmo material nas linhas da nota.")
        item.material = material
        (
            item.confirmed_quantity, item.conversion_factor, item.review_note,
            item.applied_conversion, item.learned_from,
        ) = resolve_quantity(
            item, material, review["quantity"], review["factor"], review["reason"],
            review.get("conversion_token", ""), lock_rule=True,
        )
        item.confirmed_unit = material.unit.code
        reference = (f"NF-e {receipt.invoice_number}, chave {receipt.access_key}, item {item.number}"
                     if receipt.access_key else f"Entrada sem nota #{receipt.pk}: {receipt.reason}")
        item.movement = register_stock_movement(
            material=material, location=locations[item_destinations[item.pk]], quantity=item.confirmed_quantity, created_by=user,
            movement_type=StockMovementType.PURCHASE_IN if receipt.access_key else StockMovementType.IN,
            note=" | ".join(part for part in (reference, receipt.source, item.review_note) if part),
        )
        item.draft_destination = None
        item.draft_new_material_name = ""
        item.draft_conversion_token = ""
        item.draft_quantity = None
        item.draft_factor = None
        item.draft_reason = ""
        item.save(update_fields=[
            "material", "confirmed_quantity", "confirmed_unit", "conversion_factor", "applied_conversion",
            "learned_from", "review_note", "movement", "draft_destination", "draft_new_material_name",
            "draft_conversion_token", "draft_quantity", "draft_factor", "draft_reason",
        ])
    receipt.confirmed_at = timezone.now()
    receipt.confirmed_by = user
    receipt.draft_split_destinations = False
    used_destinations = set(item_destinations.values())
    receipt.destination_id = next(iter(used_destinations)) if len(used_destinations) == 1 else destination_id
    receipt.save(update_fields=["confirmed_at", "confirmed_by", "destination", "draft_split_destinations"])
