import logging

from django.contrib import messages
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from billing.models import MeasurementPeriod
from core.models import Project
from core.permissions import ensure_project_access, rbac_required
from exports.models import ExportStatus

logger = logging.getLogger(__name__)


@rbac_required("exports.add_measurementexport")
@require_POST
def measurement_export_xlsx_view(request, measurement_id: int):
    import billing.views as billing_views

    period = get_object_or_404(MeasurementPeriod, pk=measurement_id)
    ensure_project_access(request.user, period.project_id)
    detail_mode = (request.POST.get("detail_mode") or "by_location").strip().lower()
    if detail_mode not in {"by_location", "consolidated"}:
        detail_mode = "by_location"

    export_record, xlsx_path = billing_views.generate_xlsx_boletim(
        period.id,
        detail_mode=detail_mode,
        created_by=request.user,
    )

    if export_record.status != ExportStatus.OK or xlsx_path is None:
        logger.warning(
            "Falha ao gerar boletim Excel da medicao %s (export_id=%s): %s",
            period.id,
            export_record.id,
            export_record.error_message,
        )
        messages.error(
            request,
            "Falha ao gerar boletim Excel. Verifique o historico de exportacoes no Admin ou tente novamente.",
        )
        return redirect("billing:measurement_detail", measurement_id=period.id)

    return FileResponse(
        open(xlsx_path, "rb"),
        as_attachment=True,
        filename=xlsx_path.name,
    )


@rbac_required("exports.add_measurementexport")
@require_POST
def measurement_export_pdf_view(request, measurement_id: int):
    import billing.views as billing_views

    period = get_object_or_404(MeasurementPeriod, pk=measurement_id)
    ensure_project_access(request.user, period.project_id)
    layout = (request.POST.get("layout") or "landscape").strip().lower()
    if layout not in {"landscape", "portrait"}:
        layout = "landscape"

    export_record, pdf_path = billing_views.generate_pdf_boletim(
        period.id,
        layout=layout,
        created_by=request.user,
    )

    if export_record.status != ExportStatus.OK or pdf_path is None:
        logger.warning(
            "Falha ao gerar boletim PDF da medicao %s (export_id=%s): %s",
            period.id,
            export_record.id,
            export_record.error_message,
        )
        messages.error(
            request,
            "Falha ao gerar boletim PDF timbrado. Verifique se a medicao esta finalizada e consulte o historico de exportacoes.",
        )
        return redirect("billing:measurement_detail", measurement_id=period.id)

    return FileResponse(
        open(pdf_path, "rb"),
        as_attachment=True,
        filename=pdf_path.name,
        content_type="application/pdf",
    )


@rbac_required("exports.add_measurementexport")
@require_POST
def measurement_export_sienge_snapshot_view(request, measurement_id: int):
    import billing.views as billing_views

    period = get_object_or_404(MeasurementPeriod, pk=measurement_id)
    ensure_project_access(request.user, period.project_id)
    export_record, snapshot_path = billing_views.generate_sienge_snapshot(period.id, created_by=request.user)

    if export_record.status != ExportStatus.OK or snapshot_path is None:
        logger.warning(
            "Falha ao gerar snapshot Sienge da medicao %s (export_id=%s): %s",
            period.id,
            export_record.id,
            export_record.error_message,
        )
        messages.error(
            request,
            "Falha ao gerar snapshot Sienge. Verifique o historico de exportacoes no Admin ou tente novamente.",
        )
        return redirect("billing:measurement_detail", measurement_id=period.id)

    return FileResponse(
        open(snapshot_path, "rb"),
        as_attachment=True,
        filename=snapshot_path.name,
    )


@rbac_required("exports.add_measurementexport")
@require_POST
def project_export_sienge_master_view(request, project_id: int):
    import billing.views as billing_views

    project = get_object_or_404(Project, pk=project_id)
    ensure_project_access(request.user, project)
    export_record, master_path = billing_views.generate_sienge_master(project.id, created_by=request.user)

    if export_record.status != ExportStatus.OK or master_path is None:
        logger.warning(
            "Falha ao gerar mestre Sienge da obra %s (export_id=%s): %s",
            project.id,
            export_record.id,
            export_record.error_message,
        )
        messages.error(
            request,
            "Falha ao gerar mestre Sienge. Verifique o historico de exportacoes no Admin ou tente novamente.",
        )
        return redirect("billing:project_detail", project_id=project.id)

    return FileResponse(
        open(master_path, "rb"),
        as_attachment=True,
        filename=master_path.name,
    )
