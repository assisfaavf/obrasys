from datetime import datetime, time
from decimal import Decimal
import re

from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from core.models import Project
from core.permissions import filter_projects_for_user
from stock.models import Material, StockBalance, StockLocation, StockLocationType, StockMovement
from stock.price_history import get_materials_price_summary

NFE_ACCESS_KEY_NOTE_RE = re.compile(r",?\s*chave\s+[0-9]{44}", re.IGNORECASE)


def _format_movement_note_display(note: str) -> str:
    cleaned = NFE_ACCESS_KEY_NOTE_RE.sub("", note or "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def truthy(value) -> bool:
    return str(value or "").lower() in {"1", "true", "on", "yes", "sim"}


def parse_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _parse_positive_int(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def get_stock_by_location_report(filters: dict) -> dict:
    show_zero = truthy(filters.get("show_zero"))
    raw_location = filters.get("stock_location") or ""
    raw_material = filters.get("material") or ""
    location_id = _parse_positive_int(raw_location)
    material_id = _parse_positive_int(raw_material)
    if (raw_location and location_id is None) or (raw_material and material_id is None):
        return {"rows": [], "total_quantity": Decimal("0"), "unit": ""}
    project_id = _parse_positive_int(filters.get("project_id"))
    materials = _filtered_materials(filters)
    sort_mode = (filters.get("sort") or "").strip().lower()
    if sort_mode == "material":
        ordering = ("material__name", "location__location_type", "location__name")
    elif sort_mode == "location":
        ordering = ("location__location_type", "location__name", "material__name")
    else:
        ordering = (
            "material__category",
            "material__subcategory",
            "material__name",
            "location__name",
        )
    balances = (
        StockBalance.objects.select_related("material__unit", "location")
        .filter(material__in=materials)
        .order_by(*ordering)
    )
    if project_id:
        balances = balances.filter(location__project_id=project_id)
    if location_id:
        balances = balances.filter(location_id=location_id)
    if not show_zero:
        balances = balances.filter(quantity__gt=0)

    rows = [_balance_row(balance) for balance in balances]
    if show_zero and location_id:
        rows.extend(_missing_location_zero_rows(materials, location_id, rows))
        rows.sort(key=lambda row: (row["category"], row["subcategory"], row["material_name"]))
    elif show_zero and material_id:
        target_material = materials.filter(id=material_id).first()
        if target_material is not None:
            rows.extend(_missing_material_zero_rows(target_material, location_id, rows))
            rows.sort(key=lambda row: (row["material_name"], row["location_name"]))
    _attach_price_summary(rows, project_id=project_id)

    units = {row["unit"] for row in rows if row.get("unit")}
    return {
        "rows": rows,
        "total_quantity": sum((row["quantity"] for row in rows), Decimal("0")),
        "unit": next(iter(units)) if len(units) == 1 else "",
    }


def get_stock_by_project_report(user, *, project_id="", material_name="", show_zero=False) -> dict:
    allowed_projects = list(
        filter_projects_for_user(
            Project.objects.select_related("client").order_by("name", "pk"),
            user,
        )
    )
    parsed_project_id = _parse_positive_int(project_id)
    if project_id and parsed_project_id is None:
        target_projects = []
    elif parsed_project_id is not None:
        target_projects = [proj for proj in allowed_projects if proj.pk == parsed_project_id]
    else:
        target_projects = allowed_projects

    warehouses_by_project: dict[int, list[StockLocation]] = {proj.pk: [] for proj in target_projects}
    if target_projects:
        for loc in (
            StockLocation.objects.filter(
                location_type=StockLocationType.PROJECT,
                is_active=True,
                project__in=target_projects,
            )
            .order_by("name", "code")
        ):
            warehouses_by_project.setdefault(loc.project_id, []).append(loc)

    sections = []
    total_warehouses = 0
    total_items = 0
    for proj in target_projects:
        proj_warehouses = warehouses_by_project.get(proj.pk, [])
        report = get_stock_by_location_report(
            {
                "project_id": proj.pk,
                "material_name": material_name,
                "show_zero": "1" if show_zero else "",
            }
        )
        rows = report["rows"]
        total_warehouses += len(proj_warehouses)
        total_items += len(rows)
        sections.append(
            {
                "project": proj,
                "warehouses": proj_warehouses,
                "warehouses_count": len(proj_warehouses),
                "items_count": len(rows),
                "total_quantity": report["total_quantity"],
                "rows": rows,
                "project_stock_url": reverse("stock:project_stock", args=[proj.pk]),
                "project_balances_url": reverse("stock:project_stock_balances", args=[proj.pk]),
            }
        )

    return {
        "projects": allowed_projects,
        "selected_project_id": parsed_project_id or "",
        "sections": sections,
        "kpis": {
            "projects_count": len(target_projects),
            "warehouses_count": total_warehouses,
            "items_count": total_items,
        },
    }


def get_stock_by_material_report(filters: dict) -> dict:
    show_zero = truthy(filters.get("show_zero"))
    raw_material = filters.get("material") or ""
    raw_location = filters.get("stock_location") or ""
    material_id = _parse_positive_int(raw_material)
    location_id = _parse_positive_int(raw_location)
    if (raw_material and material_id is None) or (raw_location and location_id is None):
        return {"rows": [], "total_quantity": Decimal("0"), "unit": ""}
    materials = _filtered_materials(filters)
    if material_id:
        materials = materials.filter(id=material_id)

    balances = (
        StockBalance.objects.select_related("material__unit", "location")
        .filter(material__in=materials)
        .order_by("material__name", "location__location_type", "location__name")
    )
    if location_id:
        balances = balances.filter(location_id=location_id)
    if not show_zero:
        balances = balances.filter(quantity__gt=0)

    rows = [_balance_row(balance) for balance in balances]
    if show_zero and material_id:
        target_material = materials.filter(id=material_id).first()
        if target_material is not None:
            rows.extend(_missing_material_zero_rows(target_material, location_id, rows))
            rows.sort(key=lambda row: (row["material_name"], row["location_name"]))
    _attach_price_summary(rows)

    total_quantity = sum((row["quantity"] for row in rows), Decimal("0"))
    return {
        "rows": rows,
        "total_quantity": total_quantity,
        "unit": rows[0]["unit"] if rows else "",
    }


def get_stock_matrix_report(filters: dict) -> dict:
    show_zero = truthy(filters.get("show_zero"))
    raw_location = filters.get("stock_location") or ""
    location_id = _parse_positive_int(raw_location)
    if raw_location and location_id is None:
        return {"locations": [], "rows": []}
    locations = StockLocation.objects.filter(is_active=True).order_by("location_type", "name", "code")
    balances = (
        StockBalance.objects.select_related("material__unit", "location")
        .filter(material__in=_filtered_materials(filters), location__in=locations)
        .order_by("material__category", "material__subcategory", "material__name")
    )
    if location_id:
        balances = balances.filter(location_id=location_id)
        locations = locations.filter(id=location_id)
    if not show_zero:
        balances = balances.filter(quantity__gt=0)

    locations = list(locations)
    rows_by_material = {}
    for balance in balances:
        material = balance.material
        row = rows_by_material.setdefault(
            material.id,
            {
                "material": material,
                "material_name": material.name,
                "unit": material.unit.code,
                "quantities": {location.id: Decimal("0") for location in locations},
                "total": Decimal("0"),
                "material_admin_url": _admin_url("stock_material_change", material.id),
            },
        )
        row["quantities"][balance.location_id] = balance.quantity
        row["total"] += balance.quantity

    rows = list(rows_by_material.values())
    for row in rows:
        row["cells"] = [row["quantities"][location.id] for location in locations]
    return {"locations": locations, "rows": rows}


def _filtered_movements_queryset(filters: dict):
    raw_material = filters.get("material") or ""
    raw_location = filters.get("stock_location") or ""
    raw_user = filters.get("user") or ""
    material_id = _parse_positive_int(raw_material)
    location_id = _parse_positive_int(raw_location)
    user_id = _parse_positive_int(raw_user)
    project_id = _parse_positive_int(filters.get("project_id"))
    if (
        (raw_material and material_id is None)
        or (raw_location and location_id is None)
        or (raw_user and user_id is None)
    ):
        return StockMovement.objects.none(), False

    movements = StockMovement.objects.select_related(
        "material__unit",
        "location",
        "target_location",
        "target_material",
        "created_by",
    ).order_by("-occurred_at", "-id")
    if project_id:
        movements = movements.filter(Q(location__project_id=project_id) | Q(target_location__project_id=project_id))

    if material_id:
        movements = movements.filter(material_id=material_id)
    if location_id:
        movements = movements.filter(Q(location_id=location_id) | Q(target_location_id=location_id))
    if filters.get("movement_type"):
        movements = movements.filter(movement_type=filters["movement_type"])
    if user_id:
        movements = movements.filter(created_by_id=user_id)

    date_from = parse_date(filters.get("date_from"))
    if date_from:
        movements = movements.filter(occurred_at__gte=timezone.make_aware(datetime.combine(date_from, time.min)))
    date_to = parse_date(filters.get("date_to"))
    if date_to:
        movements = movements.filter(occurred_at__lte=timezone.make_aware(datetime.combine(date_to, time.max)))

    return movements, True


def get_stock_movements_report(filters: dict, *, page=None, per_page: int | None = None) -> dict:
    movements, is_valid = _filtered_movements_queryset(filters)
    if not is_valid:
        return {"rows": [], "total_quantity": Decimal("0"), "count": 0, "page_obj": None}

    agg = movements.aggregate(
        total_count=Count("id"),
        total_quantity=Coalesce(Sum("quantity"), Decimal("0")),
    )
    total_count = agg["total_count"] or 0
    total_quantity = agg["total_quantity"] or Decimal("0")

    page_obj = None
    if per_page and per_page > 0:
        paginator = Paginator(movements, per_page)
        page_obj = paginator.get_page(page or 1)
        page_items = page_obj.object_list
    else:
        page_items = movements

    rows = [_movement_row(movement) for movement in page_items]
    return {
        "rows": rows,
        "total_quantity": total_quantity,
        "count": total_count,
        "page_obj": page_obj,
    }


def get_stock_summary_report(filters: dict) -> dict:
    movements, is_valid = _filtered_movements_queryset(filters)
    if is_valid:
        movement_count = movements.count()
        latest_movements = [_movement_row(movement) for movement in movements[:10]]
    else:
        movement_count = 0
        latest_movements = []
    return {
        "total_materials": Material.objects.filter(is_active=True).count(),
        "total_locations": StockLocation.objects.filter(is_active=True).count(),
        "positive_balance_items": StockBalance.objects.filter(quantity__gt=0).count(),
        "movement_count": movement_count,
        "latest_movements": latest_movements,
    }


def _filtered_materials(filters: dict):
    materials = Material.objects.select_related("unit").filter(is_active=True)
    if filters.get("stock_kind") == "supply":
        materials = materials.filter(is_supply=True)
    elif filters.get("stock_kind") == "material":
        materials = materials.filter(is_supply=False)
    raw_material = filters.get("material")
    if raw_material:
        material_id = _parse_positive_int(raw_material)
        if material_id is None:
            return materials.none()
        materials = materials.filter(id=material_id)
    if filters.get("material_name"):
        materials = materials.filter(name__icontains=filters["material_name"])
    if filters.get("category"):
        materials = materials.filter(category__iexact=filters["category"])
    if filters.get("subcategory"):
        materials = materials.filter(subcategory__iexact=filters["subcategory"])
    if filters.get("brand"):
        materials = materials.filter(brand__iexact=filters["brand"])
    return materials.order_by("category", "subcategory", "name", "code")


def _balance_row(balance: StockBalance) -> dict:
    material = balance.material
    location = balance.location
    return {
        "balance": balance,
        "material": material,
        "location": location,
        "material_name": material.name,
        "material_code": material.code,
        "category": material.category,
        "subcategory": material.subcategory,
        "brand": material.brand,
        "unit": material.unit.code,
        "location_name": location.name,
        "quantity": balance.quantity,
        "material_admin_url": _admin_url("stock_material_change", material.id),
        "location_admin_url": _admin_url("stock_stocklocation_change", location.id),
        "balance_admin_url": _admin_url("stock_stockbalance_change", balance.id),
    }


def _movement_row(movement: StockMovement) -> dict:
    return {
        "movement": movement,
        "occurred_at": movement.occurred_at,
        "movement_type": movement.get_movement_type_display(),
        "movement_type_code": movement.movement_type,
        "material": movement.material,
        "material_name": movement.material.name,
        "unit": movement.material.unit.code,
        "location": movement.location,
        "target_location": movement.target_location,
        "quantity": movement.quantity,
        "balance_after": movement.balance_after,
        "created_by": movement.created_by,
        "note": movement.note,
        "note_display": _format_movement_note_display(movement.note),
        "movement_admin_url": _admin_url("stock_stockmovement_change", movement.id),
        "material_admin_url": _admin_url("stock_material_change", movement.material_id),
        "location_admin_url": _admin_url("stock_stocklocation_change", movement.location_id),
        "target_location_admin_url": _admin_url("stock_stocklocation_change", movement.target_location_id)
        if movement.target_location_id
        else "",
    }


def _missing_location_zero_rows(materials, location_id, existing_rows: list[dict]) -> list[dict]:
    location = StockLocation.objects.filter(id=location_id).first()
    if location is None:
        return []
    existing_material_ids = {row["material"].id for row in existing_rows}
    return [_zero_balance_row(material, location) for material in materials.exclude(id__in=existing_material_ids)]


def _missing_material_zero_rows(material, location_id, existing_rows: list[dict]) -> list[dict]:
    existing_location_ids = {row["location"].id for row in existing_rows}
    locations = StockLocation.objects.filter(is_active=True).exclude(id__in=existing_location_ids)
    if location_id:
        locations = locations.filter(id=location_id)
    return [_zero_balance_row(material, location) for location in locations.order_by("location_type", "name")]


def _zero_balance_row(material: Material, location: StockLocation) -> dict:
    return {
        "balance": None,
        "material": material,
        "location": location,
        "material_name": material.name,
        "material_code": material.code,
        "category": material.category,
        "subcategory": material.subcategory,
        "brand": material.brand,
        "unit": material.unit.code,
        "location_name": location.name,
        "quantity": Decimal("0.000"),
        "material_admin_url": _admin_url("stock_material_change", material.id),
        "location_admin_url": _admin_url("stock_stocklocation_change", location.id),
        "balance_admin_url": "",
    }


def _attach_price_summary(rows: list[dict], *, project_id: int | None = None) -> None:
    if not rows:
        return
    material_ids = list({row["material"].pk for row in rows if row.get("material") is not None})
    summary_by_material = get_materials_price_summary(material_ids)
    for row in rows:
        material = row.get("material")
        mat_id = material.pk if material is not None else None
        price_info = summary_by_material.get(mat_id) if mat_id is not None else None
        row["price_summary"] = price_info
        row["current_price"] = price_info["current_price"] if price_info else None
        row["current_price_formatted"] = price_info["current_formatted"] if price_info else "-"
        row["price_delta_formatted"] = price_info["delta_formatted"] if price_info else "-"
        row["price_direction"] = price_info["direction"] if price_info else None
        row["price_purchases_count"] = price_info["purchases_count"] if price_info else 0
        if mat_id is not None:
            row["price_history_url"] = (
                reverse("stock:project_material_price_history", args=[project_id, mat_id])
                if project_id
                else reverse("stock:report_material_price_history", args=[mat_id])
            )
        else:
            row["price_history_url"] = ""


def _admin_url(name: str, object_id) -> str:
    if not object_id:
        return ""
    return reverse(f"admin:{name}", args=[object_id])
