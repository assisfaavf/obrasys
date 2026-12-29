from django.contrib import admin

from exports.models import MeasurementExport


@admin.register(MeasurementExport)
class MeasurementExportAdmin(admin.ModelAdmin):
    list_display = ("project", "period", "export_type", "status", "created_by", "file_path", "created_at")
    list_filter = ("project", "export_type", "status", "created_by")
    search_fields = ("project__name", "file_path", "error_message", "created_by__username")
    readonly_fields = ("created_by", "created_at")
    ordering = ("-created_at", "id")
