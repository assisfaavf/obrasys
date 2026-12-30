from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from billing.models import FinancialStatus, MeasurementPeriod, WorkflowStatus
from billing.templatetags.billing_format import (
    financial_label,
    financial_pill,
    project_status_label,
    project_status_pill,
    workflow_label,
    workflow_pill,
)
from core.models import Client, Project


class UiProjectAndMeasurementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username="admin_ui2", password="x")
        cls.client_obj = Client.objects.create(name="Cliente UI-2")
        cls.project = Project.objects.create(
            name="Residencial Mirante",
            client=cls.client_obj,
            status="IN_PROGRESS",
        )
        cls.period_draft = MeasurementPeriod.objects.create(
            project=cls.project,
            number=1,
            ref_month=date(2026, 11, 1),
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
            workflow_status=WorkflowStatus.DRAFT,
            financial_status=FinancialStatus.OPEN,
            total_total_snapshot=Decimal("15000.00"),
        )
        cls.period_final = MeasurementPeriod.objects.create(
            project=cls.project,
            number=2,
            ref_month=date(2026, 12, 1),
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            due_date=date(2026, 12, 10),
            workflow_status=WorkflowStatus.FINALIZED,
            financial_status=FinancialStatus.OVERDUE,
            total_total_snapshot=Decimal("28500.00"),
            total_indexed_snapshot=Decimal("29100.50"),
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_ptbr_status_template_filters(self):
        self.assertEqual(workflow_label("DRAFT"), "Rascunho")
        self.assertEqual(workflow_label("IN_REVIEW"), "Em avaliação")
        self.assertEqual(workflow_label("AUTHORIZED"), "Autorizada")
        self.assertEqual(workflow_pill("AUTHORIZED"), "status-pill-ok")
        self.assertEqual(workflow_pill("CANCELLED"), "status-pill-danger")
        self.assertEqual(financial_label("PARTIALLY_PAID"), "Parcialmente pago")
        self.assertEqual(financial_label("OVERDUE"), "Vencido")
        self.assertEqual(financial_pill("OVERDUE"), "status-pill-danger")
        self.assertEqual(project_status_label("IN_PROGRESS"), "Em andamento")
        self.assertEqual(project_status_pill("DONE"), "status-pill-ok")

    def test_project_detail_prioritizes_measurements_and_collapses_locations(self):
        resp = self.client.get(reverse("billing:project_detail", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertContains(resp, "Em andamento")
        self.assertContains(resp, "Rascunho")
        self.assertContains(resp, "Finalizada")
        self.assertContains(resp, "R$ 29.100,50")
        self.assertContains(resp, "admin-accordion")

        # Medicoes deve aparecer ANTES da secao recolhivel de locais/template
        medicoes_pos = html.index('id="medicoes"')
        accordion_pos = html.index("Locais da obra e template de locais")
        self.assertLess(medicoes_pos, accordion_pos)

    def test_measurement_detail_renders_stepper_tabs_kpis_and_export_toolbar(self):
        resp = self.client.get(reverse("billing:measurement_detail", args=[self.period_final.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "workflow-stepper")
        self.assertContains(resp, "data-ui-tabs")
        self.assertContains(resp, 'aria-controls="tab-contratados"')
        self.assertContains(resp, 'aria-controls="tab-extras"')
        self.assertContains(resp, 'aria-controls="pagamentos"')
        self.assertContains(resp, 'aria-controls="tab-workflow"')
        self.assertContains(resp, 'aria-controls="tab-dados"')
        self.assertContains(resp, "export-toolbar")
        self.assertContains(resp, "Finalizada")
        self.assertContains(resp, "Vencido")
        self.assertContains(resp, "R$ 29.100,50")
        self.assertContains(resp, 'class="measurement-table"')
        self.assertContains(resp, "Qtd.<br>per&iacute;odo")
        self.assertContains(resp, "Valor<br>per&iacute;odo")
        self.assertContains(resp, ">Acum.<")
        # CSS deve estar no <head> e nao no <body>
        html = resp.content.decode("utf-8")
        self.assertLess(html.index("billing/measurement_detail.css"), html.index("</head>"))

    def test_receivables_uses_design_system_without_local_style_block(self):
        resp = self.client.get(reverse("billing:receivables"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "<style>")
        self.assertContains(resp, "Residencial Mirante")
        self.assertContains(resp, "Finalizada")
        self.assertContains(resp, 'class="num')
