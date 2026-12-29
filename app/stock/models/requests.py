from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from stock.models.choices import (
    MaterialRequestItemStatus,
    MaterialRequestStatus,
    PurchaseRequestItemStatus,
    PurchaseRequestStatus,
)


class MaterialRequest(models.Model):
    project = models.ForeignKey("core.Project", on_delete=models.PROTECT, related_name="material_requests")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="material_requests",
    )
    status = models.CharField(
        max_length=30,
        choices=MaterialRequestStatus.choices,
        default=MaterialRequestStatus.DRAFT,
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    analyzed_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    total_items = models.PositiveIntegerField(default=0)
    total_items_with_project_stock = models.PositiveIntegerField(default=0)
    total_items_with_transfer_suggestion = models.PositiveIntegerField(default=0)
    total_items_with_purchase_suggestion = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Requisicao de materiais #{self.pk or 'nova'} - {self.project}"

    def clean(self):
        super().clean()
        if not self.project_id:
            raise ValidationError("Obra obrigatoria.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class MaterialRequestItem(models.Model):
    request = models.ForeignKey("stock.MaterialRequest", on_delete=models.CASCADE, related_name="items")
    material = models.ForeignKey("stock.Material", on_delete=models.PROTECT, related_name="request_items")
    requested_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    project_available_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    suggested_project_usage_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    central_available_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    suggested_transfer_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    suggested_purchase_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    approved_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    note = models.TextField(blank=True)
    status = models.CharField(
        max_length=30,
        choices=MaterialRequestItemStatus.choices,
        default=MaterialRequestItemStatus.PENDING,
    )
    transfer_movement = models.ForeignKey(
        "stock.StockMovement",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="material_request_transfer_items",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["request_id", "id"]
        constraints = [
            models.UniqueConstraint(fields=["request", "material"], name="uniq_material_request_item_material"),
            models.CheckConstraint(condition=Q(requested_quantity__gt=0), name="material_request_item_qty_positive"),
        ]

    @property
    def unit(self):
        return self.material.unit if self.material_id else None

    def __str__(self) -> str:
        return f"{self.request_id} - {self.material} - {self.requested_quantity}"

    def clean(self):
        super().clean()
        if not self.material_id:
            raise ValidationError("Material obrigatorio.")
        if self.requested_quantity is None or self.requested_quantity <= 0:
            raise ValidationError("Quantidade solicitada deve ser maior que zero.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class PurchaseRequest(models.Model):
    project = models.ForeignKey("core.Project", on_delete=models.PROTECT, related_name="purchase_requests")
    material_request = models.OneToOneField(
        "stock.MaterialRequest",
        on_delete=models.PROTECT,
        related_name="purchase_request",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=20,
        choices=PurchaseRequestStatus.choices,
        default=PurchaseRequestStatus.GENERATED,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_requests",
    )
    note = models.TextField(blank=True)
    total_items = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Pedido de compra #{self.pk or 'novo'} - {self.project}"

    def clean(self):
        super().clean()
        if not self.project_id:
            raise ValidationError("Obra obrigatoria.")
        if self.project_id and self.material_request_id and self.project_id != self.material_request.project_id:
            raise ValidationError("Pedido de compra deve pertencer a mesma obra da requisicao.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class PurchaseRequestItem(models.Model):
    purchase_request = models.ForeignKey("stock.PurchaseRequest", on_delete=models.CASCADE, related_name="items")
    material_request_item = models.OneToOneField(
        "stock.MaterialRequestItem",
        on_delete=models.PROTECT,
        related_name="purchase_request_item",
        null=True,
        blank=True,
    )
    measurement_stock_consumption = models.OneToOneField(
        "stock.MeasurementStockConsumption",
        on_delete=models.PROTECT,
        related_name="purchase_request_item",
        null=True,
        blank=True,
    )
    stock_balance = models.ForeignKey(
        "stock.StockBalance",
        on_delete=models.PROTECT,
        related_name="purchase_request_items",
        null=True,
        blank=True,
    )
    material = models.ForeignKey("stock.Material", on_delete=models.PROTECT, related_name="purchase_request_items")
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT, related_name="purchase_request_items")
    note = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=PurchaseRequestItemStatus.choices,
        default=PurchaseRequestItemStatus.PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["purchase_request_id", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="purchase_request_item_qty_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.purchase_request_id} - {self.material} - {self.quantity}"

    def clean(self):
        super().clean()
        if not self.material_id:
            raise ValidationError("Material obrigatorio.")
        if self.quantity is None or self.quantity <= 0:
            raise ValidationError("Quantidade deve ser maior que zero.")
        if self.material_id and self.unit_id and self.material.unit_id != self.unit_id:
            raise ValidationError("Unidade do pedido deve ser igual a unidade do material.")
        if (
            self.material_request_item_id
            and self.material_id
            and self.material_request_item.material_id != self.material_id
        ):
            raise ValidationError("Item do pedido deve usar o mesmo material da requisicao.")
        if (
            self.measurement_stock_consumption_id
            and self.material_id
            and self.measurement_stock_consumption.material_id
            and self.measurement_stock_consumption.material_id != self.material_id
        ):
            raise ValidationError("Item do pedido deve usar o mesmo material do consumo.")

    def save(self, *args, **kwargs):
        if self.material_id:
            self.unit_id = self.material.unit_id
        self.full_clean()
        super().save(*args, **kwargs)
