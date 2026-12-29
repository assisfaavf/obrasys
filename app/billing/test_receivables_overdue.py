from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from billing.models import (
    FinancialStatus,
    MeasurementPeriod,
    MeasurementSettlement,
    SettlementMethod,
    SettlementStatus,
    WorkflowStatus,
)
from billing.services.measurement_calc import (
    finalize_period,
    sync_overdue_financial_statuses,
    update_financial_status,
)
from billing.services.measurement_lines import add_or_merge_contracted_line
from billing.services.workflow import transition_measurement_status
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation, ProjectMembership
from core.rbac import ROLE_ENGINEER, ROLE_FINANCE, ROLE_WAREHOUSE, seed_rbac_groups

User = get_user_model()


class ReceivablesAndOverdueTests(TestCase):
    def setUp(self):
        seed_rbac_groups()
        self.admin = User.objects.create_superuser(
            username="fin_admin",
            email="fin_admin@example.com",
            password="secret",
        )
        self.client_a = Client.objects.create(name="Cliente Alpha", document="11111111000101")
        self.client_b = Client.objects.create(name="Cliente Beta", document="22222222000102")
        self.project_a = Project.objects.create(client=self.client_a, name="Obra Alpha")
        self.project_b = Project.objects.create(client=self.client_b, name="Obra Beta")

        self.unit_un = Unit.objects.create(code="un", name="Unidade")
        self.discipline = Discipline.objects.create(name="Eletrica")
        self.loc_a = ProjectLocation.objects.create(project=self.project_a, code="A1", name="Area A1", order_index=1)
        self.loc_b = ProjectLocation.objects.create(project=self.project_b, code="B1", name="Area B1", order_index=1)

        self.item_a = BudgetItem.objects.create(
            project=self.project_a,
            discipline=self.discipline,
            eap_code="01.01",
            description="Quadro de distribuicao",
            unit=self.unit_un,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("600.0000"),
            pu_labor=Decimal("400.0000"),
        )
        self.item_b = BudgetItem.objects.create(
            project=self.project_b,
            discipline=self.discipline,
            eap_code="01.01",
            description="Painel geral",
            unit=self.unit_un,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("1000.0000"),
            pu_labor=Decimal("500.0000"),
        )

    def _create_role_user(self, username: str, role_name: str, projects=None):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="secret",
            is_staff=True,
        )
        user.groups.add(Group.objects.get(name=role_name))
        if projects is not None:
            for project in projects:
                ProjectMembership.objects.create(user=user, project=project)
        return user

    def _create_finalized_period(self, *, project, item, location, number, qty, due_date):
        today = timezone.localdate()
        period = MeasurementPeriod.objects.create(
            project=project,
            number=number,
            ref_month=today.replace(day=1),
            start_date=today.replace(day=1),
            end_date=today,
            due_date=due_date,
        )
        add_or_merge_contracted_line(
            period=period,
            item=item,
            location=location,
            qty_period=qty,
            application_date=today,
            created_by=self.admin,
        )
        return finalize_period(period.id, self.admin)

    def test_automatic_overdue_partial_and_full_settlement_lifecycle(self):
        today = timezone.localdate()
        past_due = today - timedelta(days=5)
        future_due = today + timedelta(days=10)

        # 1. Periodo com vencimento futuro: OPEN -> PARTIALLY_PAID -> PAID
        p_future = self._create_finalized_period(
            project=self.project_a,
            item=self.item_a,
            location=self.loc_a,
            number=1,
            qty=Decimal("2.000"),  # R$ 2.000,00
            due_date=future_due,
        )
        self.assertEqual(p_future.financial_status, FinancialStatus.OPEN)

        MeasurementSettlement.objects.create(
            period=p_future,
            event_date=today,
            amount=Decimal("800.00"),
            method=SettlementMethod.PIX,
        )
        p_future.refresh_from_db()
        self.assertEqual(p_future.financial_status, FinancialStatus.PARTIALLY_PAID)

        # Se passar da data de vencimento com saldo parcial, vira OVERDUE automaticamente
        update_financial_status(p_future.id, reference_date=future_due + timedelta(days=1))
        p_future.refresh_from_db()
        self.assertEqual(p_future.financial_status, FinancialStatus.OVERDUE)

        # Quita o saldo restante -> PAID (mesmo apos vencimento)
        full_settlement = MeasurementSettlement.objects.create(
            period=p_future,
            event_date=future_due + timedelta(days=2),
            amount=Decimal("1200.00"),
            method=SettlementMethod.TRANSFER,
        )
        update_financial_status(p_future.id, reference_date=future_due + timedelta(days=2))
        p_future.refresh_from_db()
        self.assertEqual(p_future.financial_status, FinancialStatus.PAID)

        # Anular a segunda baixa em titulo vencido faz voltar para OVERDUE
        full_settlement.status = SettlementStatus.VOID
        full_settlement.void_reason = "Estorno bancario"
        full_settlement.save()
        update_financial_status(p_future.id, reference_date=future_due + timedelta(days=2))
        p_future.refresh_from_db()
        self.assertEqual(p_future.financial_status, FinancialStatus.OVERDUE)

        # 2. Periodo finalizado ja com vencimento passado inicia em OVERDUE
        p_past = self._create_finalized_period(
            project=self.project_a,
            item=self.item_a,
            location=self.loc_a,
            number=2,
            qty=Decimal("1.000"),  # R$ 1.000,00
            due_date=past_due,
        )
        self.assertEqual(p_past.financial_status, FinancialStatus.OVERDUE)

        # Cancelar medicao vencida limpa OVERDUE
        transition_measurement_status(
            p_past,
            WorkflowStatus.CANCELLED,
            user=self.admin,
            note="Medicao cancelada",
        )
        p_past.refresh_from_db()
        self.assertEqual(p_past.financial_status, FinancialStatus.OPEN)

        # 3. Periodo DRAFT com due_date passado nunca vira OVERDUE
        p_draft = MeasurementPeriod.objects.create(
            project=self.project_a,
            number=3,
            ref_month=today.replace(day=1),
            start_date=today.replace(day=1),
            end_date=today,
            due_date=past_due,
        )
        update_financial_status(p_draft.id)
        p_draft.refresh_from_db()
        self.assertEqual(p_draft.financial_status, FinancialStatus.OPEN)

    def test_finance_user_can_update_due_date_on_finalized_measurement(self):
        today = timezone.localdate()
        finance_user = self._create_role_user("fin_due", ROLE_FINANCE, projects=[self.project_a])
        period = self._create_finalized_period(
            project=self.project_a,
            item=self.item_a,
            location=self.loc_a,
            number=1,
            qty=Decimal("1.000"),
            due_date=None,
        )
        self.assertEqual(period.financial_status, FinancialStatus.OPEN)

        self.client.force_login(finance_user)
        url = reverse("billing:measurement_detail", args=[period.pk])

        # Define vencimento passado -> transita para OVERDUE
        past_due = today - timedelta(days=3)
        resp = self.client.post(url, {"action": "update_due_date", "due-due_date": past_due.isoformat()})
        self.assertRedirects(resp, url)
        period.refresh_from_db()
        self.assertEqual(period.due_date, past_due)
        self.assertEqual(period.financial_status, FinancialStatus.OVERDUE)

        # Reagenda para futuro -> volta para OPEN
        future_due = today + timedelta(days=15)
        resp2 = self.client.post(url, {"action": "update_due_date", "due-due_date": future_due.isoformat()})
        self.assertRedirects(resp2, url)
        period.refresh_from_db()
        self.assertEqual(period.financial_status, FinancialStatus.OPEN)

    def test_receivables_view_filters_totals_sync_and_rbac(self):
        today = timezone.localdate()
        # 1) Overdue in Project A (R$ 1.000,00 billed, R$ 300,00 paid -> R$ 700,00 overdue)
        p_overdue = self._create_finalized_period(
            project=self.project_a,
            item=self.item_a,
            location=self.loc_a,
            number=1,
            qty=Decimal("1.000"),
            due_date=today - timedelta(days=4),
        )
        # Simula registro defasado no banco (OPEN) para testar sync automatico ao abrir /receivables/
        MeasurementPeriod.objects.filter(pk=p_overdue.pk).update(financial_status=FinancialStatus.OPEN)
        MeasurementSettlement.objects.create(
            period=p_overdue,
            event_date=today - timedelta(days=2),
            amount=Decimal("300.00"),
            method=SettlementMethod.PIX,
        )
        MeasurementPeriod.objects.filter(pk=p_overdue.pk).update(financial_status=FinancialStatus.PARTIALLY_PAID)

        # 2) Due in 5 days in Project A (R$ 2.000,00 open)
        p_due_soon = self._create_finalized_period(
            project=self.project_a,
            item=self.item_a,
            location=self.loc_a,
            number=2,
            qty=Decimal("2.000"),
            due_date=today + timedelta(days=5),
        )

        # 3) Paid in Project B (R$ 1.500,00 paid)
        p_paid_b = self._create_finalized_period(
            project=self.project_b,
            item=self.item_b,
            location=self.loc_b,
            number=1,
            qty=Decimal("1.000"),
            due_date=today - timedelta(days=10),
        )
        MeasurementSettlement.objects.create(
            period=p_paid_b,
            event_date=today - timedelta(days=11),
            amount=Decimal("1500.00"),
            method=SettlementMethod.BOLETO,
        )

        # 4) DRAFT in Project A (deve ficar fora de Contas a Receber)
        MeasurementPeriod.objects.create(
            project=self.project_a,
            number=3,
            ref_month=today.replace(day=1),
            start_date=today.replace(day=1),
            end_date=today,
            due_date=today - timedelta(days=1),
        )

        url = reverse("billing:receivables")
        self.client.force_login(self.admin)

        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        p_overdue.refresh_from_db()
        self.assertEqual(p_overdue.financial_status, FinancialStatus.OVERDUE)

        summary = resp.context["summary"]
        self.assertEqual(summary["count"], 3)
        self.assertEqual(summary["total_billed"], Decimal("4500.00"))
        self.assertEqual(summary["total_received"], Decimal("1800.00"))
        self.assertEqual(summary["total_balance_due"], Decimal("2700.00"))
        self.assertEqual(summary["total_overdue"], Decimal("700.00"))
        self.assertEqual(summary["overdue_count"], 1)

        # Filtros combinados + invalidos sem HTTP 500
        self.assertEqual(self.client.get(url, {"financial_status": "OVERDUE"}).context["summary"]["count"], 1)
        self.assertEqual(self.client.get(url, {"financial_status": "UNPAID"}).context["summary"]["count"], 2)
        self.assertEqual(self.client.get(url, {"due_filter": "DUE_7"}).context["summary"]["count"], 1)
        self.assertEqual(self.client.get(url, {"client": self.client_b.pk}).context["summary"]["count"], 1)
        self.assertEqual(
            self.client.get(url, {"client": "abc", "due_from": "invalido", "financial_status": "X"}).status_code,
            200,
        )

        # RBAC: Financeiro restrito a Obra A nao ve Obra B
        finance_a = self._create_role_user("fin_scope_a", ROLE_FINANCE, projects=[self.project_a])
        self.client.force_login(finance_a)
        fin_resp = self.client.get(url)
        self.assertEqual(fin_resp.status_code, 200)
        self.assertEqual(fin_resp.context["summary"]["count"], 2)
        self.assertNotContains(fin_resp, "Obra Beta")

        # RBAC: Almoxarife recebe 403 e nao ve link na home
        warehouse_a = self._create_role_user("alm_receivables", ROLE_WAREHOUSE, projects=[self.project_a])
        self.client.force_login(warehouse_a)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotContains(self.client.get(reverse("billing:home")), url)

        # sync_overdue_financial_statuses e idempotente quando ja sincronizado
        self.assertEqual(sync_overdue_financial_statuses(), 0)
