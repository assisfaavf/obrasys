from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Q
from django.urls import reverse

from core.permissions import filter_projects_for_user
from stock.models import Material, StockReceiptItem

PRICE_PRECISION = Decimal("0.0001")
PCT_PRECISION = Decimal("0.01")


def format_money_br(value: Decimal | None) -> str:
    if value is None:
        return "-"
    quantized = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    formatted = f"{quantized:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"R$ {formatted}"


def format_delta_pct(current: Decimal | None, previous: Decimal | None) -> tuple[Decimal | None, str, str | None]:
    if current is None or previous is None or previous <= 0:
        return None, "-", None
    delta = (((current - previous) / previous) * Decimal("100")).quantize(
        PCT_PRECISION, rounding=ROUND_HALF_UP,
    )
    sign = "+" if delta > 0 else ""
    formatted = f"{sign}{str(delta).replace('.', ',')}%"
    direction = "up" if delta > 0 else ("down" if delta < 0 else "equal")
    return delta, formatted, direction


def _compute_stock_unit_price(original_qty: Decimal, original_unit_price: Decimal, confirmed_qty: Decimal) -> Decimal:
    return ((original_qty * original_unit_price) / confirmed_qty).quantize(
        PRICE_PRECISION, rounding=ROUND_HALF_UP,
    )


def _base_priced_items_queryset():
    return StockReceiptItem.objects.filter(
        material_id__isnull=False,
        receipt__confirmed_at__isnull=False,
        original_unit_price__isnull=False,
        original_unit_price__gt=0,
        original_quantity__gt=0,
        confirmed_quantity__gt=0,
    )


def get_materials_price_summary(materials) -> dict[int, dict]:
    """Calcula preço atual, preço anterior e variação % por material em 1 única query."""
    material_ids = [mat.pk if hasattr(mat, "pk") else int(mat) for mat in materials if mat]
    if not material_ids:
        return {}

    rows = (
        _base_priced_items_queryset()
        .filter(material_id__in=material_ids)
        .order_by("-receipt__received_on", "-receipt__confirmed_at", "-id")
        .values(
            "material_id",
            "original_quantity",
            "original_unit_price",
            "confirmed_quantity",
            "confirmed_unit",
            "material__unit__code",
            "receipt_id",
            "receipt__invoice_number",
            "receipt__received_on",
            "receipt__source",
        )
    )

    by_material: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        stock_price = _compute_stock_unit_price(
            row["original_quantity"],
            row["original_unit_price"],
            row["confirmed_quantity"],
        )
        if stock_price <= 0:
            continue
        by_material[row["material_id"]].append(
            {
                "price": stock_price,
                "unit_code": row["confirmed_unit"] or row["material__unit__code"] or "",
                "received_on": row["receipt__received_on"],
                "supplier": row["receipt__source"] or "",
                "invoice_number": row["receipt__invoice_number"] or "",
                "receipt_id": row["receipt_id"],
            }
        )

    summary: dict[int, dict] = {}
    for mat_id, entries in by_material.items():
        latest = entries[0]
        previous = entries[1] if len(entries) > 1 else None
        prices = [entry["price"] for entry in entries]
        delta_pct, delta_formatted, direction = format_delta_pct(
            latest["price"],
            previous["price"] if previous else None,
        )
        min_price = min(prices)
        max_price = max(prices)
        summary[mat_id] = {
            "current_price": latest["price"],
            "current_formatted": format_money_br(latest["price"]),
            "current_unit_code": latest["unit_code"],
            "current_received_on": latest["received_on"],
            "current_supplier": latest["supplier"],
            "current_invoice_number": latest["invoice_number"],
            "current_receipt_id": latest["receipt_id"],
            "previous_price": previous["price"] if previous else None,
            "previous_formatted": format_money_br(previous["price"]) if previous else "-",
            "delta_pct": delta_pct,
            "delta_formatted": delta_formatted,
            "direction": direction,
            "min_price": min_price,
            "min_formatted": format_money_br(min_price),
            "max_price": max_price,
            "max_formatted": format_money_br(max_price),
            "purchases_count": len(entries),
        }
    return summary


def get_material_price_history(material: Material, *, project_id: int | None = None) -> dict:
    """Retorna histórico completo de preços de um material com datas, fornecedores e variações."""
    items = list(
        _base_priced_items_queryset()
        .filter(material=material)
        .select_related("receipt", "material__unit")
        .defer("receipt__original_xml")
        .order_by("receipt__received_on", "receipt__confirmed_at", "id")
    )

    entries: list[dict] = []
    previous_price: Decimal | None = None
    prices: list[Decimal] = []
    suppliers: set[str] = set()

    for item in items:
        stock_price = _compute_stock_unit_price(
            item.original_quantity,
            item.original_unit_price,
            item.confirmed_quantity,
        )
        if stock_price <= 0:
            continue
        delta_pct, delta_formatted, direction = format_delta_pct(stock_price, previous_price)
        review_url = (
            reverse("stock:project_receipt_review", args=[project_id, item.receipt_id])
            if project_id
            else reverse("stock:receipt_review", args=[item.receipt_id])
        )
        supplier_name = (item.receipt.source or "").strip() or "-"
        if supplier_name != "-":
            suppliers.add(supplier_name)
        entries.append(
            {
                "item_id": item.pk,
                "receipt_id": item.receipt_id,
                "review_url": review_url,
                "received_on": item.receipt.received_on,
                "issued_on": item.receipt.issued_on,
                "supplier": supplier_name,
                "supplier_document": item.receipt.supplier_document or "",
                "invoice_number": item.receipt.invoice_number or "",
                "original_quantity": item.original_quantity,
                "original_unit": item.original_unit,
                "original_unit_price": item.original_unit_price,
                "original_unit_price_formatted": format_money_br(item.original_unit_price),
                "confirmed_quantity": item.confirmed_quantity,
                "confirmed_unit": item.confirmed_unit or material.unit.code,
                "stock_unit_price": stock_price,
                "stock_unit_price_formatted": format_money_br(stock_price),
                "delta_pct": delta_pct,
                "delta_formatted": delta_formatted,
                "direction": direction,
            }
        )
        prices.append(stock_price)
        previous_price = stock_price

    # Mais recente primeiro para exibição
    entries.reverse()

    if not entries:
        return {
            "material": material,
            "entries": [],
            "purchases_count": 0,
            "suppliers_count": 0,
            "current_formatted": "-",
            "previous_formatted": "-",
            "delta_formatted": "-",
            "direction": None,
            "overall_delta_formatted": "-",
            "overall_direction": None,
            "min_formatted": "-",
            "max_formatted": "-",
            "avg_formatted": "-",
        }

    latest = entries[0]
    previous_entry = entries[1] if len(entries) > 1 else None
    oldest = entries[-1]
    _, overall_delta_formatted, overall_direction = format_delta_pct(
        latest["stock_unit_price"],
        oldest["stock_unit_price"] if len(entries) > 1 else None,
    )
    avg_price = (sum(prices, Decimal("0")) / Decimal(len(prices))).quantize(
        PRICE_PRECISION, rounding=ROUND_HALF_UP,
    )
    return {
        "material": material,
        "entries": entries,
        "purchases_count": len(entries),
        "suppliers_count": len(suppliers),
        "current_price": latest["stock_unit_price"],
        "current_formatted": latest["stock_unit_price_formatted"],
        "previous_formatted": previous_entry["stock_unit_price_formatted"] if previous_entry else "-",
        "delta_formatted": latest["delta_formatted"],
        "direction": latest["direction"],
        "overall_delta_formatted": overall_delta_formatted,
        "overall_direction": overall_direction,
        "min_formatted": format_money_br(min(prices)),
        "max_formatted": format_money_br(max(prices)),
        "avg_formatted": format_money_br(avg_price),
    }


def get_price_history_overview(
    *,
    project=None,
    user=None,
    material_name: str = "",
    supplier: str = "",
) -> dict:
    """Visão consolidada da aba Histórico de Preços (por obra ou global), sem N+1."""
    materials_qs = Material.objects.select_related("unit", "project").filter(is_active=True)
    if project is not None:
        materials_qs = materials_qs.filter(project=project)
    elif user is not None and not user.is_superuser:
        allowed_materials = filter_projects_for_user(
            materials_qs.filter(project__isnull=False), user, "project_id",
        )
        materials_qs = materials_qs.filter(Q(project__isnull=True) | Q(pk__in=allowed_materials.values("pk")))

    if material_name:
        materials_qs = materials_qs.filter(
            Q(name__icontains=material_name) | Q(code__icontains=material_name) | Q(brand__icontains=material_name)
        )

    material_ids = list(materials_qs.values_list("pk", flat=True))
    items_qs = (
        _base_priced_items_queryset()
        .filter(material_id__in=material_ids)
        .select_related("material__unit", "material__project", "receipt")
        .defer("receipt__original_xml")
        .order_by("material_id", "receipt__received_on", "receipt__confirmed_at", "id")
    )
    if supplier:
        items_qs = items_qs.filter(receipt__source__icontains=supplier)

    all_suppliers = list(
        _base_priced_items_queryset()
        .filter(material_id__in=material_ids)
        .exclude(receipt__source="")
        .values_list("receipt__source", flat=True)
        .distinct()
        .order_by("receipt__source")
    )

    items = list(items_qs)
    entries_by_material: dict[int, list[dict]] = defaultdict(list)
    material_objects: dict[int, Material] = {}

    for item in items:
        mat = item.material
        material_objects[mat.pk] = mat
        stock_price = _compute_stock_unit_price(
            item.original_quantity,
            item.original_unit_price,
            item.confirmed_quantity,
        )
        if stock_price <= 0:
            continue
        prev_entries = entries_by_material[mat.pk]
        prev_price = prev_entries[-1]["stock_unit_price"] if prev_entries else None
        delta_pct, delta_formatted, direction = format_delta_pct(stock_price, prev_price)
        review_url = (
            reverse("stock:project_receipt_review", args=[project.pk, item.receipt_id])
            if project is not None
            else reverse("stock:receipt_review", args=[item.receipt_id])
        )
        prev_entries.append(
            {
                "material": mat,
                "receipt_id": item.receipt_id,
                "review_url": review_url,
                "received_on": item.receipt.received_on,
                "supplier": (item.receipt.source or "").strip() or "-",
                "invoice_number": item.receipt.invoice_number or "",
                "original_quantity": item.original_quantity,
                "original_unit": item.original_unit,
                "original_unit_price_formatted": format_money_br(item.original_unit_price),
                "confirmed_quantity": item.confirmed_quantity,
                "confirmed_unit": item.confirmed_unit or mat.unit.code,
                "stock_unit_price": stock_price,
                "stock_unit_price_formatted": format_money_br(stock_price),
                "delta_pct": delta_pct,
                "delta_formatted": delta_formatted,
                "direction": direction,
            }
        )

    summary_rows: list[dict] = []
    recent_entries: list[dict] = []
    increases = 0
    decreases = 0

    for mat_id, mat_entries in entries_by_material.items():
        mat = material_objects[mat_id]
        latest = mat_entries[-1]
        previous = mat_entries[-2] if len(mat_entries) > 1 else None
        prices = [e["stock_unit_price"] for e in mat_entries]
        if latest["direction"] == "up":
            increases += 1
        elif latest["direction"] == "down":
            decreases += 1
        history_url = (
            reverse("stock:project_material_price_history", args=[project.pk, mat.pk])
            if project is not None
            else reverse("stock:report_material_price_history", args=[mat.pk])
        )
        summary_rows.append(
            {
                "material": mat,
                "material_name": mat.name,
                "material_code": mat.code,
                "unit": mat.unit.code,
                "current_formatted": latest["stock_unit_price_formatted"],
                "previous_formatted": previous["stock_unit_price_formatted"] if previous else "-",
                "delta_formatted": latest["delta_formatted"],
                "direction": latest["direction"],
                "min_formatted": format_money_br(min(prices)),
                "max_formatted": format_money_br(max(prices)),
                "current_supplier": latest["supplier"],
                "current_received_on": latest["received_on"],
                "current_invoice_number": latest["invoice_number"],
                "purchases_count": len(mat_entries),
                "history_url": history_url,
            }
        )
        recent_entries.extend(mat_entries)

    summary_rows.sort(key=lambda r: (r["material_name"].casefold(), r["material_code"]))
    recent_entries.sort(key=lambda e: (e["received_on"], e["receipt_id"]), reverse=True)

    return {
        "summary_rows": summary_rows,
        "recent_entries": recent_entries[:100],
        "suppliers": all_suppliers,
        "kpis": {
            "materials_with_price": len(summary_rows),
            "total_purchases": len(recent_entries),
            "increases_count": increases,
            "decreases_count": decreases,
        },
    }
