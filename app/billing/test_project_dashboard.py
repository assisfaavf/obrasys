from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    MeasurementSettlement,
    SettlementMethod,
    SettlementStatus,
    WorkflowStatus,
)
from billing.services.project_dashboard import build_project_executive_dashboard
from catalog.models import BudgetItem, Unit
from core.models import Client, Project, ProjectLocation
from core.rbac import ROLE_ENGINEER, ROLE_FINANCE, ROLE_WAREHOUSE, seed_rbac_groups
from rdo.models import DailyWorkActivityEntry, DailyWorkLog, DailyWorkOccurrence, DailyWorkTeamEntry, OccurrenceType
from stock.models import MeasurementStockPosting, StockLocation, StockLocationType


@override_settings(ROOT_URLCONF="config.urls")
class ProjectExecutiveDashboardTests(TestCase):
    def setUp(self):
        seed_rbac_groups()
        user_model = get_user_model()
        self.superuser = user_model.objects.create_superuser(
            username="dash-admin",
            email="dash-admin@example.com",
            password="secret",
        )
        self.client_obj = Client.objects.create(name="Cliente Painel")
        self.project = Project.objects.create(name="Obra Painel Executivo", client=self.client_obj)
        self.location = ProjectLocation.objects.create(project=self.project, code="T1", name="Torre 1")
        self.unit = Unit.objects.create(code="m", name="Metro")
        self.warehouse = StockLocation.objects.create(
            code="ALM-DASH",
            name="Almoxarifado Painel",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )

    def _make_role_user(self, username: str, role_name: str):
        user = get_user_model().objects.create_user(
            username=username,
            password="secret",
            is_staff=True,
        )
        user.groups.add(Group.objects.get(name=role_name))
        return user

    def test_dashboard_computes_accurate_financial_physical_excess_stock_and_rdo_kpis(self):
        # Contratado total:
        # item_ok: 100 * 10 = 1000.00 (medido 20 = 20%, 200.00)
        # item_near: 100 * 20 = 2000.00 (medido 90 = 90% -> próximo do limite, 1800.00)
        # item_over: 100 * 30 = 3000.00 (medido 120, excess=20 -> excedido 120%, efetivo 100 * 30 = 3000.00)
        # Total contratado = 6000.00 | Executado contratual = 5000.00 (83.33%) | Saldo = 1000.00
        item_ok = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Item Normal",
            unit=self.unit,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("6.0000"),
            pu_labor=Decimal("4.0000"),
        )
        item_near = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.2",
            description="Item Proximo Limite",
            unit=self.unit,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("12.0000"),
            pu_labor=Decimal("8.0000"),
        )
        item_over = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.3",
            description="Item Excedido",
            unit=self.unit,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("20.0000"),
            pu_labor=Decimal("10.0000"),
        )

        # Medição 1 finalizada (faturada = 3500.00 via total_indexed_snapshot)
        period_1 = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
            workflow_status=WorkflowStatus.DRAFT,
        )
        MeasurementLine.objects.create(
            period=period_1,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item_ok,
            location=self.location,
            qty_period=Decimal("20.000"),
        )
        MeasurementLine.objects.create(
            period=period_1,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item_near,
            location=self.location,
            qty_period=Decimal("90.000"),
        )
        MeasurementPeriod.objects.filter(pk=period_1.pk).update(
            workflow_status=WorkflowStatus.FINALIZED,
            total_total_snapshot=Decimal("3200.00"),
            total_indexed_snapshot=Decimal("3500.00"),
        )
        period_1.refresh_from_db()

        # Pagamento ativo (2100.00) + pagamento estornado VOID (500.00 — ignorado)
        MeasurementSettlement.objects.create(
            period=period_1,
            event_date=date(2026, 6, 5),
            amount=Decimal("2100.00"),
            method=SettlementMethod.PIX,
            status=SettlementStatus.ACTIVE,
        )
        MeasurementSettlement.objects.create(
            period=period_1,
            event_date=date(2026, 6, 6),
            amount=Decimal("500.00"),
            method=SettlementMethod.PIX,
            status=SettlementStatus.VOID,
        )

        # Medição 2 em DRAFT (com item excedido e pendência de estoque)
        period_2 = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            workflow_status=WorkflowStatus.DRAFT,
        )
        line_over = MeasurementLine.objects.create(
            period=period_2,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item_over,
            location=self.location,
            qty_period=Decimal("120.000"),
            excess_qty=Decimal("20.000"),
            excess_justification="Ajuste de projeto",
        )
        MeasurementStockPosting.objects.create(
            line=line_over,
            warehouse=self.warehouse,
            pending_reason="Material sem regra de estoque",
        )

        # Medição 3 cancelada (deve ser completamente ignorada nos KPIs)
        period_cancelled = MeasurementPeriod.objects.create(
            project=self.project,
            number=3,
            ref_month=date(2026, 7, 1),
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 31),
            workflow_status=WorkflowStatus.DRAFT,
        )
        line_cancelled = MeasurementLine.objects.create(
            period=period_cancelled,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item_ok,
            location=self.location,
            qty_period=Decimal("80.000"),
        )
        MeasurementStockPosting.objects.create(
            line=line_cancelled,
            warehouse=self.warehouse,
            pending_reason="Pendencia de periodo cancelado",
        )
        MeasurementPeriod.objects.filter(pk=period_cancelled.pk).update(
            workflow_status=WorkflowStatus.CANCELLED,
            total_total_snapshot=Decimal("9999.00"),
        )

        # 2 RDOs
        rdo_old = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 6, 1),
            responsible_name="Mestre Antigo",
        )
        rdo_new = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 6, 15),
            responsible_name="Mestre Atual",
        )
        DailyWorkTeamEntry.objects.create(
            daily_log=rdo_new,
            team_name="Eletrica",
            worker_count=4,
            activity_description="Passagem de cabos",
        )
        DailyWorkActivityEntry.objects.create(daily_log=rdo_new, description="Passagem de cabos")
        DailyWorkOccurrence.objects.create(
            daily_log=rdo_new,
            occurrence_type=OccurrenceType.INTERRUPCAO,
            description="Chuva a tarde",
        )

        dash = build_project_executive_dashboard(self.project)
        billing = dash["billing"]
        self.assertEqual(billing["contracted_total"], Decimal("6000.00"))
        self.assertEqual(billing["executed_total"], Decimal("5000.00"))
        self.assertEqual(billing["remaining_contracted_total"], Decimal("1000.00"))
        self.assertEqual(billing["executed_percent"], Decimal("83.33"))
        self.assertEqual(billing["billed_total"], Decimal("3500.00"))
        self.assertEqual(billing["received_total"], Decimal("2100.00"))
        self.assertEqual(billing["receivable_total"], Decimal("1400.00"))
        self.assertEqual(billing["received_percent"], Decimal("60.00"))
        self.assertEqual(billing["exceeded_items_count"], 1)
        self.assertEqual(billing["near_limit_items_count"], 1)
        self.assertEqual([i["eap_code"] for i in billing["alert_items"]], ["1.3", "1.2"])
        self.assertTrue(billing["alert_items"][0]["is_exceeded"])
        self.assertFalse(billing["alert_items"][1]["is_exceeded"])

        self.assertEqual(dash["stock"]["pending_count"], 1)
        self.assertEqual(len(dash["stock"]["pending_items"]), 1)

        self.assertEqual(dash["rdo"]["total_count"], 2)
        self.assertEqual(dash["rdo"]["latest_log"].pk, rdo_new.pk)
        self.assertEqual(dash["rdo"]["recent_logs"][0].team_entries_count, 1)
        self.assertEqual(dash["rdo"]["recent_logs"][0].activity_entries_count, 1)
        self.assertEqual(dash["rdo"]["recent_logs"][0].occurrences_count, 1)
        self.assertEqual(dash["rdo"]["recent_logs"][1].pk, rdo_old.pk)

    def test_dashboard_uses_constant_query_count_without_n_plus_one(self):
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            workflow_status=WorkflowStatus.DRAFT,
        )
        for idx in range(1, 3):
            item = BudgetItem.objects.create(
                project=self.project,
                eap_code=f"1.{idx}",
                description=f"Item {idx}",
                unit=self.unit,
                qty_contracted=Decimal("10"),
                pu_material=Decimal("10"),
                pu_labor=Decimal("5"),
            )
            line = MeasurementLine.objects.create(
                period=period,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=item,
                location=self.location,
                qty_period=Decimal("9"),
            )
            MeasurementStockPosting.objects.create(
                line=line,
                warehouse=self.warehouse,
                pending_reason="Sem regra",
            )
            DailyWorkLog.objects.create(
                project=self.project,
                log_date=date(2026, 6, idx),
                responsible_name=f"Mestre {idx}",
            )

        with CaptureQueriesContext(connection) as small_ctx:
            build_project_executive_dashboard(self.project)

        for idx in range(3, 25):
            item = BudgetItem.objects.create(
                project=self.project,
                eap_code=f"1.{idx}",
                description=f"Item {idx}",
                unit=self.unit,
                qty_contracted=Decimal("10"),
                pu_material=Decimal("10"),
                pu_labor=Decimal("5"),
            )
            line = MeasurementLine.objects.create(
                period=period,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=item,
                location=self.location,
                qty_period=Decimal("9"),
            )
            MeasurementStockPosting.objects.create(
                line=line,
                warehouse=self.warehouse,
                pending_reason="Sem regra",
            )
            DailyWorkLog.objects.create(
                project=self.project,
                log_date=date(2026, 6, idx),
                responsible_name=f"Mestre {idx}",
            )

        with CaptureQueriesContext(connection) as large_ctx:
            build_project_executive_dashboard(self.project)

        self.assertEqual(len(small_ctx), len(large_ctx))
        self.assertLessEqual(len(large_ctx), 10)

    def test_project_detail_dashboard_respects_rbac_sections(self):
        url = reverse("billing:project_detail", args=[self.project.id])

        # Engenheiro vê todos os cards
        self.client.force_login(self._make_role_user("dash-eng", ROLE_ENGINEER))
        eng_resp = self.client.get(url)
        self.assertEqual(eng_resp.status_code, 200)
        self.assertContains(eng_resp, "Painel executivo da obra")
        self.assertContains(eng_resp, "Faturado vs. Recebido")
        self.assertContains(eng_resp, "Pend&ecirc;ncias de estoque")
        self.assertContains(eng_resp, "Di&aacute;rios de obra (RDO)")

        # Financeiro vê faturamento/avanço, mas não vê estoque nem RDO
        self.client.force_login(self._make_role_user("dash-fin", ROLE_FINANCE))
        fin_resp = self.client.get(url)
        self.assertEqual(fin_resp.status_code, 200)
        self.assertContains(fin_resp, "Faturado vs. Recebido")
        self.assertNotContains(fin_resp, "Pend&ecirc;ncias de estoque")
        self.assertNotContains(fin_resp, "Nenhum RDO registrado")

        # Almoxarife vê apenas pendências de estoque no painel executivo
        self.client.force_login(self._make_role_user("dash-almox", ROLE_WAREHOUSE))
        almox_resp = self.client.get(url)
        self.assertEqual(almox_resp.status_code, 200)
        self.assertContains(almox_resp, "Pend&ecirc;ncias de estoque")
        self.assertNotContains(almox_resp, "Faturado vs. Recebido")
        self.assertNotContains(almox_resp, "Alerta de excedentes")
