from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Case, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.utils import timezone

from billing.models import (
    FinancialStatus,
    MeasurementPeriod,
    SettlementStatus,
)
from billing.services.measurement_calc import (
    COLLECTIBLE_WORKFLOW_STATUSES,
    sync_overdue_financial_statuses,
)
from billing.views.helpers import _parse_positive_int
from core.models import Client, Project
from core.permissions import filter_projects_for_user, rbac_required


def _parse_iso_date(raw_value: str | None) -> date | None:
    value = (raw_value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


FINANCIAL_STATUS_LABELS = {
    FinancialStatus.OPEN: "Em aberto",
    FinancialStatus.PARTIALLY_PAID: "Parcialmente pago",
    FinancialStatus.OVERDUE: "Vencido",
    FinancialStatus.PAID: "Quitado",
}


@rbac_required("billing.view_measurementperiod")
def receivables_list_view(request):
    today = timezone.localdate()

    allowed_projects = filter_projects_for_user(
        Project.objects.select_related("client").order_by("name", "id"),
        request.user,
    )
    allowed_clients = Client.objects.filter(projects__in=allowed_projects).distinct().order_by("name", "id")

    base_qs = filter_projects_for_user(
        MeasurementPeriod.objects.select_related("project", "project__client").filter(
            workflow_status__in=COLLECTIBLE_WORKFLOW_STATUSES,
        ),
        request.user,
        "project_id",
    )

    # Keep OVERDUE statuses fresh relative to today before filtering
    sync_overdue_financial_statuses(base_qs, reference_date=today)

    client_id = _parse_positive_int(request.GET.get("client"))
    project_id = _parse_positive_int(request.GET.get("project"))
    financial_status = (request.GET.get("financial_status") or "").strip().upper()
    due_filter = (request.GET.get("due_filter") or "").strip().upper()
    due_from = _parse_iso_date(request.GET.get("due_from"))
    due_to = _parse_iso_date(request.GET.get("due_to"))

    qs = base_qs
    if client_id:
        qs = qs.filter(project__client_id=client_id)
    if project_id:
        qs = qs.filter(project_id=project_id)

    if financial_status == "UNPAID":
        qs = qs.filter(
            financial_status__in=[
                FinancialStatus.OPEN,
                FinancialStatus.PARTIALLY_PAID,
                FinancialStatus.OVERDUE,
            ]
        )
    elif financial_status in FinancialStatus.values:
        qs = qs.filter(financial_status=financial_status)
    else:
        financial_status = ""

    if due_filter == "OVERDUE":
        qs = qs.filter(financial_status=FinancialStatus.OVERDUE)
    elif due_filter == "DUE_7":
        qs = qs.filter(
            due_date__gte=today,
            due_date__lte=today + timedelta(days=7),
        ).exclude(financial_status=FinancialStatus.PAID)
    elif due_filter == "DUE_30":
        qs = qs.filter(
            due_date__gte=today,
            due_date__lte=today + timedelta(days=30),
        ).exclude(financial_status=FinancialStatus.PAID)
    elif due_filter == "NO_DUE_DATE":
        qs = qs.filter(due_date__isnull=True)
    else:
        due_filter = ""

    if due_from:
        qs = qs.filter(due_date__gte=due_from)
    if due_to:
        qs = qs.filter(due_date__lte=due_to)

    periods = list(
        qs.annotate(
            billed_total=Case(
                When(total_indexed_snapshot__gt=0, then=F("total_indexed_snapshot")),
                default=F("total_total_snapshot"),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
            paid_total=Coalesce(
                Sum("settlements__amount", filter=Q(settlements__status=SettlementStatus.ACTIVE)),
                Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        ).order_by(
            Case(
                When(financial_status=FinancialStatus.OVERDUE, then=Value(0)),
                When(financial_status=FinancialStatus.PARTIALLY_PAID, then=Value(1)),
                When(financial_status=FinancialStatus.OPEN, then=Value(2)),
                default=Value(3),
            ),
            F("due_date").asc(nulls_last=True),
            "project__name",
            "number",
        )
    )

    rows = []
    total_billed = Decimal("0.00")
    total_received = Decimal("0.00")
    total_balance_due = Decimal("0.00")
    total_overdue = Decimal("0.00")
    overdue_count = 0

    for period in periods:
        billed = period.billed_total or Decimal("0.00")
        paid = period.paid_total or Decimal("0.00")
        balance = max(billed - paid, Decimal("0.00"))
        total_billed += billed
        total_received += paid
        total_balance_due += balance
        if period.financial_status == FinancialStatus.OVERDUE:
            total_overdue += balance
            overdue_count += 1

        due_note = ""
        if period.due_date and period.financial_status != FinancialStatus.PAID:
            delta_days = (period.due_date - today).days
            if delta_days < 0:
                due_note = f"{abs(delta_days)} dia(s) em atraso"
            elif delta_days == 0:
                due_note = "Vence hoje"
            else:
                due_note = f"Vence em {delta_days} dia(s)"

        rows.append(
            {
                "period": period,
                "billed": billed,
                "paid": paid,
                "balance": balance,
                "status_label": FINANCIAL_STATUS_LABELS.get(period.financial_status, period.financial_status),
                "due_note": due_note,
            }
        )

    return render(
        request,
        "billing/receivables_list.html",
        {
            "today": today,
            "rows": rows,
            "clients": allowed_clients,
            "projects": allowed_projects,
            "filters": {
                "client": client_id,
                "project": project_id,
                "financial_status": financial_status,
                "due_filter": due_filter,
                "due_from": due_from.isoformat() if due_from else "",
                "due_to": due_to.isoformat() if due_to else "",
            },
            "summary": {
                "count": len(rows),
                "total_billed": total_billed,
                "total_received": total_received,
                "total_balance_due": total_balance_due,
                "total_overdue": total_overdue,
                "overdue_count": overdue_count,
            },
        },
    )
