from datetime import date

from django.db.models import Count, IntegerField, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response

from billing.models import MeasurementLine, MeasurementPeriod, MeasurementSettlement
from catalog.models import BudgetItem
from core.models import Project, ProjectLocation, ProjectStage
from rdo.models import (
    DailyWorkActivityEntry,
    DailyWorkLog,
    DailyWorkMaterialEntry,
    DailyWorkOccurrence,
    DailyWorkTeamEntry,
)

from api.serializers import (
    BudgetItemSerializer,
    DailyWorkLogSerializer,
    MeasurementPeriodSerializer,
    MeasurementPeriodTotalsSerializer,
    ProjectSerializer,
    ProjectStageSerializer,
)

TRUTHY_VALUES = {"1", "true", "yes", "sim"}
FALSY_VALUES = {"0", "false", "no", "nao"}


def _parse_int_query_param(request, name: str) -> int | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise DRFValidationError({name: "Informe um identificador numerico valido."}) from exc
    if value <= 0:
        raise DRFValidationError({name: "Informe um identificador positivo."})
    return value


def _parse_bool_query_param(request, name: str) -> bool | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    normalized = raw.strip().lower()
    if normalized in TRUTHY_VALUES:
        return True
    if normalized in FALSY_VALUES:
        return False
    raise DRFValidationError({name: "Informe um valor booleano valido (true/false)."})


def _parse_date_query_param(request, name: str) -> date | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise DRFValidationError({name: "Informe uma data valida no formato YYYY-MM-DD."}) from exc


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


class ProjectViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ProjectSerializer

    def get_queryset(self):
        return (
            Project.objects.select_related("client", "location_template")
            .annotate(
                locations_count=_subquery_count(ProjectLocation, "project_id"),
                budget_items_count=_subquery_count(BudgetItem, "project_id"),
                measurement_periods_count=_subquery_count(MeasurementPeriod, "project_id"),
                daily_work_logs_count=_subquery_count(DailyWorkLog, "project_id"),
            )
            .order_by("name", "id")
        )


class BudgetItemViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BudgetItemSerializer

    def get_queryset(self):
        queryset = BudgetItem.objects.select_related("project", "unit", "discipline").order_by(
            "project_id",
            "eap_code",
            "id",
        )
        project_id = _parse_int_query_param(self.request, "project")
        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)

        is_active = _parse_bool_query_param(self.request, "is_active")
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active)
        return queryset


class ProjectStageViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ProjectStageSerializer

    def get_queryset(self):
        queryset = ProjectStage.objects.select_related("project").order_by("project_id", "order_index", "code", "id")
        project_id = _parse_int_query_param(self.request, "project")
        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)

        is_active = _parse_bool_query_param(self.request, "is_active")
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active)
        return queryset


class MeasurementPeriodViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = MeasurementPeriodSerializer

    def get_queryset(self):
        queryset = (
            MeasurementPeriod.objects.select_related("project", "project__client")
            .annotate(
                lines_count=_subquery_count(MeasurementLine, "period_id"),
                settlements_count=_subquery_count(MeasurementSettlement, "period_id"),
            )
            .order_by("project_id", "number", "id")
        )
        project_id = _parse_int_query_param(self.request, "project")
        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)

        workflow_status = self.request.query_params.get("workflow_status")
        if workflow_status:
            queryset = queryset.filter(workflow_status=workflow_status)
        return queryset

    @action(detail=True, methods=["get"])
    def totals(self, request, pk=None):
        period = self.get_object()
        serializer = MeasurementPeriodTotalsSerializer(period, context=self.get_serializer_context())
        return Response(serializer.data)


class DailyWorkLogViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = DailyWorkLogSerializer

    def get_queryset(self):
        queryset = (
            DailyWorkLog.objects.select_related("project", "project__client", "created_by")
            .annotate(
                team_entries_count=_subquery_count(DailyWorkTeamEntry, "daily_log_id"),
                activity_entries_count=_subquery_count(DailyWorkActivityEntry, "daily_log_id"),
                occurrences_count=_subquery_count(DailyWorkOccurrence, "daily_log_id"),
                material_entries_count=_subquery_count(DailyWorkMaterialEntry, "daily_log_id"),
            )
            .order_by("-log_date", "-id")
        )
        project_id = _parse_int_query_param(self.request, "project")
        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)

        log_date = _parse_date_query_param(self.request, "log_date")
        if log_date is not None:
            queryset = queryset.filter(log_date=log_date)
        return queryset
