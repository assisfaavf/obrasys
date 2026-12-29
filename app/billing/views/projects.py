from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render

from billing.services.project_dashboard import build_project_executive_dashboard
from core.forms import ProjectLocationTemplateForm
from core.models import Project
from core.permissions import ensure_project_access, filter_projects_for_user, rbac_required
from core.services import apply_location_template_to_project
from exports.services.retention import get_sienge_master_status
from utils.paths import get_template_path


def home_view(request):
    projects = ()
    if request.user.is_active and request.user.is_staff:
        projects = filter_projects_for_user(
            Project.objects.select_related("client").order_by("name", "pk"),
            request.user,
        )[:5]
    return render(request, "billing/home.html", {"projects": projects})


@rbac_required("core.view_project")
def project_list_view(request):
    projects = filter_projects_for_user(
        Project.objects.select_related("client").order_by("name"),
        request.user,
    )
    return render(request, "billing/project_list.html", {"projects": projects})


@rbac_required("core.view_project")
def project_detail_view(request, project_id: int):
    project = get_object_or_404(Project.objects.select_related("client", "location_template"), pk=project_id)
    ensure_project_access(request.user, project)
    template_form = ProjectLocationTemplateForm(instance=project, prefix="project")

    if request.method == "POST":
        if not request.user.has_perm("core.change_project"):
            raise PermissionDenied("Você não possui permissão para alterar configurações desta obra.")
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
    dashboard = build_project_executive_dashboard(
        project,
        include_billing=request.user.has_perm("billing.view_measurementperiod"),
        include_stock=request.user.has_perm("stock.view_stockbalance"),
        include_rdo=request.user.has_perm("rdo.view_dailyworklog"),
    )
    sienge_template_available = True
    sienge_template_error = ""
    try:
        get_template_path("sienge_template.xlsx")
    except FileNotFoundError:
        sienge_template_available = False
        sienge_template_error = "Template ausente: assets/templates/sienge_template.xlsx."
    sienge_master_status = (
        get_sienge_master_status(project.id)
        if request.user.has_perm("exports.add_measurementexport")
        else None
    )
    return render(
        request,
        "billing/project_detail.html",
        {
            "project": project,
            "periods": periods,
            "locations": locations,
            "dashboard": dashboard,
            "template_form": template_form,
            "sienge_template_available": sienge_template_available,
            "sienge_template_error": sienge_template_error,
            "sienge_master_status": sienge_master_status,
        },
    )
