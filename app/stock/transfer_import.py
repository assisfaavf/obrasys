from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from stock.models import (
    Material,
    MaterialAlias,
    StockBalance,
    StockMovementType,
    StockTransferImport,
    StockTransferImportItem,
    StockTransferImportItemStatus,
    StockTransferImportStatus,
)
from stock.purchase_import import normalize_description
from stock.services import register_stock_movement
from stock.spreadsheet_utils import parse_spreadsheet_decimal, read_csv_dict_rows, read_xlsx_dict_rows

QTY_Q = Decimal("0.001")

COLUMN_ALIASES = {
    "code": {"codigo", "codigo item", "cod", "cod item", "sku", "material codigo"},
    "description": {"descricao", "produto", "material", "item", "nome", "item descricao"},
    "brand": {"marca", "fabricante", "fab"},
    "unit": {"unidade", "un", "und", "um"},
    "quantity": {"quantidade", "qtd", "qtde", "qty"},
    "note": {"observacao", "obs", "nota"},
}

INDIVISIBLE_UNITS = {"un", "unidade", "vara", "lata", "peca", "pc", "pç", "cx"}


def _sync_transfer_fields(target, source, fields: tuple[str, ...]) -> None:
    if target is source:
        return
    for field in fields:
        setattr(target, field, getattr(source, field))


@transaction.atomic
def parse_stock_transfer_file(transfer_import: StockTransferImport) -> list[StockTransferImportItem]:
    original_transfer = transfer_import
    transfer_import = (
        StockTransferImport.objects.select_for_update(of=("self",))
        .select_related("origin_location", "destination_location")
        .get(pk=transfer_import.pk)
    )
    if transfer_import.status == StockTransferImportStatus.CONFIRMED:
        raise ValidationError("Transferencia confirmada nao pode ser relida.")
    if transfer_import.status == StockTransferImportStatus.CANCELLED:
        raise ValidationError("Transferencia cancelada nao pode ser relida.")
    if not transfer_import.original_file:
        raise ValidationError("Arquivo de transferencia obrigatorio.")

    rows = _read_rows(transfer_import)
    StockTransferImportItem.objects.filter(transfer_import=transfer_import).delete()
    created_items: list[StockTransferImportItem] = []
    reserved_by_material: dict[int, Decimal] = {}
    for row_number, row in rows:
        item = _item_from_row(transfer_import, row_number, row, reserved_by_material=reserved_by_material)
        item.save()
        created_items.append(item)

    _refresh_batch_counters(transfer_import)
    transfer_import.status = (
        StockTransferImportStatus.ERROR
        if any(item.status not in {StockTransferImportItemStatus.OK, StockTransferImportItemStatus.IGNORED} for item in created_items)
        else StockTransferImportStatus.PENDING_REVIEW
    )
    transfer_import.processed_at = timezone.now()
    transfer_import.save(
        update_fields=[
            "status",
            "processed_at",
            "total_rows",
            "total_valid_items",
            "total_error_items",
            "updated_at",
        ]
    )
    _sync_transfer_fields(
        original_transfer,
        transfer_import,
        ("status", "processed_at", "total_rows", "total_valid_items", "total_error_items", "updated_at"),
    )
    return created_items


@transaction.atomic
def prepare_stock_transfer_items(transfer_import: StockTransferImport) -> list[StockTransferImportItem]:
    original_transfer = transfer_import
    transfer_import = (
        StockTransferImport.objects.select_for_update(of=("self",))
        .select_related("origin_location", "destination_location")
        .get(pk=transfer_import.pk)
    )
    if transfer_import.status == StockTransferImportStatus.CONFIRMED:
        raise ValidationError("Transferencia ja confirmada.")
    if transfer_import.status == StockTransferImportStatus.CANCELLED:
        raise ValidationError("Transferencia cancelada nao pode ser revalidada.")
    items: list[StockTransferImportItem] = []
    reserved_by_material: dict[int, Decimal] = {}
    for item in transfer_import.items.select_related("material").order_by("row_number"):
        if item.status == StockTransferImportItemStatus.IGNORED:
            items.append(item)
            continue
        _validate_item(item, reserved_by_material=reserved_by_material)
        item.save()
        items.append(item)
    _refresh_batch_counters(transfer_import)
    transfer_import.status = (
        StockTransferImportStatus.ERROR
        if any(item.status not in {StockTransferImportItemStatus.OK, StockTransferImportItemStatus.IGNORED} for item in items)
        else StockTransferImportStatus.PENDING_REVIEW
    )
    transfer_import.processed_at = timezone.now()
    transfer_import.save(
        update_fields=[
            "status",
            "processed_at",
            "total_valid_items",
            "total_error_items",
            "updated_at",
        ]
    )
    _sync_transfer_fields(
        original_transfer,
        transfer_import,
        ("status", "processed_at", "total_valid_items", "total_error_items", "updated_at"),
    )
    return items


def _eligible_transfer_materials(transfer_import: StockTransferImport):
    origin = getattr(transfer_import, "origin_location", None)
    origin_project_id = getattr(origin, "project_id", None) if origin else None
    if origin_project_id is None:
        return Material.objects.filter(is_active=True, project__isnull=True)
    return Material.objects.filter(
        Q(project_id=origin_project_id) | Q(project__isnull=True),
        is_active=True,
    ).order_by("-project_id", "id")


def match_transfer_item_material(item: StockTransferImportItem) -> Material | None:
    candidates = _eligible_transfer_materials(item.transfer_import)
    if item.original_code:
        material = candidates.filter(code__iexact=item.original_code).first()
        if material:
            return material

    if item.original_description:
        material = candidates.filter(name__iexact=item.original_description).first()
        if material:
            return material

        normalized = normalize_description(item.original_description)
        origin = getattr(item.transfer_import, "origin_location", None)
        origin_project_id = getattr(origin, "project_id", None) if origin else None
        alias_qs = MaterialAlias.objects.select_related("material").filter(
            normalized_alias=normalized,
            material__is_active=True,
        )
        if origin_project_id is None:
            alias_qs = alias_qs.filter(material__project__isnull=True)
        else:
            alias_qs = alias_qs.filter(
                Q(material__project_id=origin_project_id) | Q(material__project__isnull=True)
            )
        alias = alias_qs.order_by("id").first()
        if alias:
            return alias.material

        for material in candidates.only("id", "name", "project_id"):
            if normalize_description(material.name) == normalized:
                return material

    return None


def validate_stock_transfer_import(transfer_import: StockTransferImport) -> list[str]:
    errors: list[str] = []
    if transfer_import.status == StockTransferImportStatus.CONFIRMED:
        return ["Transferencia ja confirmada."]
    if transfer_import.status == StockTransferImportStatus.CANCELLED:
        return ["Transferencia cancelada nao pode ser confirmada."]
    if not transfer_import.origin_location_id:
        errors.append("Local de origem obrigatorio.")
    if not transfer_import.destination_location_id:
        errors.append("Local de destino obrigatorio.")
    if transfer_import.origin_location_id and transfer_import.destination_location_id:
        if transfer_import.origin_location_id == transfer_import.destination_location_id:
            errors.append("Origem e destino devem ser diferentes.")
        if not transfer_import.origin_location.is_active:
            errors.append("Local de origem deve estar ativo.")
        if not transfer_import.destination_location.is_active:
            errors.append("Local de destino deve estar ativo.")

    active_items = list(transfer_import.items.exclude(status=StockTransferImportItemStatus.IGNORED).order_by("row_number"))
    if not active_items:
        errors.append("Transferencia importada nao possui itens validos para confirmar.")

    for item in active_items:
        if item.status != StockTransferImportItemStatus.OK:
            errors.append(f"Linha {item.row_number}: item pendente ({item.get_status_display()}).")
            continue
        if not item.material_id:
            errors.append(f"Linha {item.row_number}: material obrigatorio.")
        if item.confirmed_quantity is None or item.confirmed_quantity <= 0:
            errors.append(f"Linha {item.row_number}: quantidade confirmada deve ser maior que zero.")
        if item.transfer_movement_id:
            errors.append(f"Linha {item.row_number}: item ja possui movimentacao de transferencia.")

    return errors


@transaction.atomic
def confirm_stock_transfer_import(transfer_import: StockTransferImport, user=None) -> list[StockTransferImportItem]:
    original_transfer = transfer_import
    transfer_import = (
        StockTransferImport.objects.select_for_update(of=("self",))
        .select_related("origin_location", "destination_location")
        .get(pk=transfer_import.pk)
    )
    if transfer_import.status == StockTransferImportStatus.CONFIRMED:
        raise ValidationError("Transferencia ja confirmada.")
    if transfer_import.status == StockTransferImportStatus.CANCELLED:
        raise ValidationError("Transferencia cancelada nao pode ser confirmada.")
    prepare_stock_transfer_items(transfer_import)
    errors = validate_stock_transfer_import(transfer_import)
    if errors:
        raise ValidationError(errors)

    confirmed_items: list[StockTransferImportItem] = []
    for item in (
        transfer_import.items.select_for_update(of=("self",))
        .select_related("material")
        .filter(status=StockTransferImportItemStatus.OK)
        .order_by("row_number", "id")
    ):
        balance = (
            StockBalance.objects.select_for_update()
            .filter(material=item.material, location=transfer_import.origin_location)
            .first()
        )
        available = q_qty(balance.quantity if balance else Decimal("0"))
        quantity = q_qty(item.confirmed_quantity)
        if available < quantity:
            raise ValidationError(
                f"Linha {item.row_number}: Saldo insuficiente na origem. Disponivel: {available}. Solicitado: {quantity}."
            )
        movement = register_stock_movement(
            material=item.material,
            location=transfer_import.origin_location,
            target_location=transfer_import.destination_location,
            movement_type=StockMovementType.TRANSFER,
            quantity=quantity,
            note=_movement_note(transfer_import, item),
            created_by=user or transfer_import.created_by,
        )
        item.transfer_movement = movement
        item.status = StockTransferImportItemStatus.CONFIRMED
        item.save(update_fields=["transfer_movement", "status", "updated_at"])
        confirmed_items.append(item)

    transfer_import.status = StockTransferImportStatus.CONFIRMED
    transfer_import.confirmed_at = timezone.now()
    transfer_import.total_transferred_items = len(confirmed_items)
    transfer_import.save(update_fields=["status", "confirmed_at", "total_transferred_items", "updated_at"])
    _sync_transfer_fields(
        original_transfer,
        transfer_import,
        ("status", "confirmed_at", "total_transferred_items", "total_valid_items", "total_error_items", "processed_at", "updated_at"),
    )
    return confirmed_items


@transaction.atomic
def cancel_stock_transfer_import(transfer_import: StockTransferImport) -> StockTransferImport:
    original_transfer = transfer_import
    transfer_import = StockTransferImport.objects.select_for_update(of=("self",)).get(pk=transfer_import.pk)
    if transfer_import.status == StockTransferImportStatus.CONFIRMED:
        raise ValidationError("Transferencia confirmada nao pode ser cancelada nesta etapa.")
    transfer_import.status = StockTransferImportStatus.CANCELLED
    transfer_import.save(update_fields=["status", "updated_at"])
    _sync_transfer_fields(original_transfer, transfer_import, ("status", "updated_at"))
    return transfer_import


def _item_from_row(
    transfer_import: StockTransferImport,
    row_number: int,
    row: dict[str, str],
    *,
    reserved_by_material: dict[int, Decimal] | None = None,
) -> StockTransferImportItem:
    quantity = _parse_decimal(row.get("quantity", ""))
    item = StockTransferImportItem(
        transfer_import=transfer_import,
        row_number=row_number,
        original_code=row.get("code", ""),
        original_description=row.get("description", ""),
        original_brand=row.get("brand", ""),
        original_unit=row.get("unit", ""),
        raw_quantity=row.get("quantity", ""),
        original_quantity=quantity,
        confirmed_quantity=quantity,
        note=row.get("note", ""),
    )
    item.material = match_transfer_item_material(item)
    _validate_item(item, reserved_by_material=reserved_by_material)
    return item


def _validate_item(
    item: StockTransferImportItem,
    *,
    reserved_by_material: dict[int, Decimal] | None = None,
) -> None:
    if item.status == StockTransferImportItemStatus.IGNORED:
        item.error_message = ""
        return
    if not item.material_id:
        item.material = match_transfer_item_material(item)
    if not item.material_id:
        item.status = StockTransferImportItemStatus.PENDING_MATERIAL
        item.error_message = "Material nao identificado."
        return

    destination = getattr(item.transfer_import, "destination_location", None)
    if (
        item.material.project_id is not None
        and destination is not None
        and destination.project_id != item.material.project_id
    ):
        item.status = StockTransferImportItemStatus.PENDING_MATERIAL
        item.error_message = "Material vinculado a uma obra nao pode ser transferido para outro catalogo."
        return

    quantity = item.confirmed_quantity if item.confirmed_quantity is not None else item.original_quantity
    if quantity is None:
        item.status = StockTransferImportItemStatus.PENDING_QUANTITY
        item.error_message = "Quantidade obrigatoria e deve ser numerica."
        return
    quantity = q_qty(quantity)
    if quantity <= 0:
        item.status = StockTransferImportItemStatus.PENDING_QUANTITY
        item.error_message = "Quantidade deve ser maior que zero."
        return
    if _is_indivisible(item.material.unit) and quantity != quantity.to_integral_value():
        item.status = StockTransferImportItemStatus.PENDING_QUANTITY
        item.error_message = "Unidade indivisivel nao permite quantidade quebrada."
        return

    balance = StockBalance.objects.filter(
        material=item.material,
        location=item.transfer_import.origin_location,
    ).first()
    available = q_qty(balance.quantity if balance else Decimal("0"))
    already_reserved = reserved_by_material.get(item.material_id, Decimal("0")) if reserved_by_material is not None else Decimal("0")
    remaining = q_qty(max(available - already_reserved, Decimal("0")))
    item.available_quantity = remaining
    item.confirmed_quantity = quantity
    if remaining < quantity:
        item.status = StockTransferImportItemStatus.INSUFFICIENT_STOCK
        item.error_message = f"Saldo insuficiente na origem. Disponivel: {remaining}. Solicitado: {quantity}."
        return

    if reserved_by_material is not None:
        reserved_by_material[item.material_id] = q_qty(already_reserved + quantity)

    item.status = StockTransferImportItemStatus.OK
    item.error_message = ""


def _refresh_batch_counters(transfer_import: StockTransferImport) -> None:
    items = list(transfer_import.items.all())
    transfer_import.total_rows = len(items)
    transfer_import.total_valid_items = sum(1 for item in items if item.status == StockTransferImportItemStatus.OK)
    transfer_import.total_error_items = sum(
        1
        for item in items
        if item.status
        not in {
            StockTransferImportItemStatus.OK,
            StockTransferImportItemStatus.IGNORED,
            StockTransferImportItemStatus.CONFIRMED,
        }
    )


def _read_rows(transfer_import: StockTransferImport) -> list[tuple[int, dict[str, str]]]:
    extension = Path(transfer_import.original_file.name).suffix.lower()
    if extension == ".csv":
        return _read_csv_rows(transfer_import)
    if extension == ".xlsx":
        return _read_xlsx_rows(transfer_import)
    raise ValidationError("Formato de arquivo nao suportado. Use CSV ou XLSX.")


def _read_csv_rows(transfer_import: StockTransferImport) -> list[tuple[int, dict[str, str]]]:
    return _normalize_dict_rows(read_csv_dict_rows(transfer_import.original_file), first_data_row=2)


def _read_xlsx_rows(transfer_import: StockTransferImport) -> list[tuple[int, dict[str, str]]]:
    return _normalize_dict_rows(read_xlsx_dict_rows(transfer_import.original_file), first_data_row=2)


def _normalize_dict_rows(rows: list[dict], *, first_data_row: int) -> list[tuple[int, dict[str, str]]]:
    normalized_rows: list[tuple[int, dict[str, str]]] = []
    for offset, row in enumerate(rows):
        normalized = {}
        for key, value in row.items():
            normalized_key = _canonical_column(key)
            if normalized_key:
                normalized[normalized_key] = "" if value is None else str(value).strip()
        if any(normalized.values()):
            normalized_rows.append((first_data_row + offset, normalized))
    return normalized_rows


def _canonical_column(column_name: str) -> str:
    normalized = normalize_description(column_name).replace("_", " ")
    for canonical, aliases in COLUMN_ALIASES.items():
        if normalized in {normalize_description(alias).replace("_", " ") for alias in aliases}:
            return canonical
    return ""


def _parse_decimal(value) -> Decimal | None:
    return parse_spreadsheet_decimal(value, places=QTY_Q)


def q_qty(value) -> Decimal:
    try:
        return Decimal(str(value or "0").replace(",", ".")).quantize(QTY_Q)
    except (InvalidOperation, ValueError):
        raise ValidationError("Quantidade invalida.")


def _is_indivisible(unit) -> bool:
    if not unit:
        return False
    return normalize_description(unit.code) in INDIVISIBLE_UNITS or normalize_description(unit.name) in INDIVISIBLE_UNITS


def _movement_note(transfer_import: StockTransferImport, item: StockTransferImportItem) -> str:
    parts = [
        f"Transferencia importada #{transfer_import.pk}",
        f"Linha {item.row_number}",
        item.original_description,
    ]
    if item.note:
        parts.append(item.note)
    if transfer_import.note:
        parts.append(transfer_import.note)
    return " | ".join(part for part in parts if part)
