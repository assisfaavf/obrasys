from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from billing.models import MeasurementPeriod
from core.models import Client, Project, ProjectMembership
from rdo.models import DailyWorkLog
from stock.models import StockLocation, StockLocationType


class UiShellAndNavigationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username="admin_ui_shell", password="x")
        cls.client_obj = Client.objects.create(name="Cliente Shell")
        cls.project_a = Project.objects.create(
            name="Residencial Atlântico",
            client=cls.client_obj,
            status="IN_PROGRESS",
        )
        cls.project_b = Project.objects.create(
            name="Edifício Horizonte",
            client=cls.client_obj,
            status="PLANNED",
        )
        cls.loc_a = StockLocation.objects.create(
            code="ALM-ATL",
            name="Almoxarifado Atlântico",
            location_type=StockLocationType.PROJECT,
            project=cls.project_a,
        )
        cls.period_a = MeasurementPeriod.objects.create(
            project=cls.project_a,
            number=1,
            ref_month=date(2026, 12, 1),
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
        )
        cls.rdo_a = DailyWorkLog.objects.create(
            project=cls.project_a,
            log_date=date(2026, 12, 20),
            responsible_name="Eng. Teste",
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_login_page_has_minimal_auth_shell_without_sidebar_or_breadcrumbs(self):
        self.client.logout()
        resp = self.client.get(reverse("login"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "is-auth-page")
        self.assertContains(resp, "site-header-minimal")
        self.assertNotContains(resp, "app-sidebar")
        self.assertNotContains(resp, "topbar-breadcrumbs")
        self.assertNotContains(resp, "data-obrasys-back")

    def test_home_and_project_list_render_sidebar_and_status_pills(self):
        home_resp = self.client.get(reverse("billing:home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, "app-sidebar")
        self.assertContains(home_resp, "data-sidebar-toggle")
        self.assertContains(home_resp, "Residencial Atlântico")
        self.assertContains(home_resp, "Em andamento")
        self.assertNotContains(home_resp, "Obra ativa")

        list_resp = self.client.get(reverse("billing:project_list"))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, "topbar-breadcrumbs")
        self.assertContains(list_resp, "status-pill-info")
        self.assertContains(list_resp, "status-pill-neutral")

    def test_active_project_context_and_breadcrumbs_appear_across_project_modules(self):
        # Detalhe da obra
        detail_resp = self.client.get(reverse("billing:project_detail", args=[self.project_a.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Obra ativa")
        self.assertContains(detail_resp, "Residencial Atlântico")
        self.assertContains(detail_resp, reverse("stock:project_stock", args=[self.project_a.pk]))
        self.assertContains(detail_resp, reverse("rdo:project_rdo_list", args=[self.project_a.pk]))

        # Detalhe da medicao (URL sem project_id -> resolve via measurement_id)
        meas_resp = self.client.get(reverse("billing:measurement_detail", args=[self.period_a.pk]))
        self.assertEqual(meas_resp.status_code, 200)
        self.assertContains(meas_resp, "Obra ativa")
        self.assertContains(meas_resp, "Residencial Atlântico")
        self.assertEqual(meas_resp.context["nav_project"].pk, self.project_a.pk)
        self.assertEqual(meas_resp.context["nav_project_section"], "measurements")

        # Detalhe do RDO (URL sem project_id -> resolve via daily_log_id)
        rdo_resp = self.client.get(reverse("rdo:daily_log_detail", args=[self.rdo_a.pk]))
        self.assertEqual(rdo_resp.status_code, 200)
        self.assertEqual(rdo_resp.context["nav_project"].pk, self.project_a.pk)
        self.assertEqual(rdo_resp.context["nav_project_section"], "rdo")

        # Estoque da obra
        stock_resp = self.client.get(reverse("stock:project_stock", args=[self.project_a.pk]))
        self.assertEqual(stock_resp.status_code, 200)
        self.assertEqual(stock_resp.context["nav_project"].pk, self.project_a.pk)
        self.assertEqual(stock_resp.context["nav_project_section"], "stock")

    def test_contextual_sidebar_respects_rbac_permissions_and_project_isolation(self):
        User = get_user_model()
        eng = User.objects.create_user(username="eng_shell", is_staff=True)
        eng.user_permissions.add(
            Permission.objects.get(content_type__app_label="core", codename="view_project"),
            Permission.objects.get(content_type__app_label="stock", codename="view_stockbalance"),
        )
        ProjectMembership.objects.create(user=eng, project=self.project_a)
        self.client.force_login(eng)

        # Na obra autorizada: ve Estoque da obra, mas NAO ve Recebimentos/Saidas (sem add_stockmovement)
        resp_ok = self.client.get(reverse("billing:project_detail", args=[self.project_a.pk]))
        self.assertEqual(resp_ok.status_code, 200)
        self.assertContains(resp_ok, reverse("stock:project_stock", args=[self.project_a.pk]))
        self.assertNotContains(resp_ok, reverse("stock:project_receipts", args=[self.project_a.pk]))
        self.assertNotContains(resp_ok, reverse("stock:project_issues", args=[self.project_a.pk]))

        # Em outra obra nao autorizada: bloqueado por 403
        resp_denied = self.client.get(reverse("billing:project_detail", args=[self.project_b.pk]))
        self.assertEqual(resp_denied.status_code, 403)
