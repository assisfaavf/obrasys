from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from stock.models.catalog import Material
from stock.models.ledger import StockLocation, StockMovement


class StockIssue(models.Model):
    request_id = models.UUIDField(unique=True, editable=False)
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="application_issues")
    project_location = models.ForeignKey("core.ProjectLocation", on_delete=models.PROTECT, null=True, blank=True)
    environment = models.ForeignKey("billing.PredefinedEnvironment", on_delete=models.PROTECT, null=True, blank=True)
    discipline = models.ForeignKey("catalog.Discipline", on_delete=models.PROTECT, null=True, blank=True)
    is_withdrawal = models.BooleanField(default=False)
    application_date = models.DateField()
    responsible = models.CharField(max_length=150)
    reference = models.CharField(max_length=150, blank=True)
    source_history = models.ForeignKey(
        "billing.MeasurementLineHistory", on_delete=models.SET_NULL, null=True, blank=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-application_date", "-pk"]

    def __str__(self):
        return f"Saída #{self.pk} · {self.project_location} · {self.discipline}"

    def clean(self):
        super().clean()
        if not self.is_withdrawal and not (self.project_location_id and self.discipline_id):
            raise ValidationError("Informe o local de aplicação e a disciplina da saída.")
        if self.location_id and self.project_location_id and self.project_location.project_id != self.location.project_id:
            raise ValidationError("O apartamento ou a área comum deve pertencer à obra do almoxarifado.")
        if self.location_id and self.environment_id and self.environment.project_id != self.location.project_id:
            raise ValidationError("O ambiente deve pertencer à obra do almoxarifado.")


class StockIssueItem(models.Model):
    issue = models.ForeignKey(StockIssue, on_delete=models.PROTECT, related_name="items")
    material = models.ForeignKey(Material, on_delete=models.PROTECT)
    unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT)
    requested_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    movement = models.OneToOneField(StockMovement, on_delete=models.PROTECT, null=True, related_name="application_item")

    class Meta:
        ordering = ["material_id", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["issue", "material"], name="unique_material_per_issue"),
            models.CheckConstraint(condition=Q(requested_quantity__gt=0), name="issue_requested_quantity_positive"),
            models.CheckConstraint(
                condition=Q(quantity__isnull=True) | Q(quantity__gt=0, quantity__lte=models.F("requested_quantity")),
                name="issue_confirmed_quantity_valid",
            ),
        ]

    @property
    def pending_quantity(self):
        return self.requested_quantity - (self.quantity or Decimal("0"))


class StockIssueAllocation(models.Model):
    request_id = models.UUIDField(unique=True, null=True, blank=True, editable=False)
    item = models.ForeignKey(StockIssueItem, on_delete=models.PROTECT, related_name="allocations")
    history = models.ForeignKey("billing.MeasurementLineHistory", on_delete=models.CASCADE, related_name="stock_allocations")
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    measured_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["item", "history"], name="unique_issue_allocation_per_history"),
            models.CheckConstraint(
                condition=Q(quantity__gt=0, measured_quantity__gt=0),
                name="issue_allocation_quantities_positive",
            ),
        ]


class StockIssueReturn(models.Model):
    request_id = models.UUIDField(unique=True, editable=False)
    item = models.ForeignKey(StockIssueItem, on_delete=models.PROTECT, related_name="returns")
    movement = models.OneToOneField(StockMovement, on_delete=models.PROTECT)
