from datetime import date
from decimal import Decimal
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    SettlementMethod,
    WorkflowStatus,
)
from catalog.models import BudgetItem, Unit
from core.models import Client, Project, ProjectLocation, ProjectMembership, ProjectStage
from core.rbac import ROLE_ADMIN, ROLE_ENGINEER, ROLE_FINANCE, ROLE_WAREHOUSE, seed_rbac_groups
from exports.models import ExportStatus, ExportType, MeasurementExport
from rdo.models import DailyWorkLog
from stock.models import StockLocation, StockLocationType


@override_settings(ROOT_URLCONF="config.urls")
class RbacAndProjectPermissionsTests(TestCase):
    def setUp(self):
        seed_rbac_groups()
        user_model = get_user_model()

        self.admin_user = self._make_role_user(user_model, "rbac-admin", ROLE_ADMIN)
        self.engineer_user = self._make_role_user(user_model, "rbac-eng", ROLE_ENGINEER)
        self.warehouse_user = self._make_role_user(user_model, "rbac-almox", ROLE_WAREHOUSE)
        self.finance_user = self._make_role_user(user_model, "rbac-fin", ROLE_FINANCE)
        self.bare_staff = user_model.objects.create_user(
            username="rbac-bare-staff",
            password="secret",
            is_staff=True,
        )

        self.client_obj = Client.objects.create(name="Cliente RBAC")
        self.project_a = Project.objects.create(name="Obra Alpha", client=self.client_obj)
        self.project_b = Project.objects.create(name="Obra Beta", client=self.client_obj)
        self.location_a = ProjectLocation.objects.create(project=self.project_a, code="P1", name="Pav 1")
        self.stage_a = ProjectStage.objects.create(project=self.project_a, code="1", name="Etapa 1")
        self.stage_b = ProjectStage.objects.create(project=self.project_b, code="1", name="Etapa 1 B")
        self.unit = Unit.objects.create(code="un", name="Unidade")

        self.item_a = BudgetItem.objects.create(
            project=self.project_a,
            eap_code="1.1",
            description="Item A",
            unit=self.unit,
            qty_contracted=Decimal("50"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        self.item_b = BudgetItem.objects.create(
            project=self.project_b,
            eap_code="1.1",
            description="Item B",
            unit=self.unit,
            qty_contracted=Decimal("50"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        self.period_a = MeasurementPeriod.objects.create(
            project=self.project_a,
            number=1,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            workflow_status=WorkflowStatus.DRAFT,
        )
        self.period_b = MeasurementPeriod.objects.create(
            project=self.project_b,
            number=1,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            workflow_status=WorkflowStatus.DRAFT,
        )
        self.rdo_a = DailyWorkLog.objects.create(
            project=self.project_a,
            log_date=date(2026, 6, 10),
            responsible_name="Eng A",
        )
        self.rdo_b = DailyWorkLog.objects.create(
            project=self.project_b,
            log_date=date(2026, 6, 10),
            responsible_name="Eng B",
        )
        self.warehouse_a = StockLocation.objects.create(
            code="ALM-A",
            name="Almox A",
            location_type=StockLocationType.PROJECT,
            project=self.project_a,
            application_issues_enabled=True,
        )
        self.warehouse_b = StockLocation.objects.create(
            code="ALM-B",
            name="Almox B",
            location_type=StockLocationType.PROJECT,
            project=self.project_b,
            application_issues_enabled=True,
        )

    @staticmethod
    def _make_role_user(user_model, username: str, role_name: str):
        user = user_model.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="secret",
            is_staff=True,
        )
        user.groups.add(Group.objects.get(name=role_name))
        return user

    def test_seed_rbac_groups_command_is_idempotent(self):
        call_command("seed_rbac_groups")
        call_command("seed_rbac_groups")
        for role in (ROLE_ADMIN, ROLE_ENGINEER, ROLE_WAREHOUSE, ROLE_FINANCE):
            group = Group.objects.get(name=role)
            self.assertGreater(group.permissions.count(), 0)

    def test_bare_staff_without_role_is_denied_across_modules_and_api(self):
        self.client.force_login(self.bare_staff)
        protected_urls = [
            reverse("billing:project_list"),
            reverse("billing:project_detail", args=[self.project_a.id]),
            reverse("billing:measurement_new", args=[self.project_a.id]),
            reverse("billing:measurement_detail", args=[self.period_a.id]),
            reverse("rdo:project_rdo_list", args=[self.project_a.id]),
            reverse("stock:reports_home"),
            reverse("stock:project_stock", args=[self.project_a.id]),
            reverse("stock:receipts"),
            reverse("stock:issues"),
        ]
        for url in protected_urls:
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 403)

        api = APIClient()
        api.force_authenticate(user=self.bare_staff)
        for route in (
            "api:project-list",
            "api:budgetitem-list",
            "api:projectstage-list",
            "api:measurementperiod-list",
            "api:dailyworklog-list",
        ):
            with self.subTest(route=route):
                self.assertEqual(api.get(reverse(route)).status_code, 403)

    def test_role_matrix_enforces_domain_boundaries(self):
        # Engenheiro: acessa billing/rdo/stock leitura; bloqueado em movimentação de estoque e lançamento financeiro
        self.client.force_login(self.engineer_user)
        self.assertEqual(self.client.get(reverse("billing:project_detail", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("billing:measurement_new", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("rdo:project_rdo_list", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:project_stock", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:receipts")).status_code, 403)
        self.assertEqual(self.client.get(reverse("stock:issues")).status_code, 403)
        resp_eng_settle = self.client.post(
            reverse("billing:measurement_detail", args=[self.period_a.id]),
            {
                "action": "add_settlement",
                "settlement-event_date": "2026-06-15",
                "settlement-amount": "10.00",
                "settlement-method": SettlementMethod.PIX,
            },
        )
        self.assertEqual(resp_eng_settle.status_code, 403)

        # Almoxarife: acessa estoque/recebimento/saídas; bloqueado em medições, RDO e exports
        self.client.force_login(self.warehouse_user)
        self.assertEqual(self.client.get(reverse("billing:project_detail", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:project_stock", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:receipts")).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:issues")).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:reports_home")).status_code, 200)
        self.assertEqual(self.client.get(reverse("billing:measurement_detail", args=[self.period_a.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("rdo:project_rdo_list", args=[self.project_a.id])).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("billing:measurement_export_xlsx", args=[self.period_a.id])).status_code,
            403,
        )

        # Financeiro: visualiza medição, registra pagamento, exporta; bloqueado em edição de medição, RDO e estoque
        finalized = MeasurementPeriod.objects.create(
            project=self.project_a,
            number=2,
            ref_month=date(2026, 7, 1),
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 31),
            workflow_status=WorkflowStatus.FINALIZED,
            total_total_snapshot=Decimal("100.00"),
        )
        self.client.force_login(self.finance_user)
        self.assertEqual(self.client.get(reverse("billing:measurement_detail", args=[finalized.id])).status_code, 200)
        resp_fin_settle = self.client.post(
            reverse("billing:measurement_detail", args=[finalized.id]),
            {
                "action": "add_settlement",
                "settlement-event_date": "2026-07-15",
                "settlement-amount": "40.00",
                "settlement-method": SettlementMethod.PIX,
            },
        )
        self.assertEqual(resp_fin_settle.status_code, 302)
        self.assertEqual(finalized.settlements.count(), 1)
        self.assertEqual(self.client.get(reverse("billing:measurement_new", args=[self.project_a.id])).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("billing:measurement_detail", args=[self.period_a.id]),
                {"action": "finalize"},
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get(reverse("rdo:project_rdo_list", args=[self.project_a.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("stock:reports_home")).status_code, 403)

    def test_project_membership_isolates_views_and_api_while_admin_keeps_global_access(self):
        ProjectMembership.objects.create(user=self.engineer_user, project=self.project_a)
        ProjectMembership.objects.create(user=self.warehouse_user, project=self.project_a)
        ProjectMembership.objects.create(user=self.admin_user, project=self.project_a)

        # Engenheiro restrito à Obra Alpha não acessa Obra Beta
        self.client.force_login(self.engineer_user)
        list_resp = self.client.get(reverse("billing:project_list"))
        self.assertContains(list_resp, "Obra Alpha")
        self.assertNotContains(list_resp, "Obra Beta")
        self.assertEqual(self.client.get(reverse("billing:project_detail", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("billing:project_detail", args=[self.project_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("billing:measurement_detail", args=[self.period_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("rdo:project_rdo_list", args=[self.project_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("stock:project_stock", args=[self.project_b.id])).status_code, 403)

        # Almoxarife restrito à Obra Alpha não acessa estoque/recebimento/saídas da Obra Beta
        self.client.force_login(self.warehouse_user)
        self.assertEqual(self.client.get(reverse("stock:project_receipts", args=[self.project_a.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse("stock:project_receipts", args=[self.project_b.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("stock:project_issues", args=[self.project_b.id])).status_code, 403)

        # API REST filtra querysets por obra vinculada
        api = APIClient()
        api.force_authenticate(user=self.engineer_user)
        projects_data = api.get(reverse("api:project-list")).json()["results"]
        self.assertEqual([row["id"] for row in projects_data], [self.project_a.id])
        periods_data = api.get(reverse("api:measurementperiod-list")).json()["results"]
        self.assertEqual([row["id"] for row in periods_data], [self.period_a.id])
        rdos_data = api.get(reverse("api:dailyworklog-list")).json()["results"]
        self.assertEqual([row["id"] for row in rdos_data], [self.rdo_a.id])
        self.assertEqual(api.get(reverse("api:project-detail", args=[self.project_b.id])).status_code, 404)

        # Administrador mantém acesso global mesmo com vínculo
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(reverse("billing:project_detail", args=[self.project_b.id])).status_code, 200)
        api.force_authenticate(user=self.admin_user)
        admin_projects = api.get(reverse("api:project-list")).json()["results"]
        self.assertEqual({row["id"] for row in admin_projects}, {self.project_a.id, self.project_b.id})

    def test_export_views_record_created_by_audit_user(self):
        MeasurementLine.objects.create(
            period=self.period_a,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=self.item_a,
            location=self.location_a,
            qty_period=Decimal("5"),
        )
        self.client.force_login(self.finance_user)
        with tempfile.TemporaryDirectory() as tmp:
            with patch("exports.services.xlsx_boletim.get_template_path", side_effect=FileNotFoundError("missing")):
                resp = self.client.post(reverse("billing:measurement_export_xlsx", args=[self.period_a.id]))
            self.assertEqual(resp.status_code, 302)
            boletim_export = MeasurementExport.objects.filter(
                project=self.project_a,
                export_type=ExportType.XLSX_BOLETIM,
            ).latest("id")
            self.assertEqual(boletim_export.created_by, self.finance_user)

            # RDO export audit com Engenheiro
            self.client.force_login(self.engineer_user)
            with patch("rdo.services.rdo_export.get_template_path", side_effect=FileNotFoundError("missing")):
                resp_rdo = self.client.post(reverse("rdo:rdo_export_xlsx", args=[self.rdo_a.id]))
            self.assertEqual(resp_rdo.status_code, 302)
            rdo_export = MeasurementExport.objects.filter(
                project=self.project_a,
                export_type=ExportType.RDO_XLSX,
            ).latest("id")
            self.assertEqual(rdo_export.created_by, self.engineer_user)

    def test_obrasys_login_and_logout_flow_with_header_controls(self):
        # Visitante anônimo em rota protegida é redirecionado para /login/
        protected_url = reverse("billing:project_list")
        anon_resp = self.client.get(protected_url)
        self.assertRedirects(anon_resp, f"{reverse('login')}?next={protected_url}")

        # Tela de login renderiza apenas logo/Obrasys (sem topnav, sem Entrar no header e sem botão Voltar)
        login_page = self.client.get(reverse("login"))
        self.assertEqual(login_page.status_code, 200)
        self.assertContains(login_page, "Acessar o Obrasys")
        self.assertContains(login_page, 'name="username"')
        self.assertContains(login_page, 'name="password"')
        self.assertNotContains(login_page, 'class="topnav"')
        self.assertNotContains(login_page, 'data-obrasys-back')
        self.assertNotContains(login_page, f'href="{reverse("login")}')

        # Login via POST redireciona para next e exibe nome, perfil, botão Sair e botão Voltar
        login_resp = self.client.post(
            reverse("login"),
            {
                "username": self.engineer_user.username,
                "password": "secret",
                "next": protected_url,
            },
            follow=True,
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertContains(login_resp, self.engineer_user.username)
        self.assertContains(login_resp, ROLE_ENGINEER)
        self.assertContains(login_resp, f'action="{reverse("logout")}"')
        self.assertContains(login_resp, ">Sair<")
        self.assertContains(login_resp, 'data-obrasys-back')

        # Logout via POST encerra a sessão e redireciona para /login/
        logout_resp = self.client.post(reverse("logout"))
        self.assertRedirects(logout_resp, reverse("login"))
        after_logout = self.client.get(protected_url)
        self.assertRedirects(after_logout, f"{reverse('login')}?next={protected_url}")

    def test_role_ui_hides_inaccessible_options_for_warehouse_and_finance(self):
        # Almoxarife na tela da obra vê Estoque da obra, mas não vê Nova medição, RDO, Ambientes, Sienge nem tabela Medições
        self.client.force_login(self.warehouse_user)
        almox_proj = self.client.get(reverse("billing:project_detail", args=[self.project_a.id]))
        self.assertEqual(almox_proj.status_code, 200)
        self.assertContains(almox_proj, "Estoque da obra")
        self.assertNotContains(almox_proj, reverse("billing:measurement_new", args=[self.project_a.id]))
        self.assertNotContains(almox_proj, reverse("rdo:project_rdo_list", args=[self.project_a.id]))
        self.assertNotContains(almox_proj, reverse("billing:predefined_environment_list", args=[self.project_a.id]))
        self.assertNotContains(almox_proj, reverse("billing:project_export_sienge_master", args=[self.project_a.id]))
        self.assertNotContains(almox_proj, 'id="medicoes"')

        # Financeiro na tela da obra vê Medições e Sienge, mas não vê Estoque, RDO, Ambientes nem Nova medição
        self.client.force_login(self.finance_user)
        fin_home = self.client.get(reverse("billing:home"))
        self.assertNotContains(fin_home, reverse("stock:reports_home"))
        fin_proj = self.client.get(reverse("billing:project_detail", args=[self.project_a.id]))
        self.assertEqual(fin_proj.status_code, 200)
        self.assertContains(fin_proj, 'id="medicoes"')
        self.assertNotContains(fin_proj, reverse("stock:project_stock", args=[self.project_a.id]))
        self.assertNotContains(fin_proj, reverse("billing:measurement_new", args=[self.project_a.id]))
        self.assertNotContains(fin_proj, reverse("rdo:project_rdo_list", args=[self.project_a.id]))
        self.assertNotContains(fin_proj, 'value="save_location_template"')

        # Financeiro na medição vê pagamento, mas não vê Finalizar/Adicionar linhas/Estoque
        fin_meas = self.client.get(reverse("billing:measurement_detail", args=[self.period_a.id]))
        self.assertEqual(fin_meas.status_code, 200)
        self.assertContains(fin_meas, "Novo pagamento/abatimento")
        self.assertNotContains(fin_meas, 'value="finalize"')
        self.assertNotContains(fin_meas, 'value="add_contracted"')
        self.assertNotContains(fin_meas, reverse("stock:project_stock", args=[self.project_a.id]))

    def test_admin_project_membership_allows_linking_user_to_multiple_projects_at_once(self):
        self.client.force_login(self.admin_user)
        add_url = reverse("admin:core_projectmembership_add")
        get_resp = self.client.get(add_url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, 'name="projects"')

        post_resp = self.client.post(
            add_url,
            {
                "user": str(self.engineer_user.id),
                "projects": [str(self.project_a.id), str(self.project_b.id)],
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        linked = set(
            ProjectMembership.objects.filter(user=self.engineer_user).values_list("project_id", flat=True)
        )
        self.assertEqual(linked, {self.project_a.id, self.project_b.id})
