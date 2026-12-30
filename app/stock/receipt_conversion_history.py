from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.db.models import F, Q

from stock.models import MaterialUnitConversion, StockReceiptItem
from stock.purchase_import import normalize_description


HISTORICAL_EQUIVALENCES = {("pc", "un"), ("pec", "un"), ("und", "un"), ("mt", "m"), ("brs", "vr")}
WEIGHT_UNITS = {"kg", "quilo", "quilos", "quilograma", "quilogramas", "g", "mg", "grama", "gramas", "t", "ton", "tonelada"}
FACTOR_PRECISION = Decimal("0.00000001")
MAX_FACTOR = Decimal("99999999.99999999")


def confirmed_receipt_items(materials):
    return StockReceiptItem.objects.filter(
        receipt__access_key__isnull=False, receipt__confirmed_at__isnull=False, material__in=materials,
        movement__material_id=F("material_id"),
    ).filter(
        Q(movement__location_id=F("receipt__destination_id"))
        | Q(movement__location__project_id=F("receipt__destination__project_id")),
    ).filter(
        Q(receipt__destination__project_id=F("material__project_id"))
        | Q(receipt__destination__project__isnull=True, material__project__isnull=True),
    ).order_by()


def _history(receipt, items, materials):
    if not receipt.access_key or not receipt.supplier_document:
        return {}
    codes = {item.supplier_code for item in items if item.supplier_code}
    previous = confirmed_receipt_items(materials).filter(
        receipt__supplier_document=receipt.supplier_document, supplier_code__in=codes,
        confirmed_unit=F("material__unit__code"),
        confirmed_quantity__gt=0, original_quantity__gt=0, learned_from__isnull=True,
        movement__quantity=F("confirmed_quantity"),
    ).select_related("material__unit", "receipt").defer("receipt__original_xml").order_by("-receipt__confirmed_at", "-pk")
    grouped = defaultdict(lambda: defaultdict(list))
    for line in previous:
        source = normalize_description(line.original_unit)
        if source in {normalize_description(line.confirmed_unit), normalize_description(line.material.unit.name)}:
            continue
        grouped[line.supplier_code, source][line.material_id].append(line)
    return grouped


def _factor(line):
    if line.conversion_factor:
        if (line.original_quantity * line.conversion_factor).quantize(Decimal("0.001")) == line.confirmed_quantity:
            return line.conversion_factor
        return None
    try:
        factor = (line.confirmed_quantity / line.original_quantity).quantize(FACTOR_PRECISION)
    except InvalidOperation:
        return None
    if FACTOR_PRECISION <= factor <= MAX_FACTOR and line.original_quantity * factor == line.confirmed_quantity:
        return factor
    return None


def _candidate(samples):
    latest = samples[0]
    source = normalize_description(latest.original_unit)
    target = normalize_description(latest.confirmed_unit)
    if (source in WEIGHT_UNITS) != (target in WEIGHT_UNITS):
        return None, (
            "O histórico tem conversão entre peso e outra unidade. Confira a quantidade desta entrega. "
            f"Na NF-e {latest.receipt.invoice_number}, {latest.original_quantity.normalize():f} {latest.original_unit} "
            f"resultaram em {latest.confirmed_quantity.normalize():f} {latest.confirmed_unit}."
        )

    factors = {_factor(line) for line in samples}
    if len(factors) == 1 and None not in factors:
        factor = factors.pop()
        evidenced = (
            any(line.conversion_factor for line in samples)
            or (factor == 1 and (source, target) in HISTORICAL_EQUIVALENCES)
            or (
                len({line.receipt_id for line in samples}) >= 2
                and len({line.original_quantity for line in samples}) >= 2
            )
        )
        if evidenced:
            return factor, (
                f"Histórico do fornecedor: × {factor.normalize():f} para {latest.confirmed_unit} "
                f"(NF-e {latest.receipt.invoice_number}, item {latest.number})."
            )
    message = "Há conversões diferentes no histórico." if len(factors) > 1 else "O histórico ainda não confirma um fator fixo."
    return None, f"{message} Confira a quantidade desta entrega."


def _token(source, factor):
    return f"historico:{source.pk}:{factor.normalize():f}"


def _disabled_rules(materials):
    return MaterialUnitConversion.objects.filter(
        material__in=materials, target_unit_id=F("material__unit_id"), is_active=False,
    )


def historical_choices(receipt, items, materials):
    history = _history(receipt, items, materials)
    if not history:
        return {}
    disabled = set(_disabled_rules(materials).values_list("material_id", "normalized_source_unit"))
    choices = {}
    for item in items:
        source = normalize_description(item.original_unit)
        matches = history.get((item.supplier_code, source), {})
        for material_id, samples in matches.items():
            if (material_id, source) in disabled:
                factor, description = None, "A conversão cadastrada está desativada. Confira a quantidade desta entrega."
            else:
                factor, description = _candidate(samples)
            choices.setdefault(str(item.pk), {})[str(material_id)] = {
                "token": _token(samples[0], factor) if factor is not None else "",
                "description": description,
                "factor": f"{factor.normalize():f}" if factor is not None else "",
            }
    return choices


def historical_factor(item, material, token):
    source = normalize_description(item.original_unit)
    if _disabled_rules([material]).filter(normalized_source_unit=source).exists():
        return None, None
    history = _history(item.receipt, [item], [material])
    samples = history.get((item.supplier_code, source), {}).get(material.pk)
    if samples:
        factor, _ = _candidate(samples)
        if factor is not None and _token(samples[0], factor) == token:
            return samples[0], factor
    return None, None
