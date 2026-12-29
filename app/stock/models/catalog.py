from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q


class Material(models.Model):
    code = models.CharField(max_length=40, unique=True)
    project = models.ForeignKey(
        "core.Project", on_delete=models.PROTECT, related_name="stock_materials", null=True, blank=True,
    )
    name = models.CharField(max_length=255)
    description_key = models.CharField(max_length=64, blank=True, default="", db_index=True, editable=False)
    category = models.CharField(max_length=120, blank=True, default="")
    subcategory = models.CharField(max_length=120, blank=True, default="")
    item_type = models.CharField(max_length=120, blank=True, default="")
    is_supply = models.BooleanField("Insumo", default=False)
    brand = models.CharField(max_length=120, blank=True, default="")
    unit = models.ForeignKey("catalog.Unit", on_delete=models.PROTECT, related_name="stock_materials")
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["code"]

    def save(self, *args, **kwargs):
        from stock.material_matching import project_description_key

        self.description_key = project_description_key(self.name or "")
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            fields_set = set(update_fields)
            if "name" in fields_set:
                fields_set.add("description_key")
                kwargs["update_fields"] = list(fields_set)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class MaterialAlias(models.Model):
    material = models.ForeignKey("stock.Material", on_delete=models.CASCADE, related_name="aliases")
    alias = models.CharField(max_length=255)
    supplier = models.CharField(max_length=255, blank=True)
    normalized_alias = models.CharField(max_length=255, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["alias"]
        constraints = [
            models.UniqueConstraint(
                fields=["normalized_alias", "supplier"],
                name="uniq_material_alias_normalized_supplier",
            ),
        ]

    def __str__(self) -> str:
        if self.supplier:
            return f"{self.alias} ({self.supplier}) -> {self.material}"
        return f"{self.alias} -> {self.material}"

    def save(self, *args, **kwargs):
        from stock.purchase_import import normalize_description

        self.normalized_alias = normalize_description(self.alias)
        self.full_clean()
        super().save(*args, **kwargs)


class MaterialSupplierReference(models.Model):
    material = models.ForeignKey(Material, on_delete=models.CASCADE, related_name="supplier_references")
    supplier_document = models.CharField(
        "documento do fornecedor",
        max_length=14,
        validators=[RegexValidator(r"\A(?:[0-9]{11}|[0-9]{14})\Z")],
    )
    supplier_code = models.CharField("código do fornecedor", max_length=80)
    access_key = models.CharField(
        "chave da NF-e de referência",
        max_length=44,
        blank=True,
        default="",
        validators=[RegexValidator(r"\A[0-9]{44}\Z")],
    )
    quotation_number = models.CharField("número do orçamento de referência", max_length=40, blank=True, default="")
    item_number = models.PositiveIntegerField("item no documento de referência")

    class Meta:
        verbose_name = "referência de material do fornecedor"
        verbose_name_plural = "referências de materiais dos fornecedores"
        indexes = [models.Index(fields=["supplier_document", "supplier_code"], name="stock_supplier_reference_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(access_key="") ^ Q(quotation_number=""),
                name="stock_supplier_reference_has_one_source",
            ),
            models.UniqueConstraint(
                fields=["material", "access_key", "item_number"],
                condition=~Q(access_key=""),
                name="stock_unique_supplier_reference_item",
            ),
            models.UniqueConstraint(
                fields=["material", "supplier_document", "quotation_number", "item_number"],
                condition=~Q(quotation_number=""),
                name="stock_unique_supplier_quote_item",
            ),
        ]

    def clean(self):
        super().clean()
        if bool(self.access_key) == bool(self.quotation_number):
            raise ValidationError("Informe a chave da NF-e ou o número do orçamento de referência.")


class MaterialEapReference(models.Model):
    material = models.ForeignKey(Material, on_delete=models.CASCADE, related_name="eap_references")
    eap_code = models.CharField("código da EAP", max_length=40)
    stock_description = models.CharField("descrição na planilha de estoque", max_length=255)
    source_unit = models.CharField("unidade na EAP", max_length=40)
    description_key = models.CharField(max_length=64, db_index=True, editable=False)

    class Meta:
        verbose_name = "referência de material da EAP"
        verbose_name_plural = "referências de materiais da EAP"
        constraints = [
            models.UniqueConstraint(
                fields=["material", "eap_code", "description_key", "source_unit"],
                name="unique_material_eap_reference",
            ),
        ]


class MaterialUnitConversion(models.Model):
    material = models.ForeignKey(Material, on_delete=models.CASCADE, related_name="unit_conversions")
    source_unit = models.CharField("unidade no XML", max_length=40)
    normalized_source_unit = models.CharField(max_length=40, editable=False)
    target_unit = models.ForeignKey("catalog.Unit", verbose_name="unidade de estoque", on_delete=models.PROTECT)
    factor = models.DecimalField("fator multiplicador", max_digits=16, decimal_places=8)
    reason = models.CharField("justificativa da regra", max_length=255)
    is_active = models.BooleanField("ativa", default=True)

    class Meta:
        verbose_name = "conversão de unidade no recebimento"
        verbose_name_plural = "conversões de unidade no recebimento"
        constraints = [
            models.UniqueConstraint(
                fields=["material", "normalized_source_unit", "target_unit"],
                name="unique_receipt_material_conversion",
            ),
            models.CheckConstraint(condition=Q(factor__gt=0), name="receipt_conversion_factor_positive"),
        ]

    def __str__(self):
        return f"{self.material.code}: {self.source_unit} → {self.target_unit.code}"

    @property
    def review_token(self):
        return f"{self.pk}:{self.factor:f}"

    def clean(self):
        super().clean()
        from stock.purchase_import import normalize_description

        self.normalized_source_unit = normalize_description(self.source_unit)
        if not self.normalized_source_unit:
            raise ValidationError({"source_unit": "Informe uma unidade de origem válida."})
        if self.is_active and self.material_id and self.target_unit_id and self.target_unit_id != self.material.unit_id:
            raise ValidationError({"target_unit": "Use a unidade atual do cadastro do material."})
        if self.target_unit_id and self.normalized_source_unit in {
            normalize_description(self.target_unit.code),
            normalize_description(self.target_unit.name),
        }:
            raise ValidationError({"source_unit": "Informe uma unidade diferente da unidade de estoque."})
        if (
            self.material_id
            and self.target_unit_id
            and MaterialUnitConversion.objects.filter(
                material_id=self.material_id,
                normalized_source_unit=self.normalized_source_unit,
                target_unit_id=self.target_unit_id,
            )
            .exclude(pk=self.pk)
            .exists()
        ):
            raise ValidationError({"source_unit": "Já existe uma regra para esta unidade e material."})

    def save(self, *args, **kwargs):
        self.full_clean()
        if kwargs.get("update_fields") and "source_unit" in kwargs["update_fields"]:
            kwargs["update_fields"] = {*kwargs["update_fields"], "normalized_source_unit"}
        super().save(*args, **kwargs)
