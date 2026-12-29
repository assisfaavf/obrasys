from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from stock.models.catalog import Material
from stock.models.choices import (
    MeasurementMaterialStatus,
    MeasurementStockAction,
    MeasurementStockConsumptionStatus,
    MeasurementStockConsumptionType,
    StockLocationType,
)
from stock.models.ledger import StockLocation


class ProjectStockSettings(models.Model):
    project = models.OneToOneField("core.Project", on_delete=models.CASCADE, related_name="inventory_settings")
    warehouse = models.ForeignKey(StockLocation, on_delete=models.PROTECT)
    enabled_at = models.DateTimeField(auto_now_add=True)


class MaterialMeasurementWarehouse(models.Model):
    material = models.OneToOneField(Material, on_delete=models.CASCADE, related_name="measurement_warehouse")
    warehouse = models.ForeignKey(StockLocation, on_delete=models.PROTECT)

    def clean(self):
        super().clean()
        if not self.material_id or not self.warehouse_id:
            return
        if (
            not self.material.project_id
            or self.warehouse.project_id != self.material.project_id
            or self.warehouse.location_type != StockLocationType.PROJECT
            or not self.warehouse.is_active
        ):
            raise ValidationError({"warehouse": "Selecione um almoxarifado ativo da obra do material."})


class MeasurementStockRule(models.Model):
    item = models.OneToOneField("catalog.BudgetItem", on_delete=models.CASCADE, related_name="measurement_stock_rule")
    action = models.CharField(max_length=6, choices=MeasurementStockAction.choices)
    material = models.ForeignKey(Material, on_delete=models.PROTECT, null=True, blank=True)
    factor = models.DecimalField(max_digits=16, decimal_places=8, default=Decimal("1"))

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(factor__gt=0), name="measurement_stock_factor_positive"),
        ]

    def clean(self):
        super().clean()
        if self.item_id and self.item.is_supply and self.action != MeasurementStockAction.CONSUME:
            raise ValidationError({"action": "A regra do insumo medido deve baixar o estoque."})
        if self.action == MeasurementStockAction.IGNORE:
            if self.material_id:
                raise ValidationError({"material": "Deixe o material vazio para um item sem movimentação."})
        elif self.item_id and (not self.material_id or self.material.project_id != self.item.project_id):
            raise ValidationError({"material": "Selecione um material do catálogo desta obra."})
        elif self.item_id and self.material_id and self.material.is_supply != self.item.is_supply:
            raise ValidationError(
                {"material": "O item da EAP e o cadastro de estoque devem ter a mesma classificação de insumo."}
            )


class MeasurementStockPosting(models.Model):
    line = models.OneToOneField("billing.MeasurementLine", on_delete=models.CASCADE, related_name="stock_posting")
    warehouse = models.ForeignKey(StockLocation, on_delete=models.PROTECT)
    material = models.ForeignKey(Material, on_delete=models.PROTECT, null=True, blank=True)
    unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT, null=True, blank=True)
    action = models.CharField(max_length=6, choices=MeasurementStockAction.choices, blank=True)
    baseline_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    pending_reason = models.CharField(max_length=255, blank=True)


class MeasurementMaterial(models.Model):
    measurement = models.ForeignKey(
        "billing.MeasurementPeriod",
        on_delete=models.CASCADE,
        related_name="stock_materials",
    )
    material = models.ForeignKey("stock.Material", on_delete=models.PROTECT, related_name="measurement_materials")
    unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT, related_name="measurement_stock_materials")
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    note = models.TextField(blank=True)
    stock_location = models.ForeignKey(
        "stock.StockLocation",
        on_delete=models.PROTECT,
        related_name="measurement_materials",
        null=True,
        blank=True,
    )
    status = models.CharField(
        max_length=20,
        choices=MeasurementMaterialStatus.choices,
        default=MeasurementMaterialStatus.PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["measurement_id", "id"]
        indexes = [
            models.Index(fields=["measurement", "status"], name="idx_meas_mat_measure_status"),
            models.Index(fields=["material", "stock_location"], name="idx_meas_mat_material_loc"),
        ]

    def __str__(self) -> str:
        return f"{self.measurement} - {self.material} - {self.quantity}"

    def clean(self):
        super().clean()
        if self.quantity is not None and self.quantity <= 0:
            raise ValidationError("Quantidade aplicada deve ser > 0.")
        if self.material_id and self.unit_id and self.material.unit_id != self.unit_id:
            raise ValidationError("Unidade aplicada deve ser igual a unidade do material.")
        if self.material_id and not self.stock_location_id:
            raise ValidationError("Informe o local de retirada do material.")
        if self.stock_location_id:
            if self.stock_location.location_type != StockLocationType.PROJECT:
                raise ValidationError("Materiais de medicao devem sair de um estoque de obra.")
            if self.measurement_id and self.stock_location.project_id != self.measurement.project_id:
                raise ValidationError("O local de retirada deve pertencer a obra da medicao.")

    def save(self, *args, **kwargs):
        sync_stock = kwargs.pop("sync_stock", False)
        previous = None
        if self.pk:
            previous = (
                MeasurementMaterial.objects.filter(pk=self.pk)
                .values("material_id", "stock_location_id", "quantity", "status")
                .first()
            )
        if self.material_id:
            self.unit_id = self.material.unit_id
        self.full_clean()
        with transaction.atomic():
            super().save(*args, **kwargs)
            if sync_stock:
                from stock.measurement_consumption import sync_measurement_material_consumption

                sync_measurement_material_consumption(self, previous=previous)

    def delete(self, *args, **kwargs):
        from stock.measurement_consumption import reverse_measurement_material_consumption

        with transaction.atomic():
            reverse_measurement_material_consumption(self, reason="Item removido da medicao")
            return super().delete(*args, **kwargs)


class MeasurementStockConsumption(models.Model):
    measurement_material = models.ForeignKey(
        "stock.MeasurementMaterial",
        on_delete=models.SET_NULL,
        related_name="consumptions",
        null=True,
        blank=True,
    )
    measurement = models.ForeignKey(
        "billing.MeasurementPeriod",
        on_delete=models.CASCADE,
        related_name="stock_consumptions",
    )
    stock_location = models.ForeignKey(
        "stock.StockLocation",
        on_delete=models.PROTECT,
        related_name="measurement_stock_consumptions",
        null=True,
        blank=True,
    )
    material = models.ForeignKey(
        "stock.Material",
        on_delete=models.PROTECT,
        related_name="measurement_stock_consumptions",
        null=True,
        blank=True,
    )
    consumed_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    pending_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    status = models.CharField(
        max_length=20,
        choices=MeasurementStockConsumptionStatus.choices,
        default=MeasurementStockConsumptionStatus.ACTIVE,
    )
    stock_movement = models.ForeignKey(
        "stock.StockMovement",
        on_delete=models.PROTECT,
        related_name="measurement_consumptions",
        null=True,
        blank=True,
    )
    reversal_movement = models.ForeignKey(
        "stock.StockMovement",
        on_delete=models.PROTECT,
        related_name="measurement_reversal_consumptions",
        null=True,
        blank=True,
    )
    consumption_type = models.CharField(max_length=20, choices=MeasurementStockConsumptionType.choices)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["measurement", "consumption_type"], name="idx_meas_stock_cons_type"),
            models.Index(fields=["stock_movement"], name="idx_meas_stock_cons_mov"),
        ]

    def __str__(self) -> str:
        return f"{self.measurement} - {self.consumption_type} - {self.stock_movement_id}"
