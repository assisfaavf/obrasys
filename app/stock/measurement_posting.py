from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from billing.models import MeasurementPeriod, WorkflowStatus
from stock.material_matching import identification_unit, project_description_key
from stock.models import (
    Material, MaterialEapReference, MeasurementStockAction, MeasurementStockConsumption,
    MeasurementStockConsumptionStatus, MeasurementStockPosting, MeasurementStockRule, ProjectStockSettings, StockLocation,
    StockIssueAllocation, StockMovementType,
)
from stock.purchase_import import normalize_description
from stock.receiving import registered_conversions
from stock.services import QTY_Q, register_stock_movement


def _selection(line):
    item = line.item
    unit = item.unit if item else line.extra_unit
    material_query = Material.objects.filter(project_id=line.period.project_id, is_active=True).select_related("unit")
    if item:
        rule = MeasurementStockRule.objects.filter(item=item).select_related("material__unit").first()
        if rule:
            if rule.action == MeasurementStockAction.IGNORE:
                return None, rule.action, Decimal("0"), ""
            if not rule.material_id or not material_query.filter(pk=rule.material_id).exists():
                return None, "", Decimal("0"), "O material da regra de estoque está indisponível nesta obra."
            return rule.material, rule.action, rule.factor, ""
        codes = MaterialEapReference.objects.filter(eap_code=item.eap_code, material__in=material_query)
        matches = list(material_query.filter(eap_references__in=codes).distinct())
    else:
        matches = []
    if not matches:
        name_key = project_description_key(item.description if item else line.extra_description)
        if name_key:
            matches = [material for material in material_query if project_description_key(material.name) == name_key]
    if len(matches) != 1:
        return None, "", Decimal("0"), (
            "Há mais de um material correspondente." if matches else "Material sem vínculo no catálogo da obra."
        )
    material = matches[0]
    if unit and identification_unit(unit.code) == identification_unit(material.unit.code):
        return material, MeasurementStockAction.CONSUME, Decimal("1"), ""
    conversion = registered_conversions().filter(
        material=material, normalized_source_unit=normalize_description(unit.code),
    ).first() if unit else None
    if conversion:
        return material, MeasurementStockAction.CONSUME, conversion.factor, ""
    return material, MeasurementStockAction.CONSUME, Decimal("0"), "A unidade medida precisa de uma regra de conversão."


def _post(posting, material, action, delta, user):
    if not delta:
        return
    if action == MeasurementStockAction.RECEIVE:
        movement_type = StockMovementType.IN if delta > 0 else StockMovementType.OUT
    else:
        movement_type = StockMovementType.MEASUREMENT_OUT if delta > 0 else StockMovementType.MEASUREMENT_OUT_REVERSAL
    register_stock_movement(
        material=material, location=posting.warehouse, movement_type=movement_type, quantity=abs(delta),
        created_by=user, measurement=posting.line.period,
        note=f"Medição {posting.line.period.number} · linha #{posting.line_id} · integração com estoque",
    )


@transaction.atomic
def synchronize_measurement_stock(line, *, user=None, previous_quantity=None, allow_closed=False):
    period = MeasurementPeriod.objects.select_for_update().get(pk=line.period_id)
    if period.workflow_status == WorkflowStatus.CANCELLED or (period.workflow_status != WorkflowStatus.DRAFT and not allow_closed):
        return
    line = type(line).objects.select_related("period", "item__unit", "extra_unit").get(pk=line.pk)
    configuration = ProjectStockSettings.objects.select_related("warehouse").filter(project_id=period.project_id).first()
    if not configuration:
        return
    posting = MeasurementStockPosting.objects.filter(line=line).select_related("warehouse", "material").first()
    if posting is None:
        existing_at_cutover = line.created_at < configuration.enabled_at
        if existing_at_cutover and previous_quantity is None:
            return
        posting = MeasurementStockPosting(
            line=line, warehouse=configuration.warehouse,
            baseline_quantity=previous_quantity if existing_at_cutover else Decimal("0"),
        )

    allocations = StockIssueAllocation.objects.filter(history__line=line)
    if line.created_at < configuration.enabled_at:
        allocations = allocations.filter(history__created_at__gte=configuration.enabled_at)
    allocated = allocations.aggregate(total=Sum("measured_quantity"))["total"] or Decimal("0")
    remaining = max(line.qty_period - posting.baseline_quantity - allocated, Decimal("0"))
    material, action, factor, problem = _selection(line) if remaining else (None, "", Decimal("0"), "")
    if allocated and action == MeasurementStockAction.RECEIVE:
        problem = "Remova o vínculo de saída antes de aplicar uma regra de entrada."
    if remaining and material and MeasurementStockConsumption.objects.filter(
        measurement=period, material=material, consumed_quantity__gt=0, stock_movement__isnull=False,
        stock_movement__application_item__isnull=True,
    ).exclude(status__in=[MeasurementStockConsumptionStatus.REVERSED, MeasurementStockConsumptionStatus.CANCELLED]).exists():
        problem = "Concilie a baixa legada deste material antes de movimentar automaticamente."
    posting.warehouse = StockLocation.objects.select_for_update().get(pk=posting.warehouse_id)
    if not posting.warehouse.is_active or posting.warehouse.project_id != period.project_id:
        problem = "O almoxarifado da integração está indisponível nesta obra."
    desired = (remaining * factor).quantize(QTY_Q) if material else Decimal("0")
    if not problem and desired > Decimal("99999999999.999"):
        problem = "A quantidade convertida excede o limite do estoque."

    if not problem:
        try:
            with transaction.atomic():
                more_of_same = (
                    material and posting.material_id == material.pk and posting.unit_id == material.unit_id
                    and posting.action == action
                )
                if more_of_same:
                    _post(posting, material, action, desired - posting.quantity, user)
                else:
                    if posting.quantity:
                        _reverse(posting, user)
                    if desired:
                        _post(posting, material, action, desired, user)
        except ValidationError as exc:
            problem = " ".join(exc.messages)
        else:
            posting.material = material
            posting.unit_id = material.unit_id if material else None
            posting.action = action
            posting.quantity = desired
    posting.pending_reason = problem[:255]
    posting.save()
    return posting


def _reverse(posting, user):
    if posting.material.unit_id != posting.unit_id:
        raise ValidationError("Concilie a unidade anterior do material antes de estornar a medição.")
    _post(posting, posting.material, posting.action, -posting.quantity, user)


@transaction.atomic
def reverse_measurement_postings(postings, *, user=None):
    postings = list(postings.filter(quantity__gt=0).select_related("material", "warehouse", "line__period"))
    list(StockLocation.objects.select_for_update().filter(pk__in={p.warehouse_id for p in postings}).order_by("pk"))
    for posting in postings:
        _reverse(posting, user)
        posting.quantity = Decimal("0")
        posting.pending_reason = ""
        posting.save(update_fields=["quantity", "pending_reason"])
