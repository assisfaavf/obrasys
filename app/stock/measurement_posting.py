from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from billing.models import MeasurementPeriod, WorkflowStatus
from stock.material_matching import identification_unit, project_description_key
from stock.models import (
    Material, MaterialEapReference, MaterialMeasurementWarehouse, MeasurementStockAction, MeasurementStockConsumption,
    MeasurementStockConsumptionStatus, MeasurementStockPosting, MeasurementStockRule, ProjectStockSettings, StockLocation,
    StockBalance, StockIssueAllocation, StockLocationType, StockMovementType,
)
from stock.purchase_import import normalize_description
from stock.receiving import registered_conversions
from stock.services import QTY_Q, register_stock_movement


def _selection(line):
    item = line.item
    unit = item.unit if item else line.extra_unit
    material_query = Material.objects.filter(project_id=line.period.project_id, is_active=True).select_related("unit")
    if item:
        material_query = material_query.filter(is_supply=item.is_supply)
    else:
        material_query = material_query.filter(is_supply=False)
    if item:
        rule = MeasurementStockRule.objects.filter(item=item).select_related("material__unit").first()
        if rule:
            if item.is_supply and rule.action != MeasurementStockAction.CONSUME:
                return None, "", Decimal("0"), "A regra do insumo medido deve baixar o estoque."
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


def _warehouse_for_material(material, configuration, action):
    assigned = MaterialMeasurementWarehouse.objects.filter(material=material).values_list("warehouse_id", flat=True).first()
    active = StockLocation.objects.filter(
        project_id=configuration.project_id, location_type=StockLocationType.PROJECT, is_active=True,
    )
    if action == MeasurementStockAction.CONSUME:
        stocked = StockBalance.objects.filter(
            material=material, location__in=active, quantity__gt=0,
        ).order_by("location_id").values_list("location_id", flat=True)
        origins = list(stocked[:2])
        if len(origins) == 1:
            return origins[0], ""
        if len(origins) > 1:
            if assigned and stocked.filter(location_id=assigned).exists():
                return assigned, ""
            return None, f"{material.name} tem saldo em mais de um almoxarifado. Defina a origem no Estoque da obra."
        if not assigned and active.count() != 1:
            return None, f"{material.name} está sem saldo nos almoxarifados ativos da obra."
    if assigned:
        return assigned, ""
    if active.count() == 1:
        return configuration.warehouse_id, ""
    return None, f"Defina o almoxarifado do material {material.name} no Estoque da obra."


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
    desired = (remaining * factor).quantize(QTY_Q) if material else Decimal("0")
    if not problem and desired > Decimal("99999999999.999"):
        problem = "A quantidade convertida excede o limite do estoque."

    same_posting = (
        material and posting.material_id == material.pk and posting.unit_id == material.unit_id
        and posting.action == action
    )
    original_warehouse_id = posting.warehouse_id
    target_id = original_warehouse_id
    if not problem and desired and not (same_posting and posting.quantity >= desired):
        target_id, problem = _warehouse_for_material(material, configuration, action)
        if not problem and same_posting and posting.quantity and target_id != original_warehouse_id:
            problem = "O saldo desta linha já foi movimentado em outro almoxarifado. Registre a retirada adicional e vincule-a à medição."

    if not problem:
        warehouses = {
            warehouse.pk: warehouse for warehouse in StockLocation.objects.select_for_update().filter(
                pk__in={original_warehouse_id, target_id},
            ).order_by("pk")
        }
        target = warehouses[target_id]
        if desired and not (same_posting and posting.quantity >= desired) and (
            not target.is_active or target.project_id != period.project_id or target.location_type != StockLocationType.PROJECT
        ):
            problem = "O almoxarifado do material está indisponível nesta obra."

    if not problem:
        try:
            with transaction.atomic():
                if same_posting and target_id == original_warehouse_id:
                    _post(posting, material, action, desired - posting.quantity, user)
                else:
                    if posting.quantity:
                        _reverse(posting, user)
                    if desired:
                        posting.warehouse = target
                        _post(posting, material, action, desired, user)
        except ValidationError as exc:
            posting.warehouse_id = original_warehouse_id
            problem = f"{target.name}: {' '.join(exc.messages)}"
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
