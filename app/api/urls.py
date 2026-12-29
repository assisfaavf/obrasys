from django.urls import include, path
from rest_framework.routers import DefaultRouter

from api.views import (
    BudgetItemSearchAPIView,
    BudgetItemViewSet,
    DailyWorkLogViewSet,
    MaterialSearchAPIView,
    MeasurementPeriodViewSet,
    ProjectStageViewSet,
    ProjectViewSet,
)

app_name = "api"

router = DefaultRouter()
router.register("projects", ProjectViewSet, basename="project")
router.register("project-stages", ProjectStageViewSet, basename="projectstage")
router.register("budget-items", BudgetItemViewSet, basename="budgetitem")
router.register("measurement-periods", MeasurementPeriodViewSet, basename="measurementperiod")
router.register("daily-work-logs", DailyWorkLogViewSet, basename="dailyworklog")

urlpatterns = [
    path("search/budget-items/", BudgetItemSearchAPIView.as_view(), name="search-budget-items"),
    path("search/materials/", MaterialSearchAPIView.as_view(), name="search-materials"),
    path("", include(router.urls)),
]
