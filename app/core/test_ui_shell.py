from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from billing.models import MeasurementPeriod
from catalog.models import Unit
from core.models import Client, Project, ProjectMembership
from rdo.models import DailyWorkLog
from stock.models import Material, StockLocation, StockLocationType, StockMovementType
from stock.services import register_stock_movement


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
        cls.loc_b = StockLocation.objects.create(
            code="ALM-HOR",
            name="Almoxarifado Horizonte",
            location_type=StockLocationType.PROJECT,
            project=cls.project_b,
        )
        cls.unit = Unit.objects.create(code="UN", name="Unidade")
        cls.mat_a = Material.objects.create(
            code="MAT-ATL-1",
            name="Cabo Flexível Atlântico",
            unit=cls.unit,
            project=cls.project_a,
        )
        cls.mat_b = Material.objects.create(
            code="MAT-HOR-1",
            name="Tubo Horizonte",
            unit=cls.unit,
            project=cls.project_b,
        )
        register_stock_movement(
            material=cls.mat_a,
            location=cls.loc_a,
            movement_type=StockMovementType.IN,
            quantity=Decimal("25"),
            created_by=cls.admin,
            note="Saldo inicial teste A",
        )
        register_stock_movement(
            material=cls.mat_b,
            location=cls.loc_b,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
            created_by=cls.admin,
            note="Saldo inicial teste B",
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

    def test_login_page_has_minimal_header_without_obrasys_button_or_sidebar(self):
        self.client.logout()
        resp = self.client.get(reverse("login"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "is-auth-page")
        self.assertContains(resp, "site-header-minimal")
        self.assertContains(resp, "login-brand-mark")
        self.assertContains(resp, "favicon-512.png")
        self.assertNotContains(resp, "brand-name")
        self.assertNotContains(resp, "app-sidebar")
        self.assertNotContains(resp, "topbar-breadcrumbs")
        self.assertNotContains(resp, "data-obrasys-back")

    def test_home_and_sidebar_branding_and_zero_flicker_script(self):
        home_resp = self.client.get(reverse("billing:home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, "app-sidebar")
        self.assertContains(home_resp, "data-sidebar-toggle")
        self.assertContains(home_resp, "data-theme-toggle")
        self.assertContains(home_resp, "obrasys.theme")
        self.assertContains(home_resp, "sidebar-no-transition")
        # Sidebar expanded uses only centered SPATE logo (no Obrasys text button) and collapsed uses desktop icon
        self.assertContains(home_resp, "obrasys-192.png")
        self.assertNotContains(home_resp, "brand-compact-mark")
        self.assertNotContains(home_resp, "brand-name")
        # Home panel no longer duplicates project list
        self.assertNotContains(home_resp, "Obras cadastradas")
        self.assertNotContains(home_resp, "Ver todas as obras")
        self.assertNotContains(home_resp, "Obra ativa")

        list_resp = self.client.get(reverse("billing:project_list"))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, "topbar-breadcrumbs")
        self.assertContains(list_resp, "status-pill-info")
        self.assertContains(list_resp, "status-pill-neutral")

    def test_stock_by_project_route_and_consolidated_balances_screen(self):
        reports_home = self.client.get(reverse("stock:reports_home"))
        self.assertEqual(reports_home.status_code, 200)
        by_project_url = reverse("stock:report_by_project")
        by_location_url = reverse("stock:report_by_location")
        self.assertContains(reports_home, f'href="{by_project_url}"')
        self.assertContains(reports_home, "Saldos de estoque")
        self.assertNotContains(reports_home, "Saldo por material")

        # Estoque por obra exibe saldos segmentados por obra
        proj_stock_resp = self.client.get(by_project_url)
        self.assertEqual(proj_stock_resp.status_code, 200)
        self.assertContains(proj_stock_resp, "Estoque por obra")
        self.assertContains(proj_stock_resp, "Residencial Atlântico")
        self.assertContains(proj_stock_resp, "Cabo Flexível Atlântico")
        self.assertContains(proj_stock_resp, "Edifício Horizonte")
        self.assertContains(proj_stock_resp, "Tubo Horizonte")

        # Filtro por obra especifica
        filtered_resp = self.client.get(by_project_url, {"project": self.project_a.pk})
        self.assertEqual(filtered_resp.status_code, 200)
        self.assertContains(filtered_resp, "Cabo Flexível Atlântico")
        self.assertNotContains(filtered_resp, "Tubo Horizonte")

        # Tela consolidada "Saldos de estoque" + redirect preservando filtros na rota legada
        balances_resp = self.client.get(by_location_url)
        self.assertEqual(balances_resp.status_code, 200)
        self.assertContains(balances_resp, "Saldos de estoque")
        self.assertNotContains(balances_resp, "Saldo por material")

        legacy_resp = self.client.get(reverse("stock:report_by_material"), {"material": self.mat_a.pk})
        self.assertEqual(legacy_resp.status_code, 302)
        self.assertIn(by_location_url, legacy_resp["Location"])
        self.assertIn(f"material={self.mat_a.pk}", legacy_resp["Location"])

    def test_admin_header_renders_back_button(self):
        admin_index = self.client.get(reverse("admin:index"))
        self.assertEqual(admin_index.status_code, 200)
        self.assertContains(admin_index, "data-admin-back")
        self.assertContains(admin_index, f'href="{reverse("billing:home")}"')

        admin_projects = self.client.get(reverse("admin:core_project_changelist"))
        self.assertEqual(admin_projects.status_code, 200)
        self.assertContains(admin_projects, "data-admin-back")
        self.assertContains(admin_projects, f'href="{reverse("admin:index")}"')

    def test_active_project_context_and_breadcrumbs_appear_across_project_modules(self):
        detail_resp = self.client.get(reverse("billing:project_detail", args=[self.project_a.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Obra ativa")
        self.assertContains(detail_resp, "Residencial Atlântico")
        self.assertContains(detail_resp, reverse("stock:project_stock", args=[self.project_a.pk]))
        self.assertContains(detail_resp, reverse("rdo:project_rdo_list", args=[self.project_a.pk]))

        meas_resp = self.client.get(reverse("billing:measurement_detail", args=[self.period_a.pk]))
        self.assertEqual(meas_resp.status_code, 200)
        self.assertEqual(meas_resp.context["nav_project"].pk, self.project_a.pk)
        self.assertEqual(meas_resp.context["nav_project_section"], "measurements")

        rdo_resp = self.client.get(reverse("rdo:daily_log_detail", args=[self.rdo_a.pk]))
        self.assertEqual(rdo_resp.status_code, 200)
        self.assertEqual(rdo_resp.context["nav_project"].pk, self.project_a.pk)
        self.assertEqual(rdo_resp.context["nav_project_section"], "rdo")

        stock_resp = self.client.get(reverse("stock:project_stock", args=[self.project_a.pk]))
        self.assertEqual(stock_resp.status_code, 200)
        self.assertEqual(stock_resp.context["nav_project"].pk, self.project_a.pk)
        self.assertEqual(stock_resp.context["nav_project_section"], "stock")

    def test_contextual_sidebar_and_stock_by_project_respect_rbac_isolation(self):
        User = get_user_model()
        eng = User.objects.create_user(username="eng_shell", is_staff=True)
        eng.user_permissions.add(
            Permission.objects.get(content_type__app_label="core", codename="view_project"),
            Permission.objects.get(content_type__app_label="stock", codename="view_stockbalance"),
        )
        ProjectMembership.objects.create(user=eng, project=self.project_a)
        self.client.force_login(eng)

        resp_ok = self.client.get(reverse("billing:project_detail", args=[self.project_a.pk]))
        self.assertEqual(resp_ok.status_code, 200)
        self.assertContains(resp_ok, reverse("stock:project_stock", args=[self.project_a.pk]))
        self.assertNotContains(resp_ok, reverse("stock:project_receipts", args=[self.project_a.pk]))
        self.assertNotContains(resp_ok, reverse("stock:project_issues", args=[self.project_a.pk]))

        # Estoque por obra so mostra a obra autorizada do usuario
        by_proj = self.client.get(reverse("stock:report_by_project"))
        self.assertEqual(by_proj.status_code, 200)
        self.assertContains(by_proj, "Residencial Atlântico")
        self.assertNotContains(by_proj, "Edifício Horizonte")
        self.assertNotContains(by_proj, "Tubo Horizonte")

        resp_denied = self.client.get(reverse("billing:project_detail", args=[self.project_b.pk]))
        self.assertEqual(resp_denied.status_code, 403)

    def test_responsive_table_density_css_and_js_assets(self):
        home_resp = self.client.get(reverse("billing:home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, "js/obrasys_tables.js")

        css_path = Path(settings.BASE_DIR) / "static" / "css" / "obrasys.css"
        css_text = css_path.read_text(encoding="utf-8")
        # Progressive density tokens & safe overflow/truncation classes
        self.assertIn("--tbl-font:", css_text)
        self.assertIn("--tbl-py:", css_text)
        self.assertIn("--tbl-px:", css_text)
        self.assertIn("--cell-trunc-max:", css_text)
        self.assertIn(".cell-truncate", css_text)
        self.assertIn("text-overflow: ellipsis;", css_text)
        self.assertIn("overflow-x: auto;", css_text)
        self.assertIn("is-scrollable", css_text)
        # Never use zoom or transform: scale() as table scaling hack
        self.assertNotIn("zoom:", css_text)
        self.assertNotIn("transform: scale(", css_text)

        js_path = Path(settings.BASE_DIR) / "static" / "js" / "obrasys_tables.js"
        js_text = js_path.read_text(encoding="utf-8")
        self.assertIn("cell-truncate", js_text)
        self.assertIn("is-scrollable", js_text)
        self.assertIn("is-scrolled-end", js_text)

    def test_critical_tables_use_scroll_wrapper_and_density_classes(self):
        urls_with_expected = [
            (reverse("billing:project_list"), ["table-scroll", "cell-truncate-wide", "cell-nowrap"]),
            (reverse("billing:project_detail", args=[self.project_a.pk]), ["table-scroll", "cell-nowrap"]),
            (reverse("billing:measurement_detail", args=[self.period_a.pk]), ["table-scroll", "measurement-table"]),
            (reverse("billing:receivables"), ["table-scroll", "stock-data-table"]),
            (reverse("stock:report_by_location"), ["table-scroll", "cell-truncate-wide", "cell-nowrap"]),
            (reverse("stock:report_by_project"), ["table-scroll", "cell-truncate-wide", "cell-nowrap"]),
            (reverse("stock:report_matrix"), ["table-scroll", "stock-data-table"]),
            (reverse("stock:report_movements"), ["table-scroll", "stock-movements-table", "cell-truncate"]),
            (reverse("stock:project_stock", args=[self.project_a.pk]), ["table-scroll", "cell-truncate-wide", "cell-nowrap"]),
        ]
        for url, markers in urls_with_expected:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Falha ao abrir {url}")
            for marker in markers:
                self.assertContains(resp, marker, msg_prefix=f"Faltou {marker} em {url}")
