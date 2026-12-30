from decimal import Decimal, InvalidOperation

from django import forms
from django.core.exceptions import ValidationError
from django.urls import reverse_lazy
from django.utils import timezone

from catalog.models import Unit
from stock.material_matching import identification_unit
from stock.models import Material, StockLocation
from stock.purchase_import import normalize_description
from stock.receiving import (
    MAX_XML_BYTES,
    NEW_MATERIAL_ATTRIBUTES,
    compute_item_price_comparison,
    destination_materials,
    parse_invoice,
    resolve_quantity,
)


class MaterialChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, material):
        details = [material.unit.code, material.item_type, material.category, material.brand]
        return f"{material.code} - {material.name} ({' · '.join(filter(None, details))})"


class SearchableMaterialSelect(forms.Select):
    template_name = "stock/receiving/material_select.html"


def material_field():
    return MaterialChoiceField(
        queryset=Material.objects.none(), required=False, label="Material do estoque",
        widget=SearchableMaterialSelect,
        error_messages={"invalid_choice": "Selecione um material do catalogo do destino."},
    )


class ReceiptDestinationForm(forms.Form):
    destination = forms.ModelChoiceField(
        queryset=StockLocation.objects.filter(is_active=True).select_related("project"),
        label="Local de destino",
    )


class ReceiptReviewDestinationForm(ReceiptDestinationForm):
    split_destinations = forms.BooleanField(
        label="Distribuir entre almoxarifados", required=False,
        help_text="Escolha por item quais materiais vão para outro almoxarifado da obra.",
    )

    def __init__(self, *args, allow_split=False, **kwargs):
        super().__init__(*args, **kwargs)
        if allow_split:
            self.fields["destination"].label = "Almoxarifado padrão"
        else:
            self.fields.pop("split_destinations")


class ReceiptForm(ReceiptDestinationForm):
    received_on = forms.DateField(
        label="Data do recebimento", initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )


class InvoiceReceiptForm(ReceiptForm):
    xml = forms.FileField(label="XML da NF-e", widget=forms.ClearableFileInput(attrs={"accept": ".xml"}))

    def clean_xml(self):
        file = self.cleaned_data["xml"]
        if file.size > MAX_XML_BYTES:
            raise ValidationError("O XML deve ter no maximo 2 MB.")
        return parse_invoice(file.read(MAX_XML_BYTES + 1))


class ManualReceiptForm(ReceiptForm):
    request_id = forms.UUIDField(widget=forms.HiddenInput)
    source = forms.CharField(label="Origem do material", max_length=255)
    reason = forms.CharField(label="Motivo da entrada sem nota", max_length=255)


class ReceiptMaterialForm(forms.Form):
    material = material_field()
    new_material_name = forms.CharField(label="Descricao do novo material", max_length=255, required=False)
    new_material_unit = forms.ModelChoiceField(queryset=Unit.objects.order_by("display_order", "code"),
                                               label="Unidade de estoque", required=False)
    new_material_item_type = forms.CharField(label=NEW_MATERIAL_ATTRIBUTES["item_type"], max_length=120, required=False)
    new_material_category = forms.CharField(label=NEW_MATERIAL_ATTRIBUTES["category"], max_length=120, required=False)
    new_material_brand = forms.CharField(label=NEW_MATERIAL_ATTRIBUTES["brand"], max_length=120, required=False)

    def __init__(
        self,
        *args,
        destination=None,
        can_add_material=False,
        material_queryset=None,
        material_choices=None,
        unit_queryset=None,
        unit_choices=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.can_add_material = can_add_material
        self.fields["material"].queryset = (
            material_queryset
            if material_queryset is not None
            else destination_materials(destination).select_related("unit").order_by("name", "pk")
        )
        if material_choices is not None:
            self.fields["material"].choices = material_choices
        if unit_queryset is not None:
            self.fields["new_material_unit"].queryset = unit_queryset
        if unit_choices is not None:
            self.fields["new_material_unit"].choices = unit_choices
        if not can_add_material:
            for name, field in self.fields.items():
                if name.startswith("new_material_"):
                    field.widget = forms.HiddenInput()

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        material, name, unit = (cleaned[key] for key in ("material", "new_material_name", "new_material_unit"))
        attributes = {key: cleaned[f"new_material_{key}"] for key in NEW_MATERIAL_ATTRIBUTES if cleaned[f"new_material_{key}"]}
        cleaned["new_material_attributes"] = attributes
        if material and (name or unit or attributes):
            raise ValidationError("Escolha um material existente ou preencha o novo cadastro, nao os dois.")
        if not material:
            if (name or unit or attributes) and not self.can_add_material:
                raise ValidationError("Voce nao tem permissao para cadastrar materiais.")
            if not getattr(self, "draft_mode", False) and (not name or not unit):
                raise ValidationError("Selecione um material ou informe a descricao e a unidade do novo cadastro.")
        return cleaned


class ManualItemForm(ReceiptMaterialForm):
    original_unit = forms.CharField(label="Unidade recebida", max_length=40)
    original_quantity = forms.DecimalField(
        label="Quantidade recebida", min_value=Decimal("0.0001"), max_digits=19, decimal_places=4,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].widget.attrs.update(
            {
                "data-async-search-url": reverse_lazy("api:search-materials"),
                "data-async-search-location-source": "id_manual-destination",
                "data-async-search-placeholder": "Buscar material por codigo, nome ou marca...",
            }
        )


class BaseManualItemFormSet(forms.BaseFormSet):
    def clean(self):
        super().clean()
        if not any(form.has_changed() for form in self.forms):
            raise ValidationError("Informe pelo menos um material.")


ManualItemFormSet = forms.formset_factory(
    ManualItemForm, formset=BaseManualItemFormSet, extra=1, max_num=50, validate_max=True, absolute_max=50,
)


class ReceiptReviewForm(ReceiptMaterialForm):
    item_destination = forms.ModelChoiceField(
        queryset=StockLocation.objects.none(), label="Almoxarifado do item", required=False,
        empty_label="Usar almoxarifado padrão",
        error_messages={"invalid_choice": "Selecione um almoxarifado ativo desta obra."},
    )
    conversion_token = forms.CharField(
        required=False, max_length=80, widget=forms.HiddenInput(attrs={"data-conversion-token": ""}),
    )
    quantity = forms.DecimalField(
        label="Quantidade conferida", required=False, min_value=Decimal("0.001"), max_digits=14, decimal_places=3,
    )
    factor = forms.DecimalField(
        label="Fator de conversao", required=False, min_value=Decimal("0.00000001"), max_digits=16, decimal_places=8,
    )
    reason = forms.CharField(label="Motivo do ajuste", required=False, max_length=255)

    def __init__(self, *args, item, suggested_material_id=None, conversions=None, historical_conversions=None,
                 item_destinations=None, item_destination_choices=None, split_destinations=False,
                 inferred_new_material=None, price_history=None, draft_mode=False, **kwargs):
        self.draft_mode = bool(draft_mode)
        has_saved_draft = bool(item.receipt.draft_saved_at)
        has_item_draft_new_material = bool(
            item.draft_new_material_name or item.new_material_unit_id or item.new_material_attributes
        )
        initial = {}
        if has_saved_draft:
            initial["material"] = item.material_id
            if item.draft_destination_id:
                initial["item_destination"] = item.draft_destination_id
            if item.draft_quantity is not None:
                initial["quantity"] = item.draft_quantity
            if item.draft_factor is not None:
                initial["factor"] = item.draft_factor
            if item.draft_reason:
                initial["reason"] = item.draft_reason
            if item.draft_conversion_token:
                initial["conversion_token"] = item.draft_conversion_token
            if has_item_draft_new_material and kwargs.get("can_add_material"):
                if item.draft_new_material_name:
                    initial["new_material_name"] = item.draft_new_material_name
                if item.new_material_unit_id:
                    initial["new_material_unit"] = item.new_material_unit_id
                initial.update({f"new_material_{key}": value for key, value in item.new_material_attributes.items()})
        else:
            initial["material"] = suggested_material_id
            inferred = inferred_new_material or {}
            if item.new_material_unit_id and kwargs.get("can_add_material"):
                initial.update(new_material_name=item.description, new_material_unit=item.new_material_unit_id)
                initial.update({f"new_material_{key}": value for key, value in item.new_material_attributes.items()})
            elif not suggested_material_id and kwargs.get("can_add_material") and inferred:
                if inferred.get("name"):
                    initial["new_material_name"] = inferred["name"]
                if inferred.get("unit_id"):
                    initial["new_material_unit"] = inferred["unit_id"]
                if inferred.get("item_type"):
                    initial["new_material_item_type"] = inferred["item_type"]
                if inferred.get("category"):
                    initial["new_material_category"] = inferred["category"]
                if inferred.get("brand"):
                    initial["new_material_brand"] = inferred["brand"]
        super().__init__(
            *args, prefix=f"item-{item.pk}", initial=initial, **kwargs,
        )
        if item_destinations is None:
            self.fields.pop("item_destination")
        else:
            self.fields["item_destination"].queryset = item_destinations
            if item_destination_choices is not None:
                self.fields["item_destination"].choices = item_destination_choices
            self.fields["item_destination"].disabled = self.is_bound and not split_destinations
        self.item = item
        self.inferred_new_material = inferred_new_material or {}
        self.source_unit = normalize_description(item.original_unit)
        self.source_unit_id = identification_unit(item.original_unit)
        qty_placeholder = f"{item.original_quantity.normalize():f}"
        self.fields["quantity"].widget.attrs.setdefault("placeholder", qty_placeholder)
        selected = self["material"].value()
        self.conversion = (conversions or {}).get(str(selected), {}).get(self.source_unit)
        if not self.conversion:
            self.conversion = (historical_conversions or {}).get(str(selected))
        if self.conversion and self.conversion["token"] and not initial.get("conversion_token"):
            self.initial["conversion_token"] = self.conversion["token"]

        def _parse_decimal(raw):
            if raw in (None, ""):
                return None
            try:
                return Decimal(str(raw).strip().replace(",", "."))
            except InvalidOperation:
                return None

        conv_factor = _parse_decimal((self.conversion or {}).get("factor"))
        self.price_comparison = compute_item_price_comparison(
            item,
            material_id=selected,
            last_prices=price_history,
            quantity=_parse_decimal(self["quantity"].value()),
            factor=_parse_decimal(self["factor"].value()),
            conversion_factor=conv_factor,
        )

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not self.draft_mode:
            material = cleaned["material"] or Material(unit=cleaned["new_material_unit"])
            resolve_quantity(
                self.item, material, cleaned["quantity"], cleaned["factor"], cleaned["reason"],
                cleaned["conversion_token"],
            )
        return cleaned
