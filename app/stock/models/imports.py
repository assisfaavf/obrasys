from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from stock.models.choices import (
    InitialStockImportItemStatus,
    InitialStockImportStatus,
    StockImportItemStatus,
    StockImportStatus,
    StockLocationType,
    StockTransferImportItemStatus,
    StockTransferImportStatus,
)


class InitialStockImport(models.Model):
    original_file = models.FileField(upload_to="stock/initial-imports/")
    destination_location = models.ForeignKey(
        "stock.StockLocation",
        on_delete=models.PROTECT,
        related_name="initial_stock_imports",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=30,
        choices=InitialStockImportStatus.choices,
        default=InitialStockImportStatus.DRAFT,
    )
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="initial_stock_imports",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    total_rows = models.PositiveIntegerField(default=0)
    total_materials_created = models.PositiveIntegerField(default=0)
    total_materials_updated = models.PositiveIntegerField(default=0)
    total_movements_created = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Carga inicial de estoque #{self.pk or 'nova'}"

    def clean(self):
        super().clean()
        if self.destination_location_id and self.destination_location.location_type != StockLocationType.CENTRAL:
            raise ValidationError("A carga inicial deve usar o estoque central nesta etapa.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class InitialStockImportItem(models.Model):
    import_batch = models.ForeignKey(
        "stock.InitialStockImport",
        on_delete=models.CASCADE,
        related_name="items",
    )
    row_number = models.PositiveIntegerField()
    original_code = models.CharField(max_length=80, blank=True)
    original_category = models.CharField(max_length=120, blank=True)
    original_subcategory = models.CharField(max_length=120, blank=True)
    original_item_type = models.CharField(max_length=120, blank=True)
    original_description = models.CharField(max_length=255, blank=True)
    original_brand = models.CharField(max_length=120, blank=True)
    original_unit = models.CharField(max_length=40, blank=True)
    raw_quantity = models.CharField(max_length=80, blank=True)
    original_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    confirmed_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    material = models.ForeignKey(
        "stock.Material",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="initial_stock_import_items",
    )
    status = models.CharField(
        max_length=30,
        choices=InitialStockImportItemStatus.choices,
        default=InitialStockImportItemStatus.PENDING,
    )
    planned_action = models.CharField(max_length=255, blank=True)
    error_message = models.TextField(blank=True)
    stock_movement = models.ForeignKey(
        "stock.StockMovement",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="initial_stock_import_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["import_batch_id", "row_number", "id"]
        constraints = [
            models.UniqueConstraint(fields=["import_batch", "row_number"], name="uniq_initial_stock_import_row"),
        ]

    def __str__(self) -> str:
        return f"{self.import_batch_id} - linha {self.row_number}: {self.original_description}"

    def clean(self):
        super().clean()
        if self.original_quantity is not None and self.original_quantity < 0:
            raise ValidationError("Quantidade original nao pode ser negativa.")
        if self.confirmed_quantity is not None and self.confirmed_quantity < 0:
            raise ValidationError("Quantidade confirmada nao pode ser negativa.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class StockImport(models.Model):
    original_file = models.FileField(upload_to="stock/imports/")
    supplier = models.CharField(max_length=255, blank=True)
    project = models.ForeignKey(
        "core.Project",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_imports",
    )
    destination_location = models.ForeignKey(
        "stock.StockLocation",
        on_delete=models.PROTECT,
        related_name="stock_imports",
    )
    received_at = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=30,
        choices=StockImportStatus.choices,
        default=StockImportStatus.DRAFT,
    )
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_imports",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    total_rows = models.PositiveIntegerField(default=0)
    total_valid_items = models.PositiveIntegerField(default=0)
    total_error_items = models.PositiveIntegerField(default=0)
    total_movements_created = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Importacao de estoque #{self.pk or 'nova'}"

    def clean(self):
        super().clean()
        if not self.destination_location_id:
            raise ValidationError("Local de destino obrigatorio.")
        if self.destination_location_id:
            if self.destination_location.location_type == StockLocationType.CENTRAL and self.project_id:
                raise ValidationError("Entrada em estoque central nao deve ter obra vinculada.")
            if self.destination_location.location_type == StockLocationType.PROJECT:
                if not self.destination_location.project_id:
                    raise ValidationError("Estoque de obra exige uma obra vinculada.")
                if self.project_id and self.destination_location.project_id != self.project_id:
                    raise ValidationError("Local de destino deve pertencer a obra informada.")

    def save(self, *args, **kwargs):
        if self.destination_location_id and self.destination_location.location_type == StockLocationType.PROJECT:
            self.project_id = self.destination_location.project_id
        self.full_clean()
        super().save(*args, **kwargs)


class StockImportItem(models.Model):
    import_batch = models.ForeignKey("stock.StockImport", on_delete=models.CASCADE, related_name="items")
    row_number = models.PositiveIntegerField()
    original_code = models.CharField(max_length=80, blank=True)
    supplier_code = models.CharField(max_length=80, blank=True)
    original_description = models.CharField(max_length=255, blank=True)
    original_brand = models.CharField(max_length=120, blank=True)
    original_supplier = models.CharField(max_length=255, blank=True)
    original_unit = models.CharField(max_length=40, blank=True)
    raw_quantity = models.CharField(max_length=80, blank=True)
    original_quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    unit_price = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    total_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    material = models.ForeignKey(
        "stock.Material",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_import_items",
    )
    confirmed_quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    status = models.CharField(
        max_length=30,
        choices=StockImportItemStatus.choices,
        default=StockImportItemStatus.PENDING_MATERIAL,
    )
    note = models.TextField(blank=True)
    error_message = models.TextField(blank=True)
    manual_adjustment = models.BooleanField(default=False)
    stock_movement = models.ForeignKey(
        "stock.StockMovement",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_import_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["import_batch_id", "row_number", "id"]
        constraints = [
            models.UniqueConstraint(fields=["import_batch", "row_number"], name="uniq_stock_import_item_row"),
        ]

    def __str__(self) -> str:
        return f"{self.import_batch_id} - linha {self.row_number}: {self.original_description}"

    def clean(self):
        super().clean()
        if self.status in {StockImportItemStatus.OK, StockImportItemStatus.CONFIRMED}:
            if not self.material_id:
                raise ValidationError("Item confirmado exige material vinculado.")
            if self.confirmed_quantity is None or self.confirmed_quantity <= 0:
                raise ValidationError("Item confirmado exige quantidade maior que zero.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class StockTransferImport(models.Model):
    original_file = models.FileField(upload_to="stock/transfer-imports/")
    origin_location = models.ForeignKey(
        "stock.StockLocation",
        on_delete=models.PROTECT,
        related_name="outgoing_transfer_imports",
    )
    destination_location = models.ForeignKey(
        "stock.StockLocation",
        on_delete=models.PROTECT,
        related_name="incoming_transfer_imports",
    )
    status = models.CharField(
        max_length=30,
        choices=StockTransferImportStatus.choices,
        default=StockTransferImportStatus.DRAFT,
    )
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_transfer_imports",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    total_rows = models.PositiveIntegerField(default=0)
    total_valid_items = models.PositiveIntegerField(default=0)
    total_error_items = models.PositiveIntegerField(default=0)
    total_transferred_items = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Transferencia importada #{self.pk or 'nova'}"

    def clean(self):
        super().clean()
        if not self.origin_location_id:
            raise ValidationError("Local de origem obrigatorio.")
        if not self.destination_location_id:
            raise ValidationError("Local de destino obrigatorio.")
        if (
            self.origin_location_id
            and self.destination_location_id
            and self.origin_location_id == self.destination_location_id
        ):
            raise ValidationError("Origem e destino devem ser diferentes.")
        if self.origin_location_id and not self.origin_location.is_active:
            raise ValidationError("Local de origem deve estar ativo.")
        if self.destination_location_id and not self.destination_location.is_active:
            raise ValidationError("Local de destino deve estar ativo.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class StockTransferImportItem(models.Model):
    transfer_import = models.ForeignKey(
        "stock.StockTransferImport",
        on_delete=models.CASCADE,
        related_name="items",
    )
    row_number = models.PositiveIntegerField()
    original_code = models.CharField(max_length=80, blank=True)
    original_description = models.CharField(max_length=255, blank=True)
    original_brand = models.CharField(max_length=120, blank=True)
    original_unit = models.CharField(max_length=40, blank=True)
    raw_quantity = models.CharField(max_length=80, blank=True)
    original_quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    confirmed_quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    available_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    material = models.ForeignKey(
        "stock.Material",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transfer_import_items",
    )
    status = models.CharField(
        max_length=30,
        choices=StockTransferImportItemStatus.choices,
        default=StockTransferImportItemStatus.PENDING,
    )
    error_message = models.TextField(blank=True)
    note = models.TextField(blank=True)
    transfer_movement = models.ForeignKey(
        "stock.StockMovement",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="transfer_import_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["transfer_import_id", "row_number", "id"]
        constraints = [
            models.UniqueConstraint(fields=["transfer_import", "row_number"], name="uniq_stock_transfer_import_row"),
        ]

    @property
    def unit(self):
        return self.material.unit if self.material_id else None

    def __str__(self) -> str:
        return f"{self.transfer_import_id} - linha {self.row_number}: {self.original_description}"

    def clean(self):
        super().clean()
        if self.status in {StockTransferImportItemStatus.OK, StockTransferImportItemStatus.CONFIRMED}:
            if not self.material_id:
                raise ValidationError("Item confirmado exige material vinculado.")
            if self.confirmed_quantity is None or self.confirmed_quantity <= 0:
                raise ValidationError("Quantidade confirmada deve ser maior que zero.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
