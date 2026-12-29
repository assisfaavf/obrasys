from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.test import RequestFactory, TestCase
from django.urls import reverse

from billing.admin import MeasurementPeriodAdmin, MeasurementWorkflowHistoryAdmin
from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    MeasurementWorkflowHistory,
)
from catalog.models import BudgetItem, Unit
from core.models import Client, Project, ProjectLocation
from exports.models import ExportStatus, ExportType, MeasurementExport
from rdo.models import DailyWorkLog


class BillingAndRdoSecurityTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.superuser = user_model.objects.create_superuser(
            username="billing-sec-super",
            password="secret123",
            email="billing-sec@example.com",
        )
        self.client.force_login(self.superuser)

        self.client_obj = Client.objects.create(name="Cliente Sec")
        self.project = Project.objects.create(name="Obra Sec", client=self.client_obj)
        self.location = ProjectLocation.objects.create(project=self.project, code="101", name="Apto 101")
        self.unit = Unit.objects.create(code="UN", name="Unidade")
        self.item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Caixa <img src=x onerror=alert(1)>",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("5"),
            pu_labor=Decimal("2"),
        )
        self.period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        self.line = MeasurementLine.objects.create(
            period=self.period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=self.item,
            location=self.location,
            qty_period=Decimal("2"),
        )
        self.daily_log = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 5, 10),
            responsible_name="Engenheiro",
        )

    def test_measurement_period_and_workflow_history_admin_readonly_guards(self):
        expected_readonly = {
            "workflow_status",
            "financial_status",
            "finalized_at",
            "sent_at",
            "in_review_at",
            "authorized_at",
            "rejected_at",
            "cancelled_at",
            "total_material_snapshot",
            "total_labor_snapshot",
            "total_total_snapshot",
            "total_indexed_snapshot",
            "index_code_snapshot",
            "index_base_month_snapshot",
            "index_ref_month_snapshot",
            "index_factor_snapshot",
            "created_at",
        }
        self.assertTrue(expected_readonly.issubset(set(MeasurementPeriodAdmin.readonly_fields)))

        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        history_admin = MeasurementWorkflowHistoryAdmin(MeasurementWorkflowHistory, AdminSite())
        self.assertFalse(history_admin.has_add_permission(request))
        self.assertFalse(history_admin.has_change_permission(request))
        self.assertFalse(history_admin.has_delete_permission(request))

    def test_additional_materials_templates_avoid_innerhtml_xss_sink(self):
        detail_response = self.client.get(
            reverse("billing:measurement_detail", args=[self.period.pk])
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertNotContains(detail_response, "additionalListEl.innerHTML")
        self.assertContains(detail_response, "billing/measurement_detail.css")
        self.assertContains(detail_response, "billing/measurement_detail.js")

        detail_js_path = finders.find("billing/measurement_detail.js")
        self.assertIsNotNone(detail_js_path)
        detail_js_source = Path(detail_js_path).read_text(encoding="utf-8")
        self.assertNotIn("additionalListEl.innerHTML", detail_js_source)
        self.assertIn("itemNode.textContent =", detail_js_source)
        self.assertIsNotNone(finders.find("billing/measurement_detail.css"))

        edit_response = self.client.get(
            reverse("billing:line_edit", args=[self.line.pk])
        )
        self.assertEqual(edit_response.status_code, 200)
        self.assertNotContains(edit_response, "additionalListEl.innerHTML")
        self.assertContains(edit_response, "itemNode.textContent =")

    def test_export_endpoints_reject_get_requests(self):
        export_urls = (
            reverse("billing:measurement_export_xlsx", args=[self.period.pk]),
            reverse("billing:measurement_export_sienge_snapshot", args=[self.period.pk]),
            reverse("billing:project_export_sienge_master", args=[self.project.pk]),
            reverse("rdo:rdo_export_xlsx", args=[self.daily_log.pk]),
        )
        for url in export_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 405)

    def test_pages_render_post_forms_for_exports(self):
        measurement_resp = self.client.get(
            reverse("billing:measurement_detail", args=[self.period.pk])
        )
        self.assertContains(
            measurement_resp,
            f'method="post" action="{reverse("billing:measurement_export_xlsx", args=[self.period.pk])}"',
        )
        self.assertContains(
            measurement_resp,
            f'method="post" action="{reverse("billing:measurement_export_sienge_snapshot", args=[self.period.pk])}"',
        )

        project_resp = self.client.get(
            reverse("billing:project_detail", args=[self.project.pk])
        )
        self.assertContains(
            project_resp,
            f'method="post" action="{reverse("billing:project_export_sienge_master", args=[self.project.pk])}"',
        )

        rdo_resp = self.client.get(
            reverse("rdo:daily_log_detail", args=[self.daily_log.pk])
        )
        self.assertContains(
            rdo_resp,
            f'method="post" action="{reverse("rdo:rdo_export_xlsx", args=[self.daily_log.pk])}"',
        )

    def test_export_error_flash_messages_do_not_expose_internal_paths(self):
        secret_detail = "FileNotFoundError: C:\\servidor\\privado\\template.xlsx"

        def _make_error_record(export_type, period=None):
            return MeasurementExport.objects.create(
                project=self.project,
                period=period,
                export_type=export_type,
                status=ExportStatus.ERROR,
                error_message=secret_detail,
            )

        with patch(
            "billing.views.generate_xlsx_boletim",
            return_value=(_make_error_record(ExportType.XLSX_BOLETIM, self.period), None),
        ):
            resp = self.client.post(
                reverse("billing:measurement_export_xlsx", args=[self.period.pk]),
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, secret_detail)
            self.assertContains(resp, "Falha ao gerar boletim Excel.")

        with patch(
            "rdo.views.generate_rdo_xlsx",
            return_value=(_make_error_record(ExportType.RDO_XLSX), None),
        ):
            resp = self.client.post(
                reverse("rdo:rdo_export_xlsx", args=[self.daily_log.pk]),
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, secret_detail)
            self.assertContains(resp, "Falha ao gerar RDO Excel.")
