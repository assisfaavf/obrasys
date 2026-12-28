from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html

from stock.forms import QuickStockTransferForm, StockMovementAdminForm
from stock.initial_import import cancel_initial_stock_import, confirm_initial_stock_import, parse_initial_stock_file
from stock.models import (
    InitialStockImport,
    InitialStockImportItem,
    Material,
    MaterialAlias,
    MaterialSupplierReference,
    MaterialUnitConversion,
    StockBalance,
    StockImport,
    StockImportItem,
    StockLocation,
    StockMovement,
    StockTransferImport,
    StockTransferImportItem,
)
from stock.purchase_import import cancel_stock_import, confirm_stock_import, parse_stock_import_file
from stock.services import calculate_balance_after, register_stock_movement
from stock.stock_transfer import transfer_stock_between_locations
from stock.transfer_import import (
    cancel_stock_transfer_import,
    confirm_stock_transfer_import,
    parse_stock_transfer_file,
    prepare_stock_transfer_items,
)


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "project", "category", "subcategory", "item_type", "is_supply", "brand", "unit", "is_active", "updated_at")
    list_filter = ("is_active", "project", "is_supply", "unit", "category", "subcategory", "item_type")
    list_select_related = ("project", "unit")
    search_fields = ("code", "name", "brand", "category", "subcategory", "item_type", "description")
    ordering = ("code",)


@admin.register(MaterialAlias)
class MaterialAliasAdmin(admin.ModelAdmin):
    list_display = ("alias", "supplier", "material", "created_at")
    list_filter = ("supplier",)
    search_fields = ("alias", "supplier", "material__code", "material__name")
    ordering = ("alias",)
    readonly_fields = ("normalized_alias", "created_at")


@admin.register(MaterialUnitConversion)
class MaterialUnitConversionAdmin(admin.ModelAdmin):
    list_display = ("material", "source_unit", "target_unit", "factor", "is_active")
    list_filter = ("is_active", "material__project", "target_unit")
    list_select_related = ("material", "target_unit")
    search_fields = ("material__code", "material__name", "source_unit")
    autocomplete_fields = ("material",)


@admin.register(MaterialSupplierReference)
class MaterialSupplierReferenceAdmin(admin.ModelAdmin):
    list_display = ("supplier_document", "supplier_code", "material", "reference_document", "item_number")
    list_filter = ("material__project",)
    list_select_related = ("material",)
    search_fields = ("supplier_document", "supplier_code", "material__name", "access_key", "quotation_number")
    autocomplete_fields = ("material",)

    @admin.display(description="Documento de referência")
    def reference_document(self, reference):
        if reference.quotation_number:
            return f"Orçamento {reference.quotation_number}"
        return f"NF-e {reference.access_key}"


@admin.register(StockLocation)
class StockLocationAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "location_type", "project", "application_issues_enabled", "is_active", "updated_at")
    list_filter = ("location_type", "project", "is_active", "application_issues_enabled")
    search_fields = ("code", "name", "project__name")
    ordering = ("location_type", "code")


@admin.register(StockBalance)
class StockBalanceAdmin(admin.ModelAdmin):
    list_display = ("material", "location", "quantity", "updated_at")
    list_filter = ("location__location_type", "location__project")
    search_fields = ("material__code", "material__name", "location__code", "location__name")
    ordering = ("location", "material")
    readonly_fields = ("material", "location", "quantity", "updated_at")
    actions = ("quick_transfer_selected_balance",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        if obj and request.method == "POST":
            return False
        return super().has_change_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        if not request.user.has_perm("stock.add_stockmovement"):
            actions.pop("quick_transfer_selected_balance", None)
        return actions

    def save_model(self, request, obj, form, change):
        raise PermissionDenied("Saldos de estoque sao atualizados exclusivamente por movimentacoes.")

    def get_urls(self):
        custom_urls = [
            path(
                "<int:balance_id>/quick-transfer/",
                self.admin_site.admin_view(self.quick_transfer_view),
                name="stock_stockbalance_quick_transfer",
            ),
        ]
        return custom_urls + super().get_urls()

    @admin.action(description="Transferir saldo selecionado")
    def quick_transfer_selected_balance(self, request, queryset):
        if not request.user.has_perm("stock.add_stockmovement"):
            raise PermissionDenied("Sem permissao para transferir saldo de estoque.")
        if queryset.count() != 1:
            self.message_user(request, "Selecione exatamente um saldo para transferir.", messages.ERROR)
            return None
        balance = queryset.select_related("material__unit", "location").get()
        return redirect("admin:stock_stockbalance_quick_transfer", balance_id=balance.pk)

    def quick_transfer_view(self, request, balance_id):
        if not request.user.has_perm("stock.add_stockmovement"):
            raise PermissionDenied("Sem permissao para transferir saldo de estoque.")
        balance = get_object_or_404(
            StockBalance.objects.select_related("material__unit", "location"),
            pk=balance_id,
        )
        if request.method == "POST":
            form = QuickStockTransferForm(request.POST, stock_balance=balance)
            if form.is_valid():
                try:
                    movement = transfer_stock_between_locations(
                        material=balance.material,
                        origin=balance.location,
                        destination=form.cleaned_data["destination"],
                        quantity=form.cleaned_data["quantity"],
                        note=form.cleaned_data.get("note", ""),
                        user=request.user,
                    )
                    self.message_user(
                        request,
                        f"Transferencia {movement.id} criada para {balance.material}.",
                        messages.SUCCESS,
                    )
                    return redirect(reverse("admin:stock_stockbalance_changelist"))
                except ValidationError as exc:
                    form.add_error(None, exc)
        else:
            form = QuickStockTransferForm(stock_balance=balance)

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Transferir saldo selecionado",
            "form": form,
            "balance": balance,
        }
        return TemplateResponse(request, "admin/stock/stockbalance/quick_transfer.html", context)


class _ConfirmedReadOnlyInlineMixin:
    classes = ("stock-import-inline",)

    def _is_parent_confirmed(self, obj):
        return bool(obj and getattr(obj, "status", None) == "CONFIRMED")

    def has_add_permission(self, request, obj=None):
        if self._is_parent_confirmed(obj):
            return False
        return super().has_add_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        if self._is_parent_confirmed(obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if self._is_parent_confirmed(obj):
            return False
        return super().has_delete_permission(request, obj)

    @admin.display(description="Mensagem / Erro")
    def error_message_display(self, obj):
        if obj and obj.error_message:
            return format_html('<span class="stock-inline-error">{}</span>', obj.error_message)
        return "-"


class InitialStockImportItemInline(_ConfirmedReadOnlyInlineMixin, admin.TabularInline):
    model = InitialStockImportItem
    extra = 0
    autocomplete_fields = ("material",)
    fields = (
        "row_number",
        "spreadsheet_item_summary",
        "material",
        "confirmed_quantity",
        "status",
        "planned_action",
        "error_message_display",
        "stock_movement",
    )
    readonly_fields = (
        "row_number",
        "spreadsheet_item_summary",
        "planned_action",
        "error_message_display",
        "stock_movement",
    )

    @admin.display(description="Item da planilha")
    def spreadsheet_item_summary(self, obj):
        if not obj:
            return "-"
        meta_parts = []
        if obj.original_brand:
            meta_parts.append(f"Marca: {obj.original_brand}")
        if obj.original_category:
            meta_parts.append(obj.original_category)
        if obj.original_unit or obj.raw_quantity:
            meta_parts.append(f"Planilha: {obj.raw_quantity or '-'} {obj.original_unit or ''}".strip())
        meta = " | ".join(meta_parts)
        return format_html(
            '{}{}<span class="stock-inline-item-meta">{}</span>',
            format_html('<span class="stock-inline-item-code">{}</span>', obj.original_code) if obj.original_code else "",
            format_html('<span class="stock-inline-item-desc">{}</span>', obj.original_description or "-"),
            meta or "-",
        )


class StockImportItemInline(_ConfirmedReadOnlyInlineMixin, admin.TabularInline):
    model = StockImportItem
    extra = 0
    autocomplete_fields = ("material",)
    fields = (
        "row_number",
        "spreadsheet_item_summary",
        "prices_display",
        "material",
        "confirmed_quantity",
        "status",
        "error_message_display",
        "manual_adjustment",
        "note",
        "stock_movement",
    )
    readonly_fields = (
        "row_number",
        "spreadsheet_item_summary",
        "prices_display",
        "error_message_display",
        "stock_movement",
    )

    @admin.display(description="Item da planilha")
    def spreadsheet_item_summary(self, obj):
        if not obj:
            return "-"
        meta_parts = []
        if obj.supplier_code:
            meta_parts.append(f"Forn.: {obj.supplier_code}")
        if obj.original_brand:
            meta_parts.append(f"Marca: {obj.original_brand}")
        if obj.raw_quantity or obj.original_unit:
            meta_parts.append(f"Planilha: {obj.raw_quantity or '-'} {obj.original_unit or ''}".strip())
        meta = " | ".join(meta_parts)
        return format_html(
            '{}{}<span class="stock-inline-item-meta">{}</span>',
            format_html('<span class="stock-inline-item-code">{}</span>', obj.original_code) if obj.original_code else "",
            format_html('<span class="stock-inline-item-desc">{}</span>', obj.original_description or "-"),
            meta or "-",
        )

    @admin.display(description="Valores")
    def prices_display(self, obj):
        if not obj or (obj.unit_price is None and obj.total_price is None):
            return "-"
        unit_txt = f"Unit.: {obj.unit_price}" if obj.unit_price is not None else ""
        total_txt = f"Total: {obj.total_price}" if obj.total_price is not None else ""
        if unit_txt and total_txt:
            return format_html("{}<br><span class=\"stock-inline-item-meta\">{}</span>", unit_txt, total_txt)
        return unit_txt or total_txt


class StockTransferImportItemInline(_ConfirmedReadOnlyInlineMixin, admin.TabularInline):
    model = StockTransferImportItem
    extra = 0
    autocomplete_fields = ("material",)
    fields = (
        "row_number",
        "spreadsheet_item_summary",
        "material",
        "available_with_unit",
        "confirmed_quantity",
        "status",
        "error_message_display",
        "note",
        "transfer_movement",
    )
    readonly_fields = (
        "row_number",
        "spreadsheet_item_summary",
        "available_with_unit",
        "error_message_display",
        "transfer_movement",
    )

    @admin.display(description="Item da planilha")
    def spreadsheet_item_summary(self, obj):
        if not obj:
            return "-"
        meta_parts = []
        if obj.original_brand:
            meta_parts.append(f"Marca: {obj.original_brand}")
        if obj.raw_quantity or obj.original_unit:
            meta_parts.append(f"Planilha: {obj.raw_quantity or '-'} {obj.original_unit or ''}".strip())
        meta = " | ".join(meta_parts)
        return format_html(
            '{}{}<span class="stock-inline-item-meta">{}</span>',
            format_html('<span class="stock-inline-item-code">{}</span>', obj.original_code) if obj.original_code else "",
            format_html('<span class="stock-inline-item-desc">{}</span>', obj.original_description or "-"),
            meta or "-",
        )

    @admin.display(description="Saldo origem")
    def available_with_unit(self, obj):
        if not obj or obj.available_quantity is None:
            return "-"
        unit_code = obj.material.unit.code if obj.material_id else (obj.original_unit or "")
        return f"{obj.available_quantity} {unit_code}".strip()

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("material", "material__unit")


@admin.register(InitialStockImport)
class InitialStockImportAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "destination_location",
        "status",
        "total_rows",
        "total_materials_created",
        "total_materials_updated",
        "total_movements_created",
        "created_at",
    )
    list_filter = ("status", "destination_location")
    search_fields = ("note", "destination_location__name")
    ordering = ("-created_at", "-id")
    readonly_fields = (
        "status",
        "created_by",
        "created_at",
        "updated_at",
        "confirmed_at",
        "total_rows",
        "total_materials_created",
        "total_materials_updated",
        "total_movements_created",
    )
    inlines = [InitialStockImportItemInline]
    actions = ("parse_selected_imports", "confirm_selected_imports", "cancel_selected_imports")

    class Media:
        css = {"all": ("stock/admin_stock_import_inline.css",)}

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and obj.status == "CONFIRMED":
            fields.extend(["original_file", "destination_location", "note"])
        return tuple(dict.fromkeys(fields))

    def save_model(self, request, obj, form, change):
        if not change and request.user.is_authenticated:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        if not change:
            try:
                created = parse_initial_stock_file(obj)
                self.message_user(request, f"Arquivo lido: {len(created)} itens para conferencia.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, "; ".join(exc.messages), messages.ERROR)

    @admin.action(description="Processar/reprocessar arquivo de carga inicial")
    def parse_selected_imports(self, request, queryset):
        for import_batch in queryset:
            try:
                created = parse_initial_stock_file(import_batch)
                self.message_user(request, f"Carga {import_batch.id}: {len(created)} itens lidos.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, f"Carga {import_batch.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Confirmar carga inicial de estoque")
    def confirm_selected_imports(self, request, queryset):
        for import_batch in queryset:
            try:
                result = confirm_initial_stock_import(import_batch, user=request.user)
                self.message_user(
                    request,
                    (
                        f"Carga {import_batch.id}: {result['materials_created']} materiais criados, "
                        f"{result['materials_updated']} atualizados, "
                        f"{result['movements_created']} entradas iniciais."
                    ),
                    messages.SUCCESS,
                )
            except ValidationError as exc:
                self.message_user(request, f"Carga {import_batch.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Cancelar carga inicial antes da confirmacao")
    def cancel_selected_imports(self, request, queryset):
        for import_batch in queryset:
            try:
                cancel_initial_stock_import(import_batch)
                self.message_user(request, f"Carga {import_batch.id}: cancelada.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, f"Carga {import_batch.id}: {'; '.join(exc.messages)}", messages.ERROR)


@admin.register(StockImport)
class StockImportAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "supplier",
        "destination_location",
        "project",
        "status",
        "total_rows",
        "total_valid_items",
        "total_error_items",
        "total_movements_created",
        "received_at",
        "created_at",
    )
    list_filter = ("status", "destination_location__location_type", "project")
    search_fields = ("supplier", "note", "destination_location__name", "project__name")
    ordering = ("-created_at", "-id")
    readonly_fields = (
        "status",
        "created_by",
        "created_at",
        "updated_at",
        "processed_at",
        "confirmed_at",
        "total_rows",
        "total_valid_items",
        "total_error_items",
        "total_movements_created",
    )
    inlines = [StockImportItemInline]
    actions = ("parse_selected_imports", "confirm_selected_imports", "cancel_selected_imports")

    class Media:
        css = {"all": ("stock/admin_stock_import_inline.css",)}

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and obj.status == "CONFIRMED":
            fields.extend(["original_file", "supplier", "destination_location", "project", "received_at", "note"])
        return tuple(dict.fromkeys(fields))

    def save_model(self, request, obj, form, change):
        if not change and request.user.is_authenticated:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        if not change:
            try:
                parse_stock_import_file(obj)
                self.message_user(request, "Arquivo lido e itens criados para conferencia.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, "; ".join(exc.messages), messages.ERROR)

    @admin.action(description="Ler/reler arquivo e gerar itens para conferencia")
    def parse_selected_imports(self, request, queryset):
        for import_batch in queryset:
            try:
                created = parse_stock_import_file(import_batch)
                self.message_user(
                    request,
                    f"Importacao {import_batch.id}: {len(created)} itens lidos.",
                    messages.SUCCESS,
                )
            except ValidationError as exc:
                self.message_user(request, f"Importacao {import_batch.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Confirmar entrada de estoque")
    def confirm_selected_imports(self, request, queryset):
        for import_batch in queryset:
            try:
                confirmed = confirm_stock_import(import_batch, user=request.user)
                self.message_user(
                    request,
                    f"Importacao {import_batch.id}: {len(confirmed)} entradas geradas.",
                    messages.SUCCESS,
                )
            except ValidationError as exc:
                self.message_user(request, f"Importacao {import_batch.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Cancelar importacao antes da confirmacao")
    def cancel_selected_imports(self, request, queryset):
        for import_batch in queryset:
            try:
                cancel_stock_import(import_batch)
                self.message_user(request, f"Importacao {import_batch.id}: cancelada.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, f"Importacao {import_batch.id}: {'; '.join(exc.messages)}", messages.ERROR)


@admin.register(StockTransferImport)
class StockTransferImportAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "origin_location",
        "destination_location",
        "status",
        "total_rows",
        "total_valid_items",
        "total_error_items",
        "total_transferred_items",
        "created_at",
    )
    list_filter = ("status", "origin_location", "destination_location")
    search_fields = ("note", "origin_location__name", "destination_location__name")
    ordering = ("-created_at", "-id")
    readonly_fields = (
        "status",
        "created_by",
        "created_at",
        "processed_at",
        "confirmed_at",
        "updated_at",
        "total_rows",
        "total_valid_items",
        "total_error_items",
        "total_transferred_items",
    )
    inlines = [StockTransferImportItemInline]
    actions = (
        "parse_selected_transfers",
        "revalidate_selected_transfers",
        "confirm_selected_transfers",
        "cancel_selected_transfers",
    )

    class Media:
        css = {"all": ("stock/admin_stock_import_inline.css",)}

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj and obj.status == "CONFIRMED":
            fields.extend(["original_file", "origin_location", "destination_location", "note"])
        return tuple(dict.fromkeys(fields))

    def save_model(self, request, obj, form, change):
        if not change and request.user.is_authenticated:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        if not change:
            try:
                created = parse_stock_transfer_file(obj)
                self.message_user(request, f"Arquivo lido: {len(created)} itens para conferencia.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, "; ".join(exc.messages), messages.ERROR)

    @admin.action(description="Processar/reprocessar planilha de transferencia")
    def parse_selected_transfers(self, request, queryset):
        for transfer_import in queryset:
            try:
                created = parse_stock_transfer_file(transfer_import)
                self.message_user(request, f"Transferencia {transfer_import.id}: {len(created)} itens lidos.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, f"Transferencia {transfer_import.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Revalidar itens da transferencia")
    def revalidate_selected_transfers(self, request, queryset):
        for transfer_import in queryset:
            try:
                items = prepare_stock_transfer_items(transfer_import)
                self.message_user(request, f"Transferencia {transfer_import.id}: {len(items)} itens revalidados.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, f"Transferencia {transfer_import.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Confirmar transferencia importada")
    def confirm_selected_transfers(self, request, queryset):
        for transfer_import in queryset:
            try:
                confirmed = confirm_stock_transfer_import(transfer_import, user=request.user)
                self.message_user(
                    request,
                    f"Transferencia {transfer_import.id}: {len(confirmed)} itens transferidos.",
                    messages.SUCCESS,
                )
            except ValidationError as exc:
                self.message_user(request, f"Transferencia {transfer_import.id}: {'; '.join(exc.messages)}", messages.ERROR)

    @admin.action(description="Cancelar transferencia antes da confirmacao")
    def cancel_selected_transfers(self, request, queryset):
        for transfer_import in queryset:
            try:
                cancel_stock_transfer_import(transfer_import)
                self.message_user(request, f"Transferencia {transfer_import.id}: cancelada.", messages.SUCCESS)
            except ValidationError as exc:
                self.message_user(request, f"Transferencia {transfer_import.id}: {'; '.join(exc.messages)}", messages.ERROR)


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    form = StockMovementAdminForm
    list_display = (
        "material",
        "location",
        "target_location",
        "movement_type",
        "quantity",
        "balance_after",
        "occurred_at",
        "created_by",
    )
    list_filter = ("movement_type", "location__location_type", "location__project")
    search_fields = ("material__code", "material__name", "location__code", "note", "created_by__username")
    ordering = ("-occurred_at", "-id")
    readonly_fields = ("balance_after", "occurred_at", "created_by")

    class Media:
        css = {"all": ("stock/admin_stock_movement.css",)}
        js = ("stock/admin_stock_movement.js",)

    def get_urls(self):
        custom_urls = [
            path(
                "available-balance/",
                self.admin_site.admin_view(self.available_balance_view),
                name="stock_stockmovement_available_balance",
            ),
        ]
        return custom_urls + super().get_urls()

    def get_fields(self, request, obj=None):
        if obj:
            return (
                "material",
                "location",
                "target_location",
                "movement_type",
                "quantity",
                "balance_after",
                "note",
                "occurred_at",
                "created_by",
            )
        return (
            "material",
            "location",
            "target_location",
            "movement_type",
            "quantity",
            "available_quantity",
            "balance_after_display",
            "note",
        )

    def has_change_permission(self, request, obj=None):
        if obj and request.method == "POST":
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def save_model(self, request, obj, form, change):
        if change:
            raise PermissionDenied("Movimentacoes de estoque nao podem ser alteradas depois de criadas.")

        movement = register_stock_movement(
            material=form.cleaned_data["material"],
            location=form.cleaned_data["location"],
            target_location=form.cleaned_data.get("target_location"),
            movement_type=form.cleaned_data["movement_type"],
            quantity=form.cleaned_data["quantity"],
            note=form.cleaned_data.get("note", ""),
            created_by=request.user if request.user.is_authenticated else None,
        )
        obj.pk = movement.pk
        obj.id = movement.id
        obj.balance_after = movement.balance_after
        obj.created_by = movement.created_by
        obj.occurred_at = movement.occurred_at

    def available_balance_view(self, request):
        if not (
            request.user.has_perm("stock.view_stockbalance")
            or request.user.has_perm("stock.add_stockmovement")
        ):
            raise PermissionDenied("Sem permissao para consultar saldo disponivel.")

        try:
            material_id = int(request.GET.get("material") or 0)
            location_id = int(request.GET.get("location") or 0)
        except (TypeError, ValueError):
            material_id = 0
            location_id = 0
        movement_type = request.GET.get("movement_type") or ""
        quantity_value = request.GET.get("quantity") or "0"

        quantity = 0
        if material_id > 0 and location_id > 0:
            quantity = (
                StockBalance.objects.filter(material_id=material_id, location_id=location_id)
                .values_list("quantity", flat=True)
                .first()
            ) or 0

        balance_after = quantity
        if movement_type and quantity_value:
            try:
                balance_after = calculate_balance_after(
                    current_quantity=quantity,
                    movement_type=movement_type,
                    quantity=quantity_value,
                )
            except Exception:
                balance_after = quantity

        return JsonResponse(
            {
                "available_quantity": str(quantity),
                "balance_after": str(balance_after),
            }
        )

