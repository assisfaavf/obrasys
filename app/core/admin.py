from django import forms
from django.contrib import admin
from django.contrib import messages
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import path, reverse

from core.forms import ProjectAdminForm, ProjectStageCsvImportForm
from core.models import (
    Client,
    LocationTemplate,
    LocationTemplateItem,
    Project,
    ProjectLocation,
    ProjectMembership,
    ProjectStage,
)
from core.services import apply_location_template_to_project, import_project_stages_from_csv


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "document", "email", "phone")
    search_fields = ("name", "document", "email", "phone")


class ProjectMembershipInline(admin.TabularInline):
    model = ProjectMembership
    extra = 0
    autocomplete_fields = ("user",)


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    form = ProjectAdminForm
    change_form_template = "admin/core/project/change_form.html"
    list_display = ("name", "status", "client", "location_template", "start_date", "planned_end_date")
    list_filter = ("status", "client", "location_template")
    search_fields = ("name", "client__name")
    inlines = (ProjectMembershipInline,)

    def response_add(self, request, obj, post_url_continue=None):
        if "_apply_location_template" in request.POST:
            self._apply_template_and_message(request, obj)
            change_url = reverse("admin:core_project_change", args=[obj.pk])
            return HttpResponseRedirect(change_url)
        return super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        if "_apply_location_template" in request.POST:
            self._apply_template_and_message(request, obj)
            return HttpResponseRedirect(request.path)
        return super().response_change(request, obj)

    def _apply_template_and_message(self, request, obj):
        try:
            result = apply_location_template_to_project(project=obj)
        except Exception as exc:
            self.message_user(request, str(exc), level=messages.ERROR)
            return

        message = (
            f"Template '{result['template_name']}' aplicado: "
            f"{result['created_count']} locais criados, "
            f"{result['skipped_count']} ignorados."
        )
        self.message_user(request, message)


@admin.register(ProjectLocation)
class ProjectLocationAdmin(admin.ModelAdmin):
    list_display = ("project", "code", "name", "order_index", "is_active")
    list_filter = ("project", "is_active")
    search_fields = ("project__name", "code", "name")
    ordering = ("project", "order_index", "code")


@admin.register(ProjectStage)
class ProjectStageAdmin(admin.ModelAdmin):
    list_display = ("project", "code", "name", "order_index", "is_active")
    list_filter = ("project", "is_active")
    search_fields = ("project__name", "code", "name")
    ordering = ("project", "order_index", "code")
    change_list_template = "admin/core/projectstage/change_list.html"

    def get_urls(self):
        custom_urls = [
            path(
                "import-csv/",
                self.admin_site.admin_view(self.import_csv_view),
                name="core_projectstage_import_csv",
            ),
        ]
        return custom_urls + super().get_urls()

    def import_csv_view(self, request):
        if not (self.has_add_permission(request) and self.has_change_permission(request)):
            raise PermissionDenied("Sem permissao para importar etapas por CSV.")
        summary = None
        if request.method == "POST":
            form = ProjectStageCsvImportForm(request.POST, request.FILES)
            if form.is_valid():
                summary = import_project_stages_from_csv(
                    form.cleaned_data["csv_file"],
                    form.cleaned_data["project"],
                )
                if summary["errors"]:
                    messages.warning(
                        request,
                        "Importacao concluida com erros: "
                        f"{summary['created']} criadas, {summary['updated']} atualizadas, "
                        f"{len(summary['errors'])} erro(s).",
                    )
                else:
                    messages.success(
                        request,
                        f"Importacao concluida: {summary['created']} criadas, {summary['updated']} atualizadas.",
                    )
        else:
            form = ProjectStageCsvImportForm()

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Importar etapas por CSV",
            "form": form,
            "summary": summary,
        }
        return render(request, "admin/core/projectstage/import_csv.html", context)


class LocationTemplateItemInline(admin.TabularInline):
    model = LocationTemplateItem
    extra = 0
    ordering = ("order_index", "code")


@admin.register(LocationTemplate)
class LocationTemplateAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)
    inlines = (LocationTemplateItemInline,)


@admin.register(LocationTemplateItem)
class LocationTemplateItemAdmin(admin.ModelAdmin):
    list_display = ("template", "code", "name", "order_index")
    list_filter = ("template",)
    search_fields = ("template__name", "code", "name")
    ordering = ("template", "order_index", "code")


class ProjectMembershipAddForm(forms.ModelForm):
    projects = forms.ModelMultipleChoiceField(
        label="Obras",
        queryset=Project.objects.order_by("name"),
        widget=FilteredSelectMultiple("Obras", is_stacked=False),
        required=True,
        help_text="Selecione uma ou mais obras para vincular a este usuário.",
    )

    class Meta:
        model = ProjectMembership
        fields = ("user",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user_id = None
        if self.is_bound:
            user_id = self.data.get("user")
        elif self.initial.get("user"):
            user_id = self.initial["user"]
        if user_id and str(user_id).isdecimal():
            self.fields["projects"].initial = list(
                ProjectMembership.objects.filter(user_id=int(user_id)).values_list("project_id", flat=True)
            )


@admin.register(ProjectMembership)
class ProjectMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "project", "created_at")
    list_filter = ("project", "user")
    search_fields = ("user__username", "user__email", "project__name")
    autocomplete_fields = ("user", "project")
    ordering = ("project__name", "user__username")

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is None:
            kwargs["form"] = ProjectMembershipAddForm
        return super().get_form(request, obj=obj, change=change, **kwargs)

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("user", "projects")
        return ("user", "project")

    def save_model(self, request, obj, form, change):
        if change or "projects" not in form.cleaned_data:
            super().save_model(request, obj, form, change)
            return

        selected_projects = list(form.cleaned_data["projects"])
        first_project = selected_projects[0]
        first_membership, created_first = ProjectMembership.objects.get_or_create(
            user=obj.user,
            project=first_project,
        )
        obj.pk = first_membership.pk
        obj.project = first_membership.project

        created_count = 1 if created_first else 0
        for extra_project in selected_projects[1:]:
            _, created = ProjectMembership.objects.get_or_create(
                user=obj.user,
                project=extra_project,
            )
            if created:
                created_count += 1

        if len(selected_projects) > 1:
            messages.success(
                request,
                f"{created_count} vínculo(s) criado(s) para {obj.user} ({len(selected_projects)} obra(s) selecionada(s)).",
            )


class UserProjectMembershipInline(admin.TabularInline):
    model = ProjectMembership
    extra = 1
    autocomplete_fields = ("project",)
    verbose_name = "Obra vinculada"
    verbose_name_plural = "Obras vinculadas"


_UserModel = get_user_model()
if admin.site.is_registered(_UserModel):
    admin.site.unregister(_UserModel)


@admin.register(_UserModel)
class ObrasysUserAdmin(BaseUserAdmin):
    inlines = (*BaseUserAdmin.inlines, UserProjectMembershipInline)
