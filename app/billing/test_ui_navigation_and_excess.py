from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from billing.models import (
    MeasurementLine,
    MeasurementPeriod,
    PredefinedEnvironment,
)
from billing.services.measurement_lines import add_or_merge_contracted_line
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from rdo.models import DailyWorkLog

User = get_user_model()


class HierarchicalBackButtonAndExcessDisplayTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="ui_admin",
            email="ui_admin@example.com",
            password="secret",
        )
        self.client.force_login(self.admin)

        self.client_obj = Client.objects.create(name="Cliente UI", document="99888777000166")
        self.project = Project.objects.create(client=self.client_obj, name="Obra UI Navegacao")
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.discipline = Discipline.objects.create(name="Hidraulica")
        self.location = ProjectLocation.objects.create(
            project=self.project,
            code="PAV-01",
            name="Pavimento 01",
            order_index=1,
        )
        self.item_ok = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.01",
            description="Tubo PVC 50mm",
            unit=self.unit_m,
            qty_contracted=Decimal("50.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
        )
        self.item_excess = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.02",
            description="Tubo PVC 100mm",
            unit=self.unit_m,
            qty_contracted=Decimal("20.000"),
            pu_material=Decimal("20.0000"),
            pu_labor=Decimal("10.0000"),
        )
        self.period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 4, 1),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.line_ok, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item_ok,
            location=self.location,
            qty_period=Decimal("10.000"),
            application_date=date(2026, 4, 10),
            created_by=self.admin,
        )
        self.line_excess, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item_excess,
            location=self.location,
            qty_period=Decimal("25.000"),
            application_date=date(2026, 4, 10),
            excess_justification="Trecho revisado em projeto executivo",
            created_by=self.admin,
        )
        self.history_excess = self.line_excess.histories.first()
        self.environment = PredefinedEnvironment.objects.create(
            project=self.project,
            name="Banheiro Tipo",
        )
        self.rdo = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 4, 10),
            responsible_name="Eng. UI",
            created_by=self.admin,
        )

    def _assert_back_href(self, url: str, expected_parent_url: str):
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200, f"Falha ao abrir {url}")
        expected_snippet = f'href="{expected_parent_url}" data-obrasys-back'
        self.assertContains(
            resp,
            expected_snippet,
            msg_prefix=f"Esperado botao voltar de {url} apontando para {expected_parent_url}",
        )

    def test_back_button_script_does_not_use_browser_history_back(self):
        js_path = Path(settings.BASE_DIR) / "static" / "js" / "obrasys_form_feedback.js"
        content = js_path.read_text(encoding="utf-8")
        self.assertNotIn("history.back()", content)

    def test_hierarchical_parent_back_urls_across_modules(self):
        home_url = reverse("billing:home")
        projects_url = reverse("billing:project_list")
        project_url = reverse("billing:project_detail", args=[self.project.pk])
        meas_url = reverse("billing:measurement_detail", args=[self.period.pk])
        line_edit_url = reverse("billing:line_edit", args=[self.line_excess.pk])
        env_list_url = reverse("billing:predefined_environment_list", args=[self.project.pk])
        env_detail_url = reverse("billing:predefined_environment_detail", args=[self.environment.pk])
        rdo_list_url = reverse("rdo:project_rdo_list", args=[self.project.pk])
        stock_home_url = reverse("stock:reports_home")
        project_stock_url = reverse("stock:project_stock", args=[self.project.pk])

        # Home nao exibe botao voltar
        self.assertNotContains(self.client.get(home_url), "data-obrasys-back")

        cases = [
            (projects_url, home_url),
            (project_url, projects_url),
            (reverse("billing:measurement_new", args=[self.project.pk]), project_url),
            (meas_url, project_url),
            (reverse("billing:measurement_bulk_materials_add", args=[self.period.pk]), meas_url),
            (reverse("billing:measurement_rdo_import", args=[self.period.pk]), meas_url),
            (line_edit_url, meas_url),
            (reverse("billing:line_delete", args=[self.line_ok.pk]), meas_url),
            (reverse("billing:line_history_edit", args=[self.history_excess.pk]), line_edit_url),
            (env_list_url, project_url),
            (reverse("billing:predefined_environment_create", args=[self.project.pk]), env_list_url),
            (env_detail_url, env_list_url),
            (reverse("billing:predefined_environment_edit", args=[self.environment.pk]), env_detail_url),
            (rdo_list_url, project_url),
            (reverse("rdo:daily_log_new", args=[self.project.pk]), rdo_list_url),
            (reverse("rdo:daily_log_detail", args=[self.rdo.pk]), rdo_list_url),
            (reverse("rdo:work_order", args=[self.project.pk]), rdo_list_url),
            (stock_home_url, home_url),
            (reverse("stock:report_by_location"), stock_home_url),
            (reverse("stock:report_movements"), stock_home_url),
            (project_stock_url, project_url),
            (reverse("stock:project_stock_balances", args=[self.project.pk]), project_stock_url),
            (reverse("stock:project_stock_report", args=[self.project.pk]), project_stock_url),
            (reverse("stock:project_receipts", args=[self.project.pk]), project_stock_url),
        ]
        for page_url, parent_url in cases:
            with self.subTest(page=page_url, parent=parent_url):
                self._assert_back_href(page_url, parent_url)

    def test_measurement_detail_highlights_accumulated_and_balance_without_extra_row(self):
        resp = self.client.get(reverse("billing:measurement_detail", args=[self.period.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # Nao deve renderizar a linha extra quebrando a tabela
        self.assertNotIn('class="errors">\n                Excedente detectado:', html)
        self.assertNotIn("<td colspan=\"10\" class=\"errors\">", html)

        # Exatamente 2 celulas (Acumulado e Saldo) destacadas em vermelho para a linha com excedente
        self.assertEqual(html.count('class="cell-excess"'), 2)

    def test_line_edit_displays_excess_alert_only_when_line_has_excess(self):
        resp_excess = self.client.get(reverse("billing:line_edit", args=[self.line_excess.pk]))
        self.assertEqual(resp_excess.status_code, 200)
        self.assertContains(resp_excess, 'class="excess-alert-box"')
        self.assertContains(resp_excess, "Excedente detectado neste material")
        self.assertContains(resp_excess, "5,00")
        self.assertContains(resp_excess, "150,00")
        self.assertContains(resp_excess, "Trecho revisado em projeto executivo")

        resp_ok = self.client.get(reverse("billing:line_edit", args=[self.line_ok.pk]))
        self.assertEqual(resp_ok.status_code, 200)
        self.assertNotContains(resp_ok, 'class="excess-alert-box"')
