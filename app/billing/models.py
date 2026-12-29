from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction


class WorkflowStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    FINALIZED = "FINALIZED", "Finalized"
    SENT = "SENT", "Sent"
    IN_REVIEW = "IN_REVIEW", "In review"
    AUTHORIZED = "AUTHORIZED", "Authorized"
    REJECTED = "REJECTED", "Rejected"
    CANCELLED = "CANCELLED", "Cancelled"


class FinancialStatus(models.TextChoices):
    OPEN = "OPEN", "Open"
    PARTIALLY_PAID = "PARTIALLY_PAID", "Partially paid"
    PAID = "PAID", "Paid"
    OVERDUE = "OVERDUE", "Overdue"


class MeasurementLineKind(models.TextChoices):
    CONTRACTED = "CONTRACTED", "Contracted"
    EXTRA = "EXTRA", "Extra"


class SettlementMethod(models.TextChoices):
    CASH = "CASH", "Cash"
    PIX = "PIX", "Pix"
    TRANSFER = "TRANSFER", "Transfer"
    BOLETO = "BOLETO", "Boleto"
    DESCONTO_BALAO = "DESCONTO_BALAO", "Desconto balao"
    DESCONTO_PARCELA = "DESCONTO_PARCELA", "Desconto parcela"


class SettlementStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    VOID = "VOID", "Void"


class MeasurementPeriod(models.Model):
    project = models.ForeignKey("core.Project", on_delete=models.CASCADE, related_name="measurement_periods")
    number = models.IntegerField()
    ref_month = models.DateField()
    start_date = models.DateField()
    end_date = models.DateField()
    due_date = models.DateField(
        "Data de vencimento",
        null=True,
        blank=True,
        db_index=True,
    )
    workflow_status = models.CharField(
        max_length=20,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.DRAFT,
    )
    financial_status = models.CharField(
        max_length=20,
        choices=FinancialStatus.choices,
        default=FinancialStatus.OPEN,
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finalized_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    in_review_at = models.DateTimeField(null=True, blank=True)
    authorized_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    sent_note = models.TextField(blank=True)
    review_note = models.TextField(blank=True)
    authorization_note = models.TextField(blank=True)
    rejection_reason = models.TextField(blank=True)
    cancellation_reason = models.TextField(blank=True)
    total_material_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0")
    )
    total_labor_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0")
    )
    total_total_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0")
    )
    total_indexed_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0")
    )
    index_code_snapshot = models.CharField(max_length=30, blank=True)
    index_base_month_snapshot = models.DateField(null=True, blank=True)
    index_ref_month_snapshot = models.DateField(null=True, blank=True)
    index_factor_snapshot = models.DecimalField(
        max_digits=14, decimal_places=6, default=Decimal("1.0")
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "number"], name="uniq_measurement_project_number"),
        ]
        ordering = ["project_id", "number"]

    def __str__(self) -> str:
        return f"{self.project.name} - M{self.number}"

    SNAPSHOT_FIELDS = (
        "total_material_snapshot",
        "total_labor_snapshot",
        "total_total_snapshot",
        "total_indexed_snapshot",
        "index_code_snapshot",
        "index_base_month_snapshot",
        "index_ref_month_snapshot",
        "index_factor_snapshot",
    )

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "Data final deve ser maior ou igual a data inicial."})

        if not self.pk:
            return

        previous = MeasurementPeriod.objects.filter(pk=self.pk).first()
        if not previous:
            return

        if previous.workflow_status != WorkflowStatus.DRAFT:
            changed_fields = [
                field
                for field in self.SNAPSHOT_FIELDS
                if getattr(previous, field) != getattr(self, field)
            ]
            if changed_fields:
                raise ValidationError(
                    "Snapshots nao podem ser alterados apos sair de DRAFT."
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class MeasurementWorkflowHistory(models.Model):
    period = models.ForeignKey(
        "billing.MeasurementPeriod",
        on_delete=models.CASCADE,
        related_name="workflow_history",
    )
    from_status = models.CharField(max_length=20, choices=WorkflowStatus.choices)
    to_status = models.CharField(max_length=20, choices=WorkflowStatus.choices)
    note = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="measurement_workflow_changes",
    )
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at", "-id"]

    def __str__(self) -> str:
        return f"{self.period} - {self.from_status} -> {self.to_status}"


class MeasurementLine(models.Model):
    period = models.ForeignKey(
        "billing.MeasurementPeriod", on_delete=models.CASCADE, related_name="lines"
    )
    location = models.ForeignKey(
        "core.ProjectLocation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="measurement_lines",
    )
    line_kind = models.CharField(max_length=20, choices=MeasurementLineKind.choices)
    item = models.ForeignKey(
        "catalog.BudgetItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="measurement_lines",
    )
    generated_from_line = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="generated_lines",
    )
    extra_description = models.CharField(max_length=255, blank=True)
    extra_unit = models.ForeignKey(
        "catalog.Unit",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="extra_measurement_lines",
    )
    extra_pu_material = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0"))
    extra_pu_labor = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0"))
    qty_period = models.DecimalField(max_digits=14, decimal_places=3)
    excess_qty = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0"))
    excess_justification = models.TextField(blank=True)
    justification = models.TextField(blank=True)
    application_reference = models.CharField(
        "Referencia da aplicacao",
        max_length=150,
        blank=True,
        db_index=True,
    )
    note = models.CharField(max_length=255, blank=True)
    is_generated_additional = models.BooleanField(default=False)
    use_additional_materials = models.BooleanField(default=False)
    additional_materials_base_qty = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        default=Decimal("0"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["period", "item"], name="idx_measure_line_period_item"),
        ]

    def __str__(self) -> str:
        return f"{self.period} - {self.line_kind}"

    def clean(self):
        super().clean()

        if not self.period_id:
            return

        period_status = (
            MeasurementPeriod.objects.filter(pk=self.period_id)
            .values_list("workflow_status", flat=True)
            .first()
        )
        if period_status != WorkflowStatus.DRAFT:
            raise ValidationError("Linhas so podem ser editadas em periodos DRAFT.")

        if self.qty_period is not None and self.qty_period < 0:
            raise ValidationError("qty_period deve ser >= 0.")

        if self.additional_materials_base_qty is not None and self.additional_materials_base_qty < 0:
            raise ValidationError("additional_materials_base_qty deve ser >= 0.")

        if self.generated_from_line_id and self.generated_from_line_id == self.pk:
            raise ValidationError("generated_from_line nao pode apontar para a propria linha.")

        if self.line_kind == MeasurementLineKind.CONTRACTED and not self.item_id:
            raise ValidationError("Linhas CONTRACTED exigem item.")
        if self.item_id and self.item.project_id != self.period.project_id:
            raise ValidationError("O item selecionado deve pertencer a mesma obra da medicao.")
        if self.location_id and self.location.project_id != self.period.project_id:
            raise ValidationError("A localizacao selecionada deve pertencer a mesma obra da medicao.")
        if self.item_id and self.item.is_supply:
            if not self.item.discipline_id:
                raise ValidationError("Informe a disciplina do insumo no item da EAP.")
            if not self.location_id:
                raise ValidationError("Selecione uma localização da obra para o insumo.")
            if self.application_reference or self.is_generated_additional or self.use_additional_materials:
                raise ValidationError("Lance o insumo diretamente por disciplina e localização.")
            from stock.models import ProjectStockSettings

            if not ProjectStockSettings.objects.filter(project_id=self.period.project_id).exists():
                raise ValidationError("Ative a integração com medições no Estoque da obra para lançar insumos.")
        if (
            self.line_kind == MeasurementLineKind.CONTRACTED
            and self.excess_qty is not None
            and self.excess_qty > 0
            and not (self.excess_justification or "").strip()
        ):
            raise ValidationError("Justificativa do excedente e obrigatoria.")

        if self.line_kind == MeasurementLineKind.EXTRA:
            if not self.extra_description:
                raise ValidationError("Linhas EXTRA exigem descricao.")
            if not self.extra_unit_id:
                raise ValidationError("Linhas EXTRA exigem unidade.")
            if self.extra_pu_material is not None and self.extra_pu_material < 0:
                raise ValidationError("extra_pu_material deve ser >= 0.")
            if self.extra_pu_labor is not None and self.extra_pu_labor < 0:
                raise ValidationError("extra_pu_labor deve ser >= 0.")

        if self.is_generated_additional:
            if self.line_kind != MeasurementLineKind.CONTRACTED:
                raise ValidationError("Linhas geradas devem ser CONTRACTED.")
            if self.additional_materials_base_qty != Decimal("0"):
                raise ValidationError("Linhas geradas nao podem manter additional_materials_base_qty.")
            if self.use_additional_materials:
                raise ValidationError("Linhas geradas nao usam use_additional_materials.")
        elif self.generated_from_line_id:
            raise ValidationError("Somente linhas geradas podem ter generated_from_line.")

        if self.pk and self.histories.filter(stock_allocations__isnull=False).exists():
            original = MeasurementLine.objects.get(pk=self.pk)
            if (self.item_id, self.location_id, self.extra_unit_id, self.extra_description) != (
                original.item_id, original.location_id, original.extra_unit_id, original.extra_description,
            ):
                raise ValidationError("Desvincule as saídas de estoque antes de alterar o item ou o local da medição.")

        if not self.is_generated_additional and self.additional_materials_base_qty > (self.qty_period or Decimal("0")):
            raise ValidationError("additional_materials_base_qty nao pode exceder qty_period.")

    def save(self, *args, **kwargs):
        user = kwargs.pop("stock_user", None)
        sync_stock = kwargs.pop("sync_stock", True)
        from stock.measurement_posting import synchronize_measurement_stock

        with transaction.atomic():
            if self.period_id:
                MeasurementPeriod.objects.select_for_update().get(pk=self.period_id)
            previous_quantity = (
                MeasurementLine.objects.filter(pk=self.pk).values_list("qty_period", flat=True).first() if self.pk else None
            )
            self.full_clean()
            super().save(*args, **kwargs)
            if sync_stock:
                synchronize_measurement_stock(self, user=user, previous_quantity=previous_quantity)

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            period = MeasurementPeriod.objects.select_for_update().get(pk=self.period_id)
            if period.workflow_status != WorkflowStatus.DRAFT:
                raise ValidationError("Linhas so podem ser removidas em periodos DRAFT.")
            if self.histories.filter(stock_allocations__isnull=False).exists():
                raise ValidationError("Desvincule as saídas de estoque antes de excluir esta linha.")
            should_rebuild_generated = (
                self.line_kind == MeasurementLineKind.CONTRACTED and not self.is_generated_additional
            )
            super().delete(*args, **kwargs)
            if should_rebuild_generated:
                from billing.services.measurement_lines import rebuild_generated_additional_lines

                rebuild_generated_additional_lines(period=period)


class MeasurementLineHistory(models.Model):
    line = models.ForeignKey(
        "billing.MeasurementLine",
        on_delete=models.CASCADE,
        related_name="histories",
    )
    quantity_added = models.DecimalField(max_digits=14, decimal_places=3)
    application_date = models.DateField()
    application_reference = models.CharField(
        "Referencia da aplicacao",
        max_length=150,
        blank=True,
        db_index=True,
    )
    note = models.TextField(blank=True)
    source_line = models.ForeignKey(
        "billing.MeasurementLine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_history_entries",
    )
    source_rdo_entry = models.ForeignKey(
        "rdo.DailyWorkMaterialEntry",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="measurement_line_histories",
    )
    source_item_snapshot = models.CharField(max_length=255, blank=True)
    is_generated_additional_entry = models.BooleanField(default=False)
    additional_materials_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        default=Decimal("0"),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="measurement_line_histories",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-application_date", "-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["line", "source_rdo_entry"],
                condition=models.Q(source_rdo_entry__isnull=False),
                name="uniq_measure_history_line_rdo_entry",
            ),
        ]
        indexes = [
            models.Index(fields=["line", "application_date"], name="idx_measure_history_line_app"),
        ]

    def __str__(self) -> str:
        return f"{self.line_id} - {self.quantity_added}"

    def clean(self):
        super().clean()

        if self.quantity_added is None or self.quantity_added <= 0:
            raise ValidationError("quantity_added deve ser > 0.")

        if not self.application_date:
            raise ValidationError("application_date e obrigatoria.")
        if self.line_id and self.line.item_id and self.line.item.is_supply:
            if self.application_reference or self.additional_materials_quantity or self.is_generated_additional_entry:
                raise ValidationError("O lançamento de insumo usa a disciplina e a localização da linha medida.")

        if self.is_generated_additional_entry and not self.source_item_snapshot:
            raise ValidationError("Entradas geradas exigem source_item_snapshot.")

        if self.additional_materials_quantity is None or self.additional_materials_quantity < 0:
            raise ValidationError("additional_materials_quantity deve ser >= 0.")

        if self.additional_materials_quantity > self.quantity_added:
            raise ValidationError("additional_materials_quantity nao pode exceder quantity_added.")

        if self.is_generated_additional_entry and self.additional_materials_quantity > 0:
            raise ValidationError("Entradas geradas nao podem manter additional_materials_quantity.")

        if self.source_rdo_entry_id:
            if self.is_generated_additional_entry:
                raise ValidationError("Entradas geradas nao podem referenciar apontamento de RDO.")
            if self.line_id and self.source_rdo_entry.daily_log.project_id != self.line.period.project_id:
                raise ValidationError("O apontamento de RDO deve pertencer a mesma obra da medicao.")

        if self.pk:
            allocated = self.stock_allocations.aggregate(total=models.Sum("measured_quantity"))["total"]
            if allocated is not None and self.quantity_added < allocated:
                raise ValidationError("A quantidade está abaixo das saídas vinculadas. Revise os vínculos primeiro.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class PredefinedEnvironment(models.Model):
    project = models.ForeignKey(
        "core.Project",
        on_delete=models.CASCADE,
        related_name="predefined_environments",
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "name"], name="uniq_predef_env_project_name"),
        ]
        ordering = ["project_id", "name"]

    def __str__(self) -> str:
        return self.name

    def clean(self):
        super().clean()
        self.name = " ".join((self.name or "").strip().split())
        if not self.project_id or not self.name:
            return

        normalized_name = self.name.casefold()
        duplicate_qs = PredefinedEnvironment.objects.filter(project_id=self.project_id).exclude(pk=self.pk)
        if any(" ".join(env.name.strip().split()).casefold() == normalized_name for env in duplicate_qs):
            raise ValidationError("Ja existe um ambiente predefinido com este nome nesta obra.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class PredefinedEnvironmentDiscipline(models.Model):
    environment = models.ForeignKey(
        "billing.PredefinedEnvironment",
        on_delete=models.CASCADE,
        related_name="disciplines",
    )
    discipline = models.ForeignKey(
        "catalog.Discipline",
        on_delete=models.PROTECT,
        related_name="predefined_environment_disciplines",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["environment", "discipline"],
                name="uniq_predef_env_discipline",
            ),
        ]
        ordering = ["environment_id", "discipline__name", "id"]

    def __str__(self) -> str:
        return f"{self.environment} - {self.discipline}"

    def clean(self):
        super().clean()
        if self.discipline_id and not self.discipline.is_active:
            raise ValidationError("A disciplina selecionada esta inativa.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class PredefinedEnvironmentMaterial(models.Model):
    environment_discipline = models.ForeignKey(
        "billing.PredefinedEnvironmentDiscipline",
        on_delete=models.CASCADE,
        related_name="materials",
    )
    item = models.ForeignKey(
        "catalog.BudgetItem",
        on_delete=models.PROTECT,
        related_name="predefined_environment_materials",
    )
    default_quantity = models.DecimalField(max_digits=14, decimal_places=3)
    order_index = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["environment_discipline", "item"],
                name="uniq_predef_env_material_item",
            ),
        ]
        ordering = ["environment_discipline_id", "order_index", "item__eap_code", "id"]

    def __str__(self) -> str:
        return f"{self.environment_discipline} - {self.item}"

    def clean(self):
        super().clean()
        if self.default_quantity is None or self.default_quantity <= 0:
            raise ValidationError("A quantidade padrao deve ser maior que zero.")

        if not self.environment_discipline_id or not self.item_id:
            return

        if self.item.is_supply:
            raise ValidationError("Lance o insumo diretamente por disciplina e localização.")
        project_id = self.environment_discipline.environment.project_id
        if self.item.project_id != project_id:
            raise ValidationError("O material padrao deve pertencer a mesma obra do ambiente.")
        if self.item.discipline_id != self.environment_discipline.discipline_id:
            raise ValidationError("O material padrao deve pertencer a disciplina selecionada.")
        if not self.item.is_active:
            raise ValidationError("O material selecionado esta inativo.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class MeasurementSettlement(models.Model):
    period = models.ForeignKey(
        "billing.MeasurementPeriod", on_delete=models.CASCADE, related_name="settlements"
    )
    event_date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    method = models.CharField(max_length=20, choices=SettlementMethod.choices)
    reference = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=10,
        choices=SettlementStatus.choices,
        default=SettlementStatus.ACTIVE,
    )
    void_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["period_id", "event_date", "id"]

    def __str__(self) -> str:
        return f"{self.period} - {self.amount}"

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= 0:
            raise ValidationError({"amount": "O valor do pagamento/abatimento deve ser maior que zero."})

        if not self.period_id:
            return

        period_status = (
            MeasurementPeriod.objects.filter(pk=self.period_id)
            .values_list("workflow_status", flat=True)
            .first()
        )
        if period_status in {WorkflowStatus.DRAFT, WorkflowStatus.CANCELLED}:
            raise ValidationError(
                "Pagamentos/abatimentos so podem ser registrados apos a finalizacao da medicao (e fora de CANCELLED)."
            )

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if self.period_id:
                MeasurementPeriod.objects.select_for_update().get(pk=self.period_id)
            self.full_clean()
            super().save(*args, **kwargs)
            from billing.services.measurement_calc import update_financial_status

            update_financial_status(self.period_id)

    def delete(self, *args, **kwargs):
        period_id = self.period_id
        with transaction.atomic():
            if period_id:
                MeasurementPeriod.objects.select_for_update().get(pk=period_id)
            super().delete(*args, **kwargs)
            from billing.services.measurement_calc import update_financial_status

            update_financial_status(period_id)
