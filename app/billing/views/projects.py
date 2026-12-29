from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render

from core.forms import ProjectLocationTemplateForm
from core.models import Project
from core.services import apply_location_template_to_project
from utils.paths import get_template_path


def home_view(request):
    projects = ()
    if request.user.is_active and request.user.is_staff:
        projects = Project.objects.select_related("client").order_by("name", "pk")[:5]
    return render(request, "billing/home.html", {"projects": projects})


@staff_member_required
def project_list_view(request):
    projects = Project.objects.select_related("client").order_by("name")
    return render(request, "billing/project_list.html", {"projects": projects})


@staff_member_required
def project_detail_view(request, project_id: int):
    project = get_object_or_404(Project.objects.select_related("client", "location_template"), pk=project_id)
    template_form = ProjectLocationTemplateForm(instance=project, prefix="project")

    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"save_location_template", "apply_location_template"}:
            template_form = ProjectLocationTemplateForm(request.POST, instance=project, prefix="project")
            if template_form.is_valid():
                project = template_form.save()
                if action == "save_location_template":
                    messages.success(request, "Template de locais atualizado.")
                else:
                    try:
                        result = apply_location_template_to_project(project=project)
                    except ValidationError as exc:
                        for message in exc.messages:
                            messages.error(request, message)
                    else:
                        messages.success(
                            request,
                            (
                                f"Template '{result['template_name']}' aplicado: "
                                f"{result['created_count']} locais criados, "
                                f"{result['skipped_count']} ignorados."
                            ),
                        )
                return redirect("billing:project_detail", project_id=project.id)

    periods = project.measurement_periods.all().order_by("number")
    locations = project.locations.all().order_by("order_index", "code")
    sienge_template_available = True
    sienge_template_error = ""
    try:
        get_template_path("sienge_template.xlsx")
    except FileNotFoundError:
        sienge_template_available = False
        sienge_template_error = "Template ausente: assets/templates/sienge_template.xlsx."
    return render(
        request,
        "billing/project_detail.html",
        {
            "project": project,
            "periods": periods,
            "locations": locations,
            "template_form": template_form,
            "sienge_template_available": sienge_template_available,
            "sienge_template_error": sienge_template_error,
        },
    )
