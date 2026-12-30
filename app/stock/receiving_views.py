import logging
from uuid import uuid4

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from catalog.models import Unit
from core.models import Project
from core.permissions import ensure_project_access, filter_projects_for_user
from stock.material_matching import identification_unit
from stock.models import StockLocation, StockReceipt
from stock.nfe_pdf import generate_nfe_pdf_bytes
from stock.project_routes import stock_url

logger = logging.getLogger(__name__)
from stock.receipt_conversion_history import historical_choices
from stock.receiving import (
    confirm_receipt,
    conversion_choices,
    create_receipt,
    destination_materials,
    infer_new_material_suggestions,
    latest_material_prices,
    save_receipt_draft,
    suggest_materials_for_items,
)
from stock.receiving_forms import (
    InvoiceReceiptForm, ManualItemFormSet, ManualReceiptForm, ReceiptReviewDestinationForm, ReceiptReviewForm,
    material_field,
)


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_http_methods(["GET", "POST"])
def receipts_view(request, project_id=None):
    project = get_object_or_404(Project, pk=project_id) if project_id is not None else None
    if project is not None:
        ensure_project_access(request.user, project)
    action = request.POST.get("action")
    invoice = InvoiceReceiptForm(
        request.POST if action == "invoice" else None,
        request.FILES if action == "invoice" else None, prefix="invoice",
    )
    manual_data = request.POST if action == "manual" else None
    manual = ManualReceiptForm(manual_data, prefix="manual", initial={"request_id": uuid4()})
    if project:
        for form in (invoice, manual):
            form.fields["destination"].queryset = form.fields["destination"].queryset.filter(project=project)
    manual_valid = manual.is_bound and manual.is_valid()
    items = ManualItemFormSet(manual_data, prefix="materials", form_kwargs={
        "destination": getattr(manual, "cleaned_data", {}).get("destination"),
        "can_add_material": request.user.has_perm("stock.add_material"),
    })
    if action == "invoice" and invoice.is_valid():
        data, lines = invoice.cleaned_data["xml"]
        data.update(destination=invoice.cleaned_data["destination"], received_on=invoice.cleaned_data["received_on"])
        receipt, created = create_receipt(data=data, lines=lines, user=request.user)
        target_project_id = project_id
        if not created:
            receipt_project_id = receipt.destination.project_id
            if project_id is not None and receipt_project_id != project_id:
                target_project_id = receipt_project_id
                messages.warning(
                    request,
                    "Esta chave ja foi importada em outro destino. Confira o recebimento existente.",
                )
            else:
                messages.warning(request, "Esta chave ja foi importada. Confira o recebimento existente.")
        return redirect(stock_url(target_project_id, "receipt_review", receipt.pk))
    if action == "manual" and items.is_valid() and manual_valid:
        lines = [
            dict(number=number, material=row["material"], new_material_unit=row["new_material_unit"],
                 new_material_attributes=row["new_material_attributes"],
                 description=row["material"].name if row["material"] else row["new_material_name"],
                 original_unit=row["original_unit"], original_quantity=row["original_quantity"])
            for number, row in enumerate((row for row in items.cleaned_data if row), 1)
        ]
        try:
            receipt, created = create_receipt(data=manual.cleaned_data, lines=lines, user=request.user)
        except ValidationError as exc:
            manual.add_error(None, exc)
        else:
            target_project_id = project_id
            if not created:
                receipt_project_id = receipt.destination.project_id
                if project_id is not None and receipt_project_id != project_id:
                    target_project_id = receipt_project_id
                messages.warning(request, "Este formulario ja gerou um recebimento. Confira o registro existente.")
            return redirect(stock_url(target_project_id, "receipt_review", receipt.pk))
    receipts = StockReceipt.objects.defer("original_xml").select_related("destination").annotate(
        item_count=Count("items"),
        destination_count=Count("items__movement__location", distinct=True),
        has_original_xml=~Q(original_xml__isnull=True),
    )
    if project:
        receipts = receipts.filter(destination__project=project)
    else:
        receipts = filter_projects_for_user(receipts, request.user, "destination__project_id")
    return render(request, "stock/receiving/index.html", {
        "invoice": invoice, "manual": manual, "items": items, "receipts": receipts[:20],
        "project": project, "catalog_url": stock_url(project_id, "receipt_catalog", 0),
    })


def _suggested_ids(receipt, items, destination, materials):
    eligible_ids = {material.pk for material in materials}
    suggestions = {}
    if not receipt.access_key:
        for item in items:
            if item.material_id in eligible_ids:
                suggestions[str(item.pk)] = item.material_id
        return suggestions

    resolved = suggest_materials_for_items(
        receipt,
        items,
        destination=destination,
        materials=materials,
    )
    for item in items:
        suggestion = resolved.get(item.pk)
        if suggestion:
            suggestions[str(item.pk)] = suggestion.pk
    return suggestions


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_GET
def receipt_catalog_view(request, destination_id, receipt_id=None, project_id=None):
    locations = StockLocation.objects.filter(is_active=True)
    receipts = StockReceipt.objects.defer("original_xml").filter(confirmed_at__isnull=True)
    if project_id is not None:
        locations = locations.filter(project_id=project_id)
        receipts = receipts.filter(destination__project_id=project_id)
    destination = get_object_or_404(locations, pk=destination_id)
    if destination.project_id:
        ensure_project_access(request.user, destination.project_id)
    materials = list(destination_materials(destination).select_related("unit").order_by("name", "pk"))
    label = material_field().label_from_instance
    suggestions = {}
    conversions = {}
    historical_conversions = {}
    price_history = {}
    if receipt_id is not None:
        receipt = get_object_or_404(receipts, pk=receipt_id)
        items = list(receipt.items.all())
        suggestions = _suggested_ids(receipt, items, destination, materials)
        if receipt.access_key:
            conversions = conversion_choices(materials)
            historical_conversions = historical_choices(receipt, items, materials)
            price_history = latest_material_prices(materials, exclude_receipt_id=receipt.pk)
    return JsonResponse({
        "materials": [{"id": material.pk, "label": label(material)} for material in materials],
        "material_units": {str(material.pk): identification_unit(material.unit.code) for material in materials},
        "suggestions": suggestions,
        "conversions": conversions,
        "historical_conversions": historical_conversions,
        "price_history": price_history,
    })


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_http_methods(["GET", "POST"])
def receipt_review_view(request, receipt_id, project_id=None):
    receipts = StockReceipt.objects.defer("original_xml").select_related("destination__project").annotate(
        has_original_xml=~Q(original_xml__isnull=True),
    )
    if project_id is not None:
        receipts = receipts.filter(destination__project_id=project_id)
    receipt = get_object_or_404(receipts, pk=receipt_id)
    if receipt.destination.project_id:
        ensure_project_access(request.user, receipt.destination.project_id)
    items = list(receipt.items.select_related("material__unit", "movement__location", "learned_from__receipt")
                 .defer("learned_from__receipt__original_xml"))
    multiple_destinations = len({item.movement.location_id for item in items if item.movement_id}) > 1
    forms = []
    conversions = {}
    historical_conversions = {}
    material_units = {}
    price_history = {}
    destination_form = None
    if not receipt.confirmed_at:
        data = request.POST if request.method == "POST" else None
        action = (request.POST.get("action") or "confirm").strip() if request.method == "POST" else ""
        is_draft_save = request.method == "POST" and action == "save_draft"
        allow_split = bool(project_id is not None and receipt.access_key)
        destination_initial = {"destination": receipt.destination_id}
        if allow_split:
            destination_initial["split_destinations"] = bool(receipt.draft_split_destinations)
        destination_form = ReceiptReviewDestinationForm(
            data, initial=destination_initial, allow_split=allow_split,
        )
        if project_id is not None:
            destination_form.fields["destination"].queryset = destination_form.fields["destination"].queryset.filter(project_id=project_id)
        item_destinations = destination_form.fields["destination"].queryset if allow_split else None
        destination = receipt.destination if receipt.destination.is_active else None
        destination_valid = destination_form.is_bound and destination_form.is_valid()
        split_destinations = (
            destination_form.cleaned_data.get("split_destinations", False)
            if destination_form.is_bound and destination_valid
            else bool(allow_split and receipt.draft_split_destinations)
        )
        if destination_form.is_bound and destination_valid:
            destination = destination_form.cleaned_data.get("destination")
        material_queryset = destination_materials(destination).select_related("unit").order_by("name", "pk")
        eligible_materials = list(material_queryset)
        material_units = {str(mat.pk): identification_unit(mat.unit.code) for mat in eligible_materials}
        label_fn = material_field().label_from_instance
        material_choices = [("", "---------")] + [(mat.pk, label_fn(mat)) for mat in eligible_materials]
        unit_queryset = Unit.objects.order_by("display_order", "code")
        units_list = list(unit_queryset)
        unit_choices = [("", "---------")] + [(unit.pk, str(unit)) for unit in units_list]
        item_destination_choices = (
            [("", "Usar almoxarifado padrão")] + [(loc.pk, str(loc)) for loc in item_destinations]
            if item_destinations is not None
            else None
        )
        known_brands = tuple({mat.brand for mat in eligible_materials if mat.brand})
        inferred_new_materials = infer_new_material_suggestions(
            items,
            units=units_list,
            source=receipt.source,
            known_brands=known_brands,
        )

        suggestions = {}
        if receipt.access_key:
            conversions = conversion_choices(eligible_materials)
            historical_conversions = historical_choices(receipt, items, eligible_materials)
            price_history = latest_material_prices(eligible_materials, exclude_receipt_id=receipt.pk)
        if data is None and destination is not None and not receipt.draft_saved_at:
            suggestions = _suggested_ids(
                receipt,
                items,
                destination,
                eligible_materials,
            )
        can_add_material = request.user.has_perm("stock.add_material")
        for item in items:
            forms.append(ReceiptReviewForm(
                data,
                item=item,
                destination=destination,
                material_queryset=material_queryset,
                material_choices=material_choices,
                unit_queryset=unit_queryset,
                unit_choices=unit_choices,
                suggested_material_id=suggestions.get(str(item.pk)),
                conversions=conversions,
                historical_conversions=historical_conversions.get(str(item.pk)),
                item_destinations=item_destinations,
                item_destination_choices=item_destination_choices,
                split_destinations=split_destinations,
                inferred_new_material=inferred_new_materials.get(item.pk),
                price_history=price_history,
                draft_mode=is_draft_save,
                can_add_material=can_add_material,
            ))
        if request.method == "POST" and all([form.is_valid() for form in forms]) and destination_valid:
            if is_draft_save:
                try:
                    save_receipt_draft(
                        receipt.pk,
                        {form.item.pk: form.cleaned_data for form in forms},
                        request.user,
                        destination_id=destination_form.cleaned_data["destination"].pk,
                        split_destinations=split_destinations,
                    )
                except ValidationError as exc:
                    messages.error(request, " ".join(exc.messages))
                else:
                    messages.success(
                        request,
                        "Rascunho da conferência salvo. Nenhuma movimentação de estoque foi gerada.",
                    )
                    return redirect(stock_url(project_id, "receipt_review", receipt.pk))
            else:
                try:
                    confirm_receipt(
                        receipt.pk, {form.item.pk: form.cleaned_data for form in forms}, request.user,
                        destination_id=destination_form.cleaned_data["destination"].pk,
                    )
                except ValidationError as exc:
                    messages.error(request, " ".join(exc.messages))
                else:
                    messages.success(request, "Recebimento confirmado. Saldos atualizados.")
                    return redirect(stock_url(project_id, "receipt_review", receipt.pk))
    elif request.method == "POST":
        messages.info(request, "Recebimento ja confirmado.")
        return redirect(stock_url(project_id, "receipt_review", receipt.pk))
    return render(request, "stock/receiving/review.html", {
        "receipt": receipt, "items": items, "forms": forms, "destination_form": destination_form,
        "multiple_destinations": multiple_destinations,
        "conversions": conversions,
        "historical_conversions": historical_conversions,
        "material_units": material_units,
        "price_history": price_history,
        "project_id": project_id,
        "receipts_url": stock_url(project_id, "receipts"),
        "xml_url": stock_url(project_id, "receipt_xml", receipt.pk),
        "pdf_url": stock_url(project_id, "receipt_pdf", receipt.pk),
        "catalog_url": stock_url(project_id, "receipt_review_catalog", receipt.pk, 0),
    })


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_GET
def receipt_xml_view(request, receipt_id, project_id=None):
    receipts = StockReceipt.objects.filter(access_key__isnull=False, original_xml__isnull=False)
    if project_id is not None:
        receipts = receipts.filter(destination__project_id=project_id)
    receipt = get_object_or_404(receipts, pk=receipt_id)
    if receipt.destination.project_id:
        ensure_project_access(request.user, receipt.destination.project_id)
    response = HttpResponse(bytes(receipt.original_xml), content_type="application/xml")
    response["Content-Disposition"] = f'attachment; filename="nfe-{receipt.access_key}.xml"'
    response["Cache-Control"] = "private, no-store"
    return response


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_GET
def receipt_pdf_view(request, receipt_id, project_id=None):
    receipts = (
        StockReceipt.objects.filter(access_key__isnull=False)
        .select_related("destination__project", "confirmed_by")
        .prefetch_related("items")
    )
    if project_id is not None:
        receipts = receipts.filter(destination__project_id=project_id)
    receipt = get_object_or_404(receipts, pk=receipt_id)
    if receipt.destination.project_id:
        ensure_project_access(request.user, receipt.destination.project_id)
    try:
        pdf_bytes, filename = generate_nfe_pdf_bytes(receipt)
    except Exception as exc:
        logger.warning("Falha ao gerar PDF da NF-e do recebimento %s: %s", receipt.pk, exc)
        messages.error(request, "Não foi possível gerar o PDF da NF-e neste momento. Tente novamente.")
        return redirect(stock_url(project_id, "receipt_review", receipt.pk))
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    return response
