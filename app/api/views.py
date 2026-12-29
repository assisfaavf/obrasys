from datetime import date

from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from billing.models import MeasurementLine, MeasurementPeriod, MeasurementSettlement
from catalog.models import BudgetItem
from core.models import Project, ProjectLocation, ProjectStage
from core.permissions import ensure_project_access, filter_projects_for_user, user_allowed_project_ids
from rdo.models import (
    DailyWorkActivityEntry,
    DailyWorkLog,
    DailyWorkMaterialEntry,
    DailyWorkOccurrence,
    DailyWorkTeamEntry,
)
from stock.models import Material, StockLocation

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


class HasRBACViewPermission(permissions.BasePermission):
    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated and user.is_staff):
            return False
        required_perm = getattr(view, "required_view_permission", None)
        if not required_perm:
            return True
        return user.has_perm(required_perm)


class ProjectViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ProjectSerializer
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "core.view_project"

    def get_queryset(self):
        return filter_projects_for_user(
            Project.objects.select_related("client", "location_template")
            .annotate(
                locations_count=_subquery_count(ProjectLocation, "project_id"),
                budget_items_count=_subquery_count(BudgetItem, "project_id"),
                measurement_periods_count=_subquery_count(MeasurementPeriod, "project_id"),
                daily_work_logs_count=_subquery_count(DailyWorkLog, "project_id"),
            )
            .order_by("name", "id"),
            self.request.user,
        )


class BudgetItemViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BudgetItemSerializer
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "catalog.view_budgetitem"

    def get_queryset(self):
        queryset = filter_projects_for_user(
            BudgetItem.objects.select_related("project", "unit", "discipline").order_by(
                "project_id",
                "eap_code",
                "id",
            ),
            self.request.user,
            "project_id",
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
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "core.view_projectstage"

    def get_queryset(self):
        queryset = filter_projects_for_user(
            ProjectStage.objects.select_related("project").order_by("project_id", "order_index", "code", "id"),
            self.request.user,
            "project_id",
        )
        project_id = _parse_int_query_param(self.request, "project")
        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)

        is_active = _parse_bool_query_param(self.request, "is_active")
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active)
        return queryset


class MeasurementPeriodViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = MeasurementPeriodSerializer
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "billing.view_measurementperiod"

    def get_queryset(self):
        queryset = filter_projects_for_user(
            MeasurementPeriod.objects.select_related("project", "project__client")
            .annotate(
                lines_count=_subquery_count(MeasurementLine, "period_id"),
                settlements_count=_subquery_count(MeasurementSettlement, "period_id"),
            )
            .order_by("project_id", "number", "id"),
            self.request.user,
            "project_id",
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
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "rdo.view_dailyworklog"

    def get_queryset(self):
        queryset = filter_projects_for_user(
            DailyWorkLog.objects.select_related("project", "project__client", "created_by")
            .annotate(
                team_entries_count=_subquery_count(DailyWorkTeamEntry, "daily_log_id"),
                activity_entries_count=_subquery_count(DailyWorkActivityEntry, "daily_log_id"),
                occurrences_count=_subquery_count(DailyWorkOccurrence, "daily_log_id"),
                material_entries_count=_subquery_count(DailyWorkMaterialEntry, "daily_log_id"),
            )
            .order_by("-log_date", "-id"),
            self.request.user,
            "project_id",
        )
        project_id = _parse_int_query_param(self.request, "project")
        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)

        log_date = _parse_date_query_param(self.request, "log_date")
        if log_date is not None:
            queryset = queryset.filter(log_date=log_date)
        return queryset


DEFAULT_SEARCH_PAGE_SIZE = 25
MAX_SEARCH_PAGE_SIZE = 50


def _parse_search_pagination(request) -> tuple[int, int]:
    page = _parse_int_query_param(request, "page") or 1
    page_size = _parse_int_query_param(request, "page_size") or DEFAULT_SEARCH_PAGE_SIZE
    page_size = min(page_size, MAX_SEARCH_PAGE_SIZE)
    return page, page_size


def _search_tokens(raw_query: str | None) -> list[str]:
    return [token for token in (raw_query or "").strip().split() if token]


class BudgetItemSearchAPIView(APIView):
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "catalog.view_budgetitem"

    def get(self, request):
        page, page_size = _parse_search_pagination(request)
        project_id = _parse_int_query_param(request, "project")
        discipline_id = _parse_int_query_param(request, "discipline")
        is_supply = _parse_bool_query_param(request, "is_supply")
        is_active = _parse_bool_query_param(request, "is_active")
        if is_active is None:
            is_active = True

        if project_id is not None:
            ensure_project_access(request.user, project_id)

        queryset = filter_projects_for_user(
            BudgetItem.objects.select_related("unit", "discipline").only(
                "id",
                "project_id",
                "eap_code",
                "description",
                "is_supply",
                "is_active",
                "unit__code",
                "discipline__name",
            ),
            request.user,
            "project_id",
        )
        queryset = queryset.filter(is_active=is_active)

        if project_id is not None:
            queryset = queryset.filter(project_id=project_id)
        if discipline_id is not None:
            queryset = queryset.filter(discipline_id=discipline_id)
        if is_supply is not None:
            queryset = queryset.filter(is_supply=is_supply)
            if is_supply:
                queryset = queryset.filter(discipline__isnull=False)

        for token in _search_tokens(request.query_params.get("q")):
            queryset = queryset.filter(
                Q(eap_code__icontains=token)
                | Q(description__icontains=token)
                | Q(discipline__name__icontains=token)
                | Q(unit__code__icontains=token)
            )

        offset = (page - 1) * page_size
        rows = list(queryset.order_by("eap_code", "id")[offset : offset + page_size + 1])
        has_more = len(rows) > page_size
        rows = rows[:page_size]

        results = []
        for item in rows:
            unit_code = item.unit.code if item.unit_id else ""
            discipline_name = item.discipline.name if item.discipline_id else ""
            base_label = f"{item.eap_code} - {item.description} ({unit_code})" if unit_code else f"{item.eap_code} - {item.description}"
            label = f"{discipline_name} · {base_label}" if (item.is_supply and discipline_name) else base_label
            results.append(
                {
                    "id": item.id,
                    "code": item.eap_code,
                    "description": item.description,
                    "unit_code": unit_code,
                    "discipline_name": discipline_name,
                    "is_supply": item.is_supply,
                    "label": label,
                }
            )

        return Response(
            {
                "results": results,
                "page": page,
                "page_size": page_size,
                "has_more": has_more,
            }
        )


class MaterialSearchAPIView(APIView):
    permission_classes = [HasRBACViewPermission]
    required_view_permission = "stock.view_material"

    def get(self, request):
        page, page_size = _parse_search_pagination(request)
        location_id = _parse_int_query_param(request, "location")
        project_id = _parse_int_query_param(request, "project")
        is_supply = _parse_bool_query_param(request, "is_supply")
        is_active = _parse_bool_query_param(request, "is_active")
        if is_active is None:
            is_active = True

        queryset = Material.objects.select_related("unit").filter(is_active=is_active)

        if location_id is not None:
            location = (
                StockLocation.objects.filter(pk=location_id, is_active=True)
                .only("id", "project_id")
                .first()
            )
            if location is None:
                return Response(
                    {
                        "results": [],
                        "page": page,
                        "page_size": page_size,
                        "has_more": False,
                    }
                )
            if location.project_id is not None:
                ensure_project_access(request.user, location.project_id)
                queryset = queryset.filter(project_id=location.project_id)
            else:
                queryset = queryset.filter(project_id__isnull=True)
        elif project_id is not None:
            ensure_project_access(request.user, project_id)
            queryset = queryset.filter(project_id=project_id)
        else:
            allowed_ids = user_allowed_project_ids(request.user)
            if allowed_ids is not None:
                queryset = queryset.filter(Q(project_id__isnull=True) | Q(project_id__in=allowed_ids))

        if is_supply is not None:
            queryset = queryset.filter(is_supply=is_supply)

        tokens = _search_tokens(request.query_params.get("q"))
        if tokens:
            for token in tokens:
                queryset = queryset.filter(
                    Q(code__icontains=token)
                    | Q(name__icontains=token)
                    | Q(brand__icontains=token)
                    | Q(category__icontains=token)
                    | Q(item_type__icontains=token)
                    | Q(aliases__alias__icontains=token)
                    | Q(eap_references__eap_code__icontains=token)
                )
            queryset = queryset.distinct()

        offset = (page - 1) * page_size
        rows = list(queryset.order_by("name", "id")[offset : offset + page_size + 1])
        has_more = len(rows) > page_size
        rows = rows[:page_size]

        results = []
        for material in rows:
            unit_code = material.unit.code if material.unit_id else ""
            details = " · ".join(
                filter(None, [unit_code, material.item_type, material.category, material.brand])
            )
            label = f"{material.code} - {material.name} ({details})" if details else f"{material.code} - {material.name}"
            results.append(
                {
                    "id": material.id,
                    "code": material.code,
                    "name": material.name,
                    "brand": material.brand,
                    "category": material.category,
                    "item_type": material.item_type,
                    "unit_id": material.unit_id,
                    "unit_code": unit_code,
                    "is_supply": material.is_supply,
                    "label": label,
                }
            )

        return Response(
            {
                "results": results,
                "page": page,
                "page_size": page_size,
                "has_more": has_more,
            }
        )
