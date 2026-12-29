from decimal import Decimal, ROUND_HALF_UP

from django.db.models import (
    Case,
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce

from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    MeasurementSettlement,
    SettlementStatus,
    WorkflowStatus,
)
from catalog.models import BudgetItem
from rdo.models import (
    DailyWorkActivityEntry,
    DailyWorkLog,
    DailyWorkMaterialEntry,
    DailyWorkOccurrence,
    DailyWorkTeamEntry,
)
from stock.models import MeasurementStockPosting

MONEY_Q = Decimal("0.01")
PCT_Q = Decimal("0.01")
QTY_Q = Decimal("0.001")
NEAR_LIMIT_THRESHOLD = Decimal("85.00")

BILLED_STATUSES = (
    WorkflowStatus.FINALIZED,
    WorkflowStatus.SENT,
    WorkflowStatus.IN_REVIEW,
    WorkflowStatus.AUTHORIZED,
)
EXCLUDED_EXECUTION_STATUSES = (
    WorkflowStatus.CANCELLED,
    WorkflowStatus.REJECTED,
)


def _q(value: Decimal | None, quant: Decimal) -> Decimal:
    return (value or Decimal("0")).quantize(quant, rounding=ROUND_HALF_UP)


def _subquery_count(model, fk_field: str):
    return Coalesce(
        Subquery(
            model.objects.filter(**{fk_field: OuterRef("pk")})
            .order_by()
            .values(fk_field)
            .annotate(total=Count("pk"))
            .values("total")[:1],
            output_field=IntegerField(),
        ),
        Value(0),
    )


def build_project_executive_dashboard(
    project,
    *,
    include_billing: bool = True,
    include_stock: bool = True,
    include_rdo: bool = True,
    near_limit_threshold: Decimal = NEAR_LIMIT_THRESHOLD,
    max_alert_items: int = 8,
    max_pending_stock: int = 5,
    max_recent_rdos: int = 5,
) -> dict:
    dashboard: dict = {
        "include_billing": include_billing,
        "include_stock": include_stock,
        "include_rdo": include_rdo,
        "has_any_section": include_billing or include_stock or include_rdo,
    }

    if include_billing:
        budget_agg = BudgetItem.objects.filter(project=project, is_active=True).aggregate(
            active_items_count=Count("id"),
            contracted_total=Coalesce(
                Sum(
                    ExpressionWrapper(
                        F("qty_contracted") * (F("pu_material") + F("pu_labor")),
                        output_field=DecimalField(max_digits=18, decimal_places=4),
                    )
                ),
                Decimal("0"),
            ),
        )
        contracted_total = _q(budget_agg["contracted_total"], MONEY_Q)

        executed_agg = (
            MeasurementLine.objects.filter(
                period__project=project,
                line_kind=MeasurementLineKind.CONTRACTED,
                item__isnull=False,
            )
            .exclude(period__workflow_status__in=EXCLUDED_EXECUTION_STATUSES)
            .aggregate(
                executed_total=Coalesce(
                    Sum(
                        ExpressionWrapper(
                            (F("qty_period") - Coalesce(F("excess_qty"), Value(Decimal("0"))))
                            * (F("item__pu_material") + F("item__pu_labor")),
                            output_field=DecimalField(max_digits=18, decimal_places=4),
                        )
                    ),
                    Decimal("0"),
                ),
            )
        )
        executed_total = _q(executed_agg["executed_total"], MONEY_Q)
        remaining_contracted_total = _q(max(contracted_total - executed_total, Decimal("0")), MONEY_Q)
        executed_percent = (
            _q(min((executed_total / contracted_total) * Decimal("100"), Decimal("100")), PCT_Q)
            if contracted_total > 0
            else Decimal("0.00")
        )

        periods_agg = MeasurementPeriod.objects.filter(project=project).aggregate(
            total_periods=Count("id"),
            draft_periods=Count("id", filter=Q(workflow_status=WorkflowStatus.DRAFT)),
            billed_periods=Count("id", filter=Q(workflow_status__in=BILLED_STATUSES)),
            billed_total=Coalesce(
                Sum(
                    Case(
                        When(
                            workflow_status__in=BILLED_STATUSES,
                            total_indexed_snapshot__gt=Decimal("0"),
                            then=F("total_indexed_snapshot"),
                        ),
                        When(
                            workflow_status__in=BILLED_STATUSES,
                            then=F("total_total_snapshot"),
                        ),
                        default=Value(Decimal("0")),
                        output_field=DecimalField(max_digits=16, decimal_places=2),
                    )
                ),
                Decimal("0"),
            ),
        )
        billed_total = _q(periods_agg["billed_total"], MONEY_Q)

        settlements_agg = MeasurementSettlement.objects.filter(
            period__project=project,
            period__workflow_status__in=BILLED_STATUSES,
            status=SettlementStatus.ACTIVE,
        ).aggregate(
            received_total=Coalesce(Sum("amount"), Decimal("0")),
        )
        received_total = _q(settlements_agg["received_total"], MONEY_Q)
        receivable_total = _q(max(billed_total - received_total, Decimal("0")), MONEY_Q)
        received_percent = (
            _q(min((received_total / billed_total) * Decimal("100"), Decimal("100")), PCT_Q)
            if billed_total > 0
            else Decimal("0.00")
        )

        # Itens próximos (>= 85%) ou acima de 100% (excedente) em 1 única consulta GROUP BY item_id
        item_progress_rows = (
            MeasurementLine.objects.filter(
                period__project=project,
                line_kind=MeasurementLineKind.CONTRACTED,
                item__is_active=True,
                item__qty_contracted__gt=Decimal("0"),
            )
            .exclude(period__workflow_status__in=EXCLUDED_EXECUTION_STATUSES)
            .values(
                "item_id",
                "item__eap_code",
                "item__description",
                "item__unit__code",
                "item__qty_contracted",
            )
            .annotate(
                measured_qty=Coalesce(Sum("qty_period"), Decimal("0")),
                excess_qty=Coalesce(Sum("excess_qty"), Decimal("0")),
            )
        )
        alert_items: list[dict] = []
        exceeded_items_count = 0
        near_limit_items_count = 0
        for row in item_progress_rows:
            qty_contracted = row["item__qty_contracted"] or Decimal("0")
            measured_qty = row["measured_qty"] or Decimal("0")
            excess_qty = row["excess_qty"] or Decimal("0")
            if qty_contracted <= 0:
                continue
            percent = _q((measured_qty / qty_contracted) * Decimal("100"), PCT_Q)
            is_exceeded = excess_qty > 0 or measured_qty > qty_contracted
            is_near_limit = (not is_exceeded) and percent >= near_limit_threshold
            if not (is_exceeded or is_near_limit):
                continue
            if is_exceeded:
                exceeded_items_count += 1
            else:
                near_limit_items_count += 1
            alert_items.append(
                {
                    "item_id": row["item_id"],
                    "eap_code": row["item__eap_code"],
                    "description": row["item__description"],
                    "unit_code": row["item__unit__code"] or "",
                    "qty_contracted": _q(qty_contracted, QTY_Q),
                    "measured_qty": _q(measured_qty, QTY_Q),
                    "excess_qty": _q(excess_qty, QTY_Q),
                    "percent": percent,
                    "is_exceeded": is_exceeded,
                }
            )
        alert_items.sort(key=lambda entry: (not entry["is_exceeded"], -entry["percent"], entry["eap_code"]))

        dashboard["billing"] = {
            "active_items_count": budget_agg["active_items_count"] or 0,
            "contracted_total": contracted_total,
            "executed_total": executed_total,
            "remaining_contracted_total": remaining_contracted_total,
            "executed_percent": executed_percent,
            "total_periods": periods_agg["total_periods"] or 0,
            "draft_periods": periods_agg["draft_periods"] or 0,
            "billed_periods": periods_agg["billed_periods"] or 0,
            "billed_total": billed_total,
            "received_total": received_total,
            "receivable_total": receivable_total,
            "received_percent": received_percent,
            "exceeded_items_count": exceeded_items_count,
            "near_limit_items_count": near_limit_items_count,
            "alert_items_total": exceeded_items_count + near_limit_items_count,
            "alert_items": alert_items[:max_alert_items],
        }

    if include_stock:
        pending_qs = (
            MeasurementStockPosting.objects.filter(line__period__project=project)
            .exclude(pending_reason="")
            .exclude(line__period__workflow_status=WorkflowStatus.CANCELLED)
        )
        pending_count = pending_qs.count()
        pending_items = (
            list(
                pending_qs.select_related("line__item", "line__period", "material")
                .order_by("line__period__number", "id")[:max_pending_stock]
            )
            if pending_count > 0
            else []
        )
        dashboard["stock"] = {
            "pending_count": pending_count,
            "pending_items": pending_items,
        }

    if include_rdo:
        rdo_qs = DailyWorkLog.objects.filter(project=project)
        rdo_total_count = rdo_qs.count()
        recent_rdos = (
            list(
                rdo_qs.select_related("created_by")
                .annotate(
                    team_entries_count=_subquery_count(DailyWorkTeamEntry, "daily_log_id"),
                    activity_entries_count=_subquery_count(DailyWorkActivityEntry, "daily_log_id"),
                    occurrences_count=_subquery_count(DailyWorkOccurrence, "daily_log_id"),
                    material_entries_count=_subquery_count(DailyWorkMaterialEntry, "daily_log_id"),
                )
                .order_by("-log_date", "-id")[:max_recent_rdos]
            )
            if rdo_total_count > 0
            else []
        )
        dashboard["rdo"] = {
            "total_count": rdo_total_count,
            "latest_log": recent_rdos[0] if recent_rdos else None,
            "recent_logs": recent_rdos,
        }

    return dashboard
