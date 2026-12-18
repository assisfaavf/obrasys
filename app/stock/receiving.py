import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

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
        if (not 1 <= len(code) <= 80 or not 1 <= len(description) <= 255 or not 1 <= len(unit) <= 40
                or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,4})?", quantity) or Decimal(quantity) <= 0):
            raise ValidationError(f"Item {line_number}: codigo, descricao, unidade ou quantidade invalida.")
        items.append(dict(number=line_number, supplier_code=code, description=description,
                          original_unit=unit, original_quantity=Decimal(quantity)))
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
        }
    return choices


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


def suggest_material(receipt, item, *, destination=None, materials=None):
    eligible = destination_materials(destination or receipt.destination)
    if receipt.supplier_document and item.supplier_code:
        historical = confirmed_receipt_items(eligible).filter(
            receipt__supplier_document=receipt.supplier_document,
            supplier_code=item.supplier_code,
        ).values_list("material_id", flat=True).distinct()
        references = MaterialSupplierReference.objects.filter(
            supplier_document=receipt.supplier_document, supplier_code=item.supplier_code, material__in=eligible,
        ).values_list("material_id", flat=True).distinct()
        matches = set(historical[:2]) | set(references[:2])
        if matches:
            return eligible.filter(pk=next(iter(matches))).first() if len(matches) == 1 else None

    confirmed, references = description_reference_ids(item.description, item.original_unit, eligible)
    matches = confirmed | references
    if matches:
        return eligible.get(pk=next(iter(matches))) if len(matches) == 1 else None

    description = normalize_description(item.description)
    for supplier in (receipt.source, ""):
        aliases = MaterialAlias.objects.filter(
            supplier__iexact=supplier, normalized_alias=description, material__in=eligible,
        ).order_by().values_list("material_id", flat=True).distinct()
        matches = list(aliases[:2])
        if matches:
            return Material.objects.get(pk=matches[0]) if len(matches) == 1 else None

    if materials is None:
        materials = eligible.only("id", "name", "brand")
    source_tokens = _description_tokens(item.description)
    matches = [
        material for material in materials
        if normalize_description(material.name) == description and _description_tokens(material.name) == source_tokens
    ]
    if matches:
        return matches[0] if len(matches) == 1 else None
    matches = [material for material in materials if _equivalent_description(source_tokens, material)]
    return matches[0] if len(matches) == 1 else None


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
            for item in items:
                item.material = suggest_material(receipt, item, materials=materials)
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
        item.save(update_fields=["material", "confirmed_quantity", "confirmed_unit", "conversion_factor", "applied_conversion",
                                 "learned_from", "review_note", "movement"])
    receipt.confirmed_at = timezone.now()
    receipt.confirmed_by = user
    used_destinations = set(item_destinations.values())
    receipt.destination_id = next(iter(used_destinations)) if len(used_destinations) == 1 else destination_id
    receipt.save(update_fields=["confirmed_at", "confirmed_by", "destination"])
