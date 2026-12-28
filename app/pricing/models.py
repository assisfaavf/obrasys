from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class AdjustmentApplyTo(models.TextChoices):
    TOTAL = "TOTAL", "Total"
    MATERIAL = "MATERIAL", "Material"
    LABOR = "LABOR", "Labor"


class PriceIndex(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=120)
    source = models.CharField(max_length=120, default="FGV/IBRE")

    def clean(self):
        super().clean()
        self.code = (self.code or "").strip()
        self.name = (self.name or "").strip()
        self.source = (self.source or "").strip()
        errors = {}
        if not self.code:
            errors["code"] = "Codigo do indice e obrigatorio."
        if not self.name:
            errors["name"] = "Nome do indice e obrigatorio."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class PriceIndexValue(models.Model):
    price_index = models.ForeignKey(
        "pricing.PriceIndex", on_delete=models.CASCADE, related_name="values"
    )
    ref_month = models.DateField(help_text="Use sempre o dia 01 do mes de referencia (ex.: 2026-01-01).")
    value = models.DecimalField(max_digits=14, decimal_places=6, help_text="Valor positivo do indice (> 0).")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["price_index", "ref_month"], name="uniq_price_index_ref_month"
            ),
            models.CheckConstraint(
                condition=Q(value__gt=0),
                name="chk_price_index_value_gt_zero",
            ),
        ]
        ordering = ["price_index_id", "ref_month"]

    def clean(self):
        super().clean()
        errors = {}
        if self.ref_month is not None and self.ref_month.day != 1:
            errors["ref_month"] = "O mes de referencia deve usar o dia 01 do mes."
        if self.value is not None and self.value <= 0:
            errors["value"] = "O valor do indice deve ser maior que zero."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return f"{self.price_index.code} - {self.ref_month:%Y-%m}"


class ProjectPriceAdjustment(models.Model):
    project = models.ForeignKey(
        "core.Project", on_delete=models.CASCADE, related_name="price_adjustments"
    )
    price_index = models.ForeignKey(
        "pricing.PriceIndex", on_delete=models.PROTECT, related_name="project_adjustments"
    )
    base_month = models.DateField(help_text="Use sempre o dia 01 do mes base (ex.: 2026-01-01).")
    apply_to = models.CharField(
        max_length=10,
        choices=AdjustmentApplyTo.choices,
        default=AdjustmentApplyTo.TOTAL,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project"],
                condition=Q(is_active=True),
                name="uniq_active_price_adjustment_per_project",
            ),
        ]
        ordering = ["project_id", "-is_active", "-base_month", "-id"]

    def clean(self):
        super().clean()
        errors = {}
        if self.base_month is not None and self.base_month.day != 1:
            errors["base_month"] = "O mes base deve usar o dia 01 do mes."
        if self.is_active and self.project_id:
            qs = ProjectPriceAdjustment.objects.filter(project_id=self.project_id, is_active=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                errors["is_active"] = "Ja existe um reajuste de preco ativo para esta obra."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return f"{self.project.name} - {self.price_index.code}"
