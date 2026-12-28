from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from billing.models import MeasurementLineHistory, MeasurementPeriod, WorkflowStatus
from stock.material_matching import project_description_key
from stock.models import (
    Material, MaterialEapReference, MeasurementMaterial, MeasurementStockAction, MeasurementStockConsumption,
    MeasurementStockConsumptionStatus, MeasurementStockPosting, MeasurementStockRule, ProjectStockSettings,
    StockIssue, StockIssueAllocation, StockIssueItem, StockIssueReturn, StockLocation, StockLocationType,
    StockMovement, StockMovementType,
)
from stock.services import register_stock_movement


def issue_locations(*, withdrawal=False):
    locations = StockLocation.objects.filter(is_active=True, location_type=StockLocationType.PROJECT)
    return locations if withdrawal else locations.filter(application_issues_enabled=True)


def draft_history(history_id):
    history = MeasurementLineHistory.objects.select_related(
        "line__period", "line__item", "line__location", "line__extra_unit",
    ).filter(pk=history_id, is_generated_additional_entry=False).first()
    if history is None:
        raise ValidationError("Escolha uma aplicação registrada na medição.")
    period = MeasurementPeriod.objects.select_for_update().get(pk=history.line.period_id)
    if period.workflow_status != WorkflowStatus.DRAFT:
        raise ValidationError("O vínculo só pode ser alterado em uma medição em rascunho.")
    # Re-read after locking the period. Edits to history use the same lock.
    current = MeasurementLineHistory.objects.select_related("line__item", "line__location", "line__extra_unit").filter(
        pk=history_id, line__period=period, is_generated_additional_entry=False,
    ).first()
    if current is None:
        raise ValidationError("A aplicação foi alterada. Abra a medição novamente.")
    current.line.period = period
    return current


def _validate_history_scope(issue, history):
    line = history.line
    if issue.location.project_id != line.period.project_id:
        raise ValidationError("A saída e a medição devem pertencer à mesma obra.")
    if issue.project_location_id and line.location_id and line.location_id != issue.project_location_id:
        raise ValidationError("O local de aplicação da saída é diferente do registrado na medição.")
    if issue.discipline_id and line.item_id and line.item.discipline_id and line.item.discipline_id != issue.discipline_id:
        raise ValidationError("A disciplina da saída é diferente da disciplina do item da medição.")


def _unadopted_legacy(issue, history, material):
    return MeasurementStockConsumption.objects.filter(
        measurement=history.line.period, stock_location_id=issue.location_id, material=material,
        consumed_quantity__gt=0, stock_movement__isnull=False, stock_movement__application_item__isnull=True,
    ).exclude(status__in=[MeasurementStockConsumptionStatus.CANCELLED, MeasurementStockConsumptionStatus.REVERSED])


def _check_quantity(value, label):
    if value is None or not value.is_finite() or not Decimal("0.001") <= value <= Decimal("99999999999.999"):
        raise ValidationError(f"Informe uma quantidade válida para {label}.")
    if value.quantize(Decimal("0.001")) != value:
        raise ValidationError(f"Use até três casas decimais para {label}.")


@transaction.atomic
def create_issue(*, request_id, location, header, lines, user, history_id=None, withdrawal=False):
    if withdrawal and history_id:
        raise ValidationError("Registre a retirada antes de informar a aplicação.")
    history = draft_history(history_id) if history_id else None
    locked_location = issue_locations(withdrawal=withdrawal).select_for_update().filter(pk=location.pk).first()
    if not locked_location:
        raise ValidationError("Almoxarifado indisponível para esta saída.")
    issue, created = StockIssue.objects.get_or_create(
        request_id=request_id, defaults={
            **header, "location": locked_location, "created_by": user, "source_history": history, "is_withdrawal": withdrawal,
        },
    )
    if (issue.created_by_id, issue.location_id, issue.source_history_id, issue.is_withdrawal) != (
        user.pk, locked_location.pk, history_id, withdrawal,
    ):
        raise ValidationError("Identificador de saída já utilizado.")
    if not created:
        return issue
    issue.full_clean()
    if history:
        _validate_history_scope(issue, history)
        if ProjectStockSettings.objects.filter(project_id=locked_location.project_id).exists():
            raise ValidationError("Esta obra movimenta o estoque automaticamente pela medição. Vincule uma saída já entregue quando houver.")
    if not lines or (history and len(lines) != 1):
        raise ValidationError("A saída precisa de materiais. Registre um item por histórico quando partir da medição.")
    materials = set()
    for material, requested in lines:
        _check_quantity(requested, "a saída")
        if material.pk in materials:
            raise ValidationError("Some a quantidade do mesmo material em uma única linha.")
        if not material.is_active or material.project_id != locked_location.project_id:
            raise ValidationError("Selecione apenas materiais ativos do catálogo da obra.")
        if history and _unadopted_legacy(issue, history, material).exists():
            raise ValidationError("Já existe uma baixa legada para este material na medição. Vincule a baixa existente.")
        materials.add(material.pk)
        StockIssueItem.objects.create(issue=issue, material=material, unit=material.unit, requested_quantity=requested)
    return issue


def issue_item_totals(item):
    returned = item.returns.aggregate(total=Sum("movement__quantity"))["total"] or Decimal("0")
    allocated = item.allocations.aggregate(total=Sum("quantity"))["total"] or Decimal("0")
    return returned, allocated, (item.quantity or Decimal("0")) - returned - allocated


def _allocate(item, history, quantity, measured_quantity, reason, user, *, request_id=None, previous_quantity=None):
    if not item.movement_id:
        raise ValidationError("Confirme a saída antes de vinculá-la à medição.")
    _validate_history_scope(item.issue, history)
    line = history.line
    if line.item_id and item.material.is_supply != line.item.is_supply:
        raise ValidationError("A saída e o item medido devem ter a mesma classificação de insumo.")
    rule = MeasurementStockRule.objects.filter(item_id=line.item_id).first() if line.item_id else None
    if rule and rule.action == MeasurementStockAction.RECEIVE:
        raise ValidationError("O item da medição tem regra de entrada e não pode receber vínculo de saída.")
    if item.issue.is_withdrawal and rule and rule.action == MeasurementStockAction.CONSUME and rule.material_id != item.material_id:
        raise ValidationError("O material da retirada difere do material definido na regra de estoque da medição.")
    posting = MeasurementStockPosting.objects.filter(line=line, quantity__gt=0).first()
    if posting and posting.material_id != item.material_id:
        raise ValidationError("O material da saída é diferente daquele baixado automaticamente pela medição.")
    _check_quantity(quantity, "o vínculo")
    measured_unit_id = line.item.unit_id if line.item_id else line.extra_unit_id
    if item.unit_id == measured_unit_id:
        if measured_quantity is not None and measured_quantity != quantity:
            raise ValidationError("Na mesma unidade, as quantidades vinculada e medida devem ser iguais.")
        measured_quantity = quantity
    elif not reason:
        raise ValidationError("Justifique a correspondência entre unidades diferentes.")
    _check_quantity(measured_quantity, "a medição")
    existing = item.allocations.filter(history=history).first()
    if existing:
        if (existing.quantity, existing.measured_quantity) == (quantity, measured_quantity):
            return existing
        raise ValidationError("Desvincule a saída antes de vincular uma quantidade diferente.")
    if _unadopted_legacy(item.issue, history, item.material).exists():
        raise ValidationError("Vincule a baixa legada já registrada para este material antes de prosseguir.")
    reference_ids = set()
    if line.item_id:
        reference_ids = set(MaterialEapReference.objects.filter(
            eap_code=line.item.eap_code, material__project_id=line.period.project_id,
        ).values_list("material_id", flat=True))
    if reference_ids and item.material_id not in reference_ids:
        raise ValidationError("O material da saída é diferente do material vinculado à EAP da medição.")
    measured_description = line.item.description if line.item_id else line.extra_description
    if not reason and len(reference_ids) != 1 and (
        project_description_key(measured_description) != project_description_key(item.material.name)
    ):
        raise ValidationError("Justifique a correspondência entre o material e o item medido.")
    if quantity > issue_item_totals(item)[2]:
        raise ValidationError("A quantidade excede o saldo da saída disponível para vínculo.")
    already_measured = history.stock_allocations.aggregate(total=Sum("measured_quantity"))["total"] or Decimal("0")
    if measured_quantity + already_measured > history.quantity_added:
        raise ValidationError("A quantidade vinculada excede a quantidade desse histórico de medição.")
    allocation = StockIssueAllocation.objects.create(
        item=item, history=history, quantity=quantity, measured_quantity=measured_quantity, reason=reason, created_by=user,
        request_id=request_id,
    )
    from stock.measurement_posting import synchronize_measurement_stock

    updated = synchronize_measurement_stock(line, user=user, previous_quantity=previous_quantity)
    if posting and updated and updated.pending_reason:
        raise ValidationError(updated.pending_reason)
    return allocation


@transaction.atomic
def confirm_issue(issue_id, quantities, user, *, measured_quantity=None, reason=""):
    # A confirmation retry remains safe even after the measurement leaves the draft workflow.
    issue = StockIssue.objects.get(pk=issue_id)
    if issue.confirmed_at:
        return issue
    history_id = issue.source_history_id
    history = draft_history(history_id) if history_id else None
    issue = StockIssue.objects.select_for_update(of=("self",)).select_related("location").get(pk=issue_id)
    if issue.confirmed_at:
        return issue
    if issue.source_history_id != history_id:
        raise ValidationError("O vínculo da saída foi alterado. Abra a conferência novamente.")
    location = issue_locations(withdrawal=issue.is_withdrawal).select_for_update().filter(pk=issue.location_id).first()
    if location is None:
        raise ValidationError("Este almoxarifado não está habilitado para saídas por aplicação.")
    items = list(issue.items.select_related("material", "unit"))
    if not items or set(quantities) != {item.pk for item in items}:
        raise ValidationError("Confira a quantidade de todos os itens da saída.")
    for item in items:
        material = Material.objects.select_for_update().get(pk=item.material_id)
        if not material.is_active or material.project_id != location.project_id or material.unit_id != item.unit_id:
            raise ValidationError("O cadastro do material mudou. Registre uma nova saída com a unidade atual.")
        quantity = quantities[item.pk]
        _check_quantity(quantity, "a quantidade conferida")
        if quantity > item.requested_quantity:
            raise ValidationError("A quantidade conferida excede a solicitada.")
        reference = f"Retirada #{issue.pk} · {issue.responsible}" if issue.is_withdrawal else (
            f"Saída por aplicação #{issue.pk}, item #{item.pk} · {issue.project_location}"
        )
        item.movement = register_stock_movement(
            material=material, location=location, movement_type=StockMovementType.OUT, quantity=quantity,
            created_by=user, note=reference,
        )
        item.quantity = quantity
        item.save(update_fields=["quantity", "movement"])
        if history:
            _allocate(item, history, quantity, measured_quantity, reason, user)
    issue.confirmed_at = timezone.now()
    issue.confirmed_by = user
    issue.save(update_fields=["confirmed_at", "confirmed_by"])
    return issue


def _lock_issue_item(item_id):
    issue_id = StockIssueItem.objects.values_list("issue_id", flat=True).get(pk=item_id)
    StockIssue.objects.select_for_update().get(pk=issue_id)
    return StockIssueItem.objects.select_related("issue__location", "material", "unit").get(pk=item_id)


@transaction.atomic
def allocate_issue_item(item_id, history_id, quantity, measured_quantity, reason, user):
    history = draft_history(history_id)
    item = _lock_issue_item(item_id)
    return _allocate(item, history, quantity, measured_quantity, reason, user)


@transaction.atomic
def measure_withdrawal_item(
    item_id, *, request_id, period, budget_item, project_location, application_date, quantity,
    measured_quantity, reason, excess_justification, user,
):
    from billing.services.measurement_lines import add_or_merge_contracted_line

    period = MeasurementPeriod.objects.select_for_update().get(pk=period.pk)
    item = _lock_issue_item(item_id)
    if not item.issue.is_withdrawal or not item.movement_id:
        raise ValidationError("Confirme a retirada antes de registrar a aplicação.")
    if {item.issue.location.project_id, budget_item.project_id, project_location.project_id} != {period.project_id}:
        raise ValidationError("A retirada, a medição, o item e o local devem pertencer à mesma obra.")
    measured_quantity = quantity if measured_quantity is None and item.unit_id == budget_item.unit_id else measured_quantity
    _check_quantity(measured_quantity, "a medição")
    previous = StockIssueAllocation.objects.filter(request_id=request_id).select_related("history__line").first()
    if previous:
        history = previous.history
        if (previous.item_id, previous.created_by_id, history.line.period_id, history.line.item_id,
            history.line.location_id, history.application_date, previous.quantity, previous.measured_quantity) != (
            item.pk, user.pk, period.pk, budget_item.pk, project_location.pk, application_date, quantity, measured_quantity,
        ):
            raise ValidationError("Identificador de conferência já utilizado.")
        return previous
    if period.workflow_status != WorkflowStatus.DRAFT:
        raise ValidationError("Escolha uma medição em rascunho.")

    def link_application(history, previous_quantity):
        return _allocate(item, history, quantity, measured_quantity, reason, user,
                         request_id=request_id, previous_quantity=previous_quantity)

    add_or_merge_contracted_line(
        period=period, item=budget_item, location=project_location, qty_period=measured_quantity,
        application_date=application_date, excess_justification=excess_justification,
        created_by=user, on_history_created=link_application,
    )
    return StockIssueAllocation.objects.get(request_id=request_id)


@transaction.atomic
def unlink_issue_allocation(allocation, user=None):
    history = draft_history(allocation.history_id)
    _lock_issue_item(allocation.item_id)
    StockIssueAllocation.objects.filter(pk=allocation.pk).delete()
    from stock.measurement_posting import synchronize_measurement_stock

    synchronize_measurement_stock(history.line, user=user)


@transaction.atomic
def return_issue_item(item_id, request_id, quantity, reason, user):
    item = _lock_issue_item(item_id)
    if not item.issue.location.is_active:
        raise ValidationError("O almoxarifado desta saída está inativo e não aceita devoluções.")
    _check_quantity(quantity, "a devolução")
    reason = reason.strip()
    if not reason:
        raise ValidationError("Informe o motivo da devolução.")
    previous = StockIssueReturn.objects.filter(request_id=request_id).select_related("movement").first()
    if previous:
        if previous.item_id != item.pk or previous.movement.quantity != quantity:
            raise ValidationError("Identificador de devolução já utilizado.")
        return previous
    if not item.movement_id or quantity > issue_item_totals(item)[2]:
        raise ValidationError("A devolução excede a quantidade entregue disponível. Revise os vínculos da medição.")
    material = Material.objects.select_for_update().get(pk=item.material_id)
    if material.unit_id != item.unit_id:
        raise ValidationError("A unidade deste material mudou. Confira a devolução no almoxarifado.")
    movement = register_stock_movement(
        material=material, location=item.issue.location, movement_type=StockMovementType.IN, quantity=quantity,
        created_by=user, note=f"Devolução da saída #{item.issue_id}, item #{item.pk} · {reason}",
    )
    return StockIssueReturn.objects.create(request_id=request_id, item=item, movement=movement)


@transaction.atomic
def adopt_legacy_issue(movement_id, history_id, quantity, measured_quantity, reason, user):
    history = draft_history(history_id)
    movement = StockMovement.objects.select_related("location", "material__unit").filter(
        pk=movement_id, measurement=history.line.period, movement_type=StockMovementType.MEASUREMENT_OUT,
        measurement_material__isnull=False, location__in=issue_locations(),
    ).first()
    if movement is None:
        raise ValidationError("Escolha uma baixa legada da mesma medição em um almoxarifado habilitado.")
    legacy_item = MeasurementMaterial.objects.select_for_update().get(pk=movement.measurement_material_id)
    existing = StockIssueItem.objects.filter(movement=movement).first()
    if existing:
        return allocate_issue_item(existing.pk, history.pk, quantity, measured_quantity, reason, user)
    legacy = MeasurementStockConsumption.objects.filter(
        measurement_material_id=movement.measurement_material_id, stock_movement=movement,
        status=MeasurementStockConsumptionStatus.ACTIVE, consumed_quantity=movement.quantity,
        pending_quantity=0, reversal_movement__isnull=True,
    ).exists()
    has_one_movement = StockMovement.objects.filter(
        measurement_material_id=movement.measurement_material_id,
        movement_type__in=[StockMovementType.MEASUREMENT_OUT, StockMovementType.MEASUREMENT_OUT_REVERSAL],
    ).count() == 1
    line = history.line
    if (
        not legacy or not has_one_movement or not line.location_id or not line.item_id or not line.item.discipline_id
        or legacy_item.unit_id != movement.material.unit_id
    ):
        raise ValidationError("A baixa legada exige conciliação manual. Use uma baixa única e ativa, com local e disciplina.")
    issue = StockIssue.objects.create(
        request_id=uuid5(NAMESPACE_URL, f"obrasys-legacy-stock-movement-{movement.pk}"),
        location=movement.location, project_location=line.location, discipline=line.item.discipline,
        application_date=history.application_date, responsible=movement.created_by.get_username() if movement.created_by_id else "Almoxarifado",
        reference=history.application_reference, created_by=user, confirmed_by=user, confirmed_at=movement.occurred_at,
    )
    item = StockIssueItem.objects.create(
        issue=issue, material=movement.material, unit=movement.material.unit, requested_quantity=movement.quantity,
        quantity=movement.quantity, movement=movement,
    )
    return _allocate(item, history, quantity, measured_quantity, reason, user)
