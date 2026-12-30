from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from core.permissions import ensure_project_access, rbac_required
from stock.models import Material, StockLocation, StockMovementType
from stock.price_history import get_material_price_history, get_price_history_overview
from stock.stock_reports import (
    get_stock_by_location_report,
    get_stock_by_project_report,
    get_stock_matrix_report,
    get_stock_movements_report,
    get_stock_summary_report,
    truthy,
)


@rbac_required("stock.view_stockbalance")
def stock_reports_home_view(request):
    context = {
        "summary": get_stock_summary_report(_filters(request)),
    }
    return render(request, "stock/reports/home.html", context)


@rbac_required("stock.view_stockbalance")
def stock_by_project_report_view(request):
    project_id = (request.GET.get("project") or "").strip()
    material_name = (request.GET.get("material_name") or "").strip()
    show_zero = truthy(request.GET.get("show_zero"))
    report = get_stock_by_project_report(
        request.user,
        project_id=project_id,
        material_name=material_name,
        show_zero=show_zero,
    )
    return render(
        request,
        "stock/reports/by_project.html",
        {
            "report": report,
            "material_name": material_name,
            "show_zero": show_zero,
            "has_filters": bool(project_id or material_name or show_zero),
        },
    )


@rbac_required("stock.view_stockbalance")
def stock_by_location_report_view(request):
    filters = _filters(request)
    context = {
        "filters": filters,
        "report": get_stock_by_location_report(filters),
        **_filter_options(),
    }
    return render(request, "stock/reports/by_location.html", context)


@rbac_required("stock.view_stockbalance")
def stock_by_material_report_view(request):
    params = request.GET.copy()
    if "sort" not in params:
        params["sort"] = "material"
    query = params.urlencode()
    target = reverse("stock:report_by_location")
    return redirect(f"{target}?{query}" if query else target)


@rbac_required("stock.view_stockbalance")
def stock_matrix_report_view(request):
    filters = _filters(request)
    context = {
        "filters": filters,
        "report": get_stock_matrix_report(filters),
        **_filter_options(),
    }
    return render(request, "stock/reports/matrix.html", context)


MOVEMENTS_PER_PAGE = 100


@rbac_required("stock.view_stockmovement")
def stock_movements_report_view(request):
    filters = _filters(request)
    query_params = request.GET.copy()
    query_params.pop("page", None)
    context = {
        "filters": filters,
        "report": get_stock_movements_report(
            filters,
            page=request.GET.get("page"),
            per_page=MOVEMENTS_PER_PAGE,
        ),
        "pagination_query": query_params.urlencode(),
        **_filter_options(include_users=True),
    }
    return render(request, "stock/reports/movements.html", context)


@rbac_required("stock.view_stockbalance")
def stock_price_history_report_view(request):
    material_name = (request.GET.get("material_name") or "").strip()
    supplier = (request.GET.get("supplier") or "").strip()
    overview = get_price_history_overview(
        project=None,
        user=request.user,
        material_name=material_name,
        supplier=supplier,
    )
    return render(
        request,
        "stock/price_history/index.html",
        {
            "project": None,
            "overview": overview,
            "material_name": material_name,
            "supplier": supplier,
            "has_filters": bool(material_name or supplier),
            "clear_url_name": "stock:report_price_history",
            "back_url_name": "stock:reports_home",
        },
    )


@rbac_required("stock.view_stockbalance")
def stock_material_price_history_report_view(request, material_id):
    material = get_object_or_404(Material.objects.select_related("unit", "project"), pk=material_id)
    if material.project_id:
        ensure_project_access(request.user, material.project_id)
    history = get_material_price_history(material, project_id=None)
    return render(
        request,
        "stock/price_history/detail.html",
        {
            "project": None,
            "material": material,
            "history": history,
        },
    )


def _filters(request) -> dict:
    return {
        "stock_location": request.GET.get("stock_location", ""),
        "material": request.GET.get("material", ""),
        "category": request.GET.get("category", ""),
        "subcategory": request.GET.get("subcategory", ""),
        "brand": request.GET.get("brand", ""),
        "movement_type": request.GET.get("movement_type", ""),
        "date_from": request.GET.get("date_from", ""),
        "date_to": request.GET.get("date_to", ""),
        "user": request.GET.get("user", ""),
        "show_zero": request.GET.get("show_zero", ""),
        "sort": request.GET.get("sort", ""),
    }


def _filter_options(*, include_users: bool = False) -> dict:
    materials = Material.objects.filter(is_active=True).order_by("name", "code")
    options = {
        "materials": materials,
        "locations": StockLocation.objects.filter(is_active=True).order_by("location_type", "name", "code"),
        "categories": _distinct_material_values("category"),
        "subcategories": _distinct_material_values("subcategory"),
        "brands": _distinct_material_values("brand"),
        "movement_types": StockMovementType.choices,
    }
    if include_users:
        options["users"] = get_user_model().objects.filter(stock_movements__isnull=False).distinct().order_by("username")
    return options


def _distinct_material_values(field_name: str) -> list[str]:
    return list(
        Material.objects.filter(is_active=True)
        .exclude(**{field_name: ""})
        .order_by(field_name)
        .values_list(field_name, flat=True)
        .distinct()
    )
