from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from stock.models.catalog import MaterialUnitConversion


class StockReceipt(models.Model):
    access_key = models.CharField(max_length=44, unique=True, null=True, blank=True)
    request_id = models.UUIDField(unique=True, null=True, blank=True)
    invoice_number = models.CharField(max_length=9, blank=True)
    supplier_document = models.CharField(max_length=14, blank=True)
    source = models.CharField(max_length=255)
    reason = models.CharField(max_length=255, blank=True)
    issued_on = models.DateField(null=True, blank=True)
    received_on = models.DateField()
    original_xml = models.BinaryField(null=True)
    destination = models.ForeignKey("stock.StockLocation", on_delete=models.PROTECT)
    draft_split_destinations = models.BooleanField(default=False)
    draft_saved_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(access_key__isnull=False, request_id__isnull=True)
                    | Q(access_key__isnull=True, request_id__isnull=False)
                ),
                name="stock_receipt_one_origin",
            ),
        ]


class StockReceiptItem(models.Model):
    receipt = models.ForeignKey(StockReceipt, on_delete=models.CASCADE, related_name="items")
    number = models.PositiveIntegerField()
    supplier_code = models.CharField(max_length=80, blank=True)
    description = models.CharField(max_length=255)
    match_description_key = models.CharField(max_length=64, blank=True, editable=False, db_index=True)
    original_unit = models.CharField(max_length=40)
    original_quantity = models.DecimalField(max_digits=19, decimal_places=4)
    original_unit_price = models.DecimalField(max_digits=19, decimal_places=4, null=True, blank=True)
    material = models.ForeignKey("stock.Material", on_delete=models.PROTECT, null=True)
    new_material_unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT, null=True, blank=True)
    new_material_attributes = models.JSONField(default=dict, blank=True)
    draft_destination = models.ForeignKey(
        "stock.StockLocation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    draft_new_material_name = models.CharField(max_length=255, blank=True)
    draft_conversion_token = models.CharField(max_length=80, blank=True)
    draft_quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    draft_factor = models.DecimalField(max_digits=16, decimal_places=8, null=True, blank=True)
    draft_reason = models.CharField(max_length=255, blank=True)
    confirmed_quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True)
    confirmed_unit = models.CharField(max_length=40, blank=True)
    conversion_factor = models.DecimalField(max_digits=16, decimal_places=8, null=True)
    applied_conversion = models.ForeignKey(MaterialUnitConversion, on_delete=models.PROTECT, null=True, blank=True)
    learned_from = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="learned_items")
    review_note = models.CharField(max_length=255, blank=True)
    movement = models.OneToOneField("stock.StockMovement", on_delete=models.PROTECT, null=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["receipt", "number"], name="stock_receipt_item_number_unique"),
        ]

    @property
    def effective_stock_unit_price(self):
        if self.original_unit_price is None:
            return None
        if self.confirmed_quantity and self.confirmed_quantity > 0:
            return (
                (self.original_quantity * self.original_unit_price) / self.confirmed_quantity
            ).quantize(Decimal("0.0001"))
        return self.original_unit_price

    def save(self, *args, **kwargs):
        from stock.material_matching import description_key

        update_fields = kwargs.get("update_fields")
        if update_fields is None or "description" in update_fields:
            self.match_description_key = description_key(self.description)
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "match_description_key"}
        super().save(*args, **kwargs)
