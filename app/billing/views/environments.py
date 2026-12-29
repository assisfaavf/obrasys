from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Max
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from billing.forms import (
    PredefinedEnvironmentDisciplineForm,
    PredefinedEnvironmentForm,
    PredefinedEnvironmentMaterialForm,
)
from billing.models import (
    PredefinedEnvironment,
    PredefinedEnvironmentDiscipline,
    PredefinedEnvironmentMaterial,
)
from billing.views.helpers import _parse_positive_int
from core.models import Project
from core.permissions import ensure_project_access, rbac_required


@rbac_required("billing.view_predefinedenvironment")
def predefined_environment_list_view(request, project_id: int):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    environments = (
        PredefinedEnvironment.objects.filter(project=project)
        .annotate(
            discipline_count=Count("disciplines", distinct=True),
            material_count=Count("disciplines__materials", distinct=True),
        )
        .order_by("name")
    )
    return render(
        request,
        "billing/predefined_environment_list.html",
        {
            "project": project,
            "environments": environments,
        },
    )


@rbac_required("billing.add_predefinedenvironment")
def predefined_environment_create_view(request, project_id: int):
    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    if request.method == "POST":
        form = PredefinedEnvironmentForm(request.POST, project=project)
        if form.is_valid():
            environment = form.save()
            messages.success(request, "O ambiente predefinido foi cadastrado com sucesso.")
            return redirect("billing:predefined_environment_detail", environment_id=environment.id)
    else:
        form = PredefinedEnvironmentForm(project=project)

    return render(
        request,
        "billing/predefined_environment_form.html",
        {
            "project": project,
            "form": form,
            "title": "Novo ambiente predefinido",
        },
    )


@rbac_required("billing.change_predefinedenvironment")
def predefined_environment_edit_view(request, environment_id: int):
    environment = get_object_or_404(PredefinedEnvironment.objects.select_related("project"), pk=environment_id)
    ensure_project_access(request.user, environment.project)
    if request.method == "POST":
        form = PredefinedEnvironmentForm(request.POST, instance=environment, project=environment.project)
        if form.is_valid():
            form.save()
            messages.success(request, "Ambiente predefinido atualizado.")
            return redirect("billing:predefined_environment_detail", environment_id=environment.id)
    else:
        form = PredefinedEnvironmentForm(instance=environment, project=environment.project)

    return render(
        request,
        "billing/predefined_environment_form.html",
        {
            "project": environment.project,
            "environment": environment,
            "form": form,
            "title": "Editar ambiente predefinido",
        },
    )


@rbac_required("billing.change_predefinedenvironment")
def predefined_environment_detail_view(request, environment_id: int):
    environment = get_object_or_404(
        PredefinedEnvironment.objects.select_related("project").prefetch_related(
            "disciplines__discipline",
            "disciplines__materials__item",
            "disciplines__materials__item__unit",
        ),
        pk=environment_id,
    )
    ensure_project_access(request.user, environment.project)
    discipline_form = PredefinedEnvironmentDisciplineForm(environment=environment)
    material_forms: dict[int, PredefinedEnvironmentMaterialForm] = {}

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_discipline":
            discipline_form = PredefinedEnvironmentDisciplineForm(request.POST, environment=environment)
            if discipline_form.is_valid():
                discipline_form.save()
                messages.success(request, "Disciplina adicionada ao ambiente.")
                return redirect("billing:predefined_environment_detail", environment_id=environment.id)
        elif action == "add_material":
            discipline_id = _parse_positive_int(request.POST.get("environment_discipline_id"))
            if discipline_id is None:
                raise Http404("Disciplina do ambiente nao encontrada.")
            discipline = get_object_or_404(
                PredefinedEnvironmentDiscipline.objects.select_related("environment"),
                pk=discipline_id,
                environment=environment,
            )
            material_form = PredefinedEnvironmentMaterialForm(request.POST, environment_discipline=discipline)
            material_forms[discipline.id] = material_form
            if material_form.is_valid():
                with transaction.atomic():
                    locked_discipline = PredefinedEnvironmentDiscipline.objects.select_for_update().get(pk=discipline.pk)
                    material = material_form.save(commit=False)
                    last_order = locked_discipline.materials.aggregate(max_order=Max("order_index"))["max_order"] or 0
                    material.order_index = last_order + 1
                    material.save()
                messages.success(request, "Material padrao adicionado.")
                return redirect("billing:predefined_environment_detail", environment_id=environment.id)
        elif action == "toggle_discipline":
            discipline_id = _parse_positive_int(request.POST.get("environment_discipline_id"))
            if discipline_id is None:
                raise Http404("Disciplina do ambiente nao encontrada.")
            discipline = get_object_or_404(
                PredefinedEnvironmentDiscipline,
                pk=discipline_id,
                environment=environment,
            )
            discipline.is_active = not discipline.is_active
            discipline.save(update_fields=["is_active", "updated_at"])
            messages.success(request, "Status da disciplina atualizado.")
            return redirect("billing:predefined_environment_detail", environment_id=environment.id)
        elif action == "update_discipline_materials":
            discipline_id = _parse_positive_int(request.POST.get("environment_discipline_id"))
            if discipline_id is None:
                raise Http404("Disciplina do ambiente nao encontrada.")
            discipline = get_object_or_404(
                PredefinedEnvironmentDiscipline,
                pk=discipline_id,
                environment=environment,
            )
            materials = list(PredefinedEnvironmentMaterial.objects.filter(environment_discipline=discipline))
            try:
                with transaction.atomic():
                    for material in materials:
                        raw_qty = (request.POST.get(f"default_quantity_{material.id}") or "").strip().replace(",", ".")
                        raw_order = (request.POST.get(f"order_index_{material.id}") or "0").strip()
                        try:
                            parsed_qty = Decimal(raw_qty)
                        except (InvalidOperation, ValueError):
                            raise ValidationError("Informe uma quantidade padrao valida maior que zero.")
                        try:
                            parsed_order = int(raw_order)
                        except ValueError:
                            raise ValidationError("Informe uma ordem numerica valida.")
                        if parsed_order < 0:
                            raise ValidationError("A ordem deve ser um numero inteiro >= 0.")
                        material.default_quantity = parsed_qty
                        material.order_index = parsed_order
                        material.full_clean()
                    for material in materials:
                        material.save(update_fields=["default_quantity", "order_index", "updated_at"])
            except ValidationError as exc:
                for message in exc.messages:
                    messages.error(request, message)
            else:
                messages.success(request, "Materiais padrao da disciplina atualizados.")
                return redirect("billing:predefined_environment_detail", environment_id=environment.id)
        elif action and action.startswith("delete_material:"):
            material_id = _parse_positive_int(action.removeprefix("delete_material:"))
            if material_id is None:
                raise Http404("Material padrao nao encontrado.")
            material = get_object_or_404(
                PredefinedEnvironmentMaterial.objects.select_related("environment_discipline"),
                pk=material_id,
                environment_discipline__environment=environment,
            )
            material.delete()
            messages.success(request, "Material padrao excluido.")
            return redirect("billing:predefined_environment_detail", environment_id=environment.id)

    disciplines = list(environment.disciplines.select_related("discipline").prefetch_related("materials__item__unit"))
    discipline_sections = []
    for discipline in disciplines:
        material_forms.setdefault(
            discipline.id,
            PredefinedEnvironmentMaterialForm(environment_discipline=discipline),
        )
        discipline_sections.append({"discipline": discipline, "material_form": material_forms[discipline.id]})

    return render(
        request,
        "billing/predefined_environment_detail.html",
        {
            "environment": environment,
            "project": environment.project,
            "discipline_sections": discipline_sections,
            "discipline_form": discipline_form,
        },
    )


@rbac_required("billing.change_predefinedenvironment")
def predefined_environment_duplicate_view(request, environment_id: int):
    environment = get_object_or_404(
        PredefinedEnvironment.objects.select_related("project").prefetch_related("disciplines__materials"),
        pk=environment_id,
    )
    ensure_project_access(request.user, environment.project)
    if request.method != "POST":
        messages.error(request, "Acao invalida para duplicar ambiente.")
        return redirect("billing:predefined_environment_detail", environment_id=environment.id)

    new_name = (request.POST.get("name") or "").strip()
    if not new_name:
        messages.error(request, "Informe o nome do novo ambiente.")
        return redirect("billing:predefined_environment_detail", environment_id=environment.id)

    try:
        with transaction.atomic():
            copy = PredefinedEnvironment.objects.create(
                project=environment.project,
                name=new_name,
                description=environment.description,
                is_active=environment.is_active,
            )
            for discipline in environment.disciplines.all():
                discipline_copy = PredefinedEnvironmentDiscipline.objects.create(
                    environment=copy,
                    discipline=discipline.discipline,
                    is_active=discipline.is_active,
                )
                for material in discipline.materials.all():
                    PredefinedEnvironmentMaterial.objects.create(
                        environment_discipline=discipline_copy,
                        item=material.item,
                        default_quantity=material.default_quantity,
                        order_index=material.order_index,
                        is_active=material.is_active,
                    )
    except ValidationError as exc:
        for message in exc.messages:
            messages.error(request, message)
        return redirect("billing:predefined_environment_detail", environment_id=environment.id)

    messages.success(request, "Ambiente duplicado com sucesso.")
    return redirect("billing:predefined_environment_detail", environment_id=copy.id)
