from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from billing.forms import ExtraLineForm, MeasurementPeriodForm, SettlementForm
from billing.models import (
    FinancialStatus,
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    MeasurementSettlement,
    PredefinedEnvironment,
    PredefinedEnvironmentDiscipline,
    PredefinedEnvironmentMaterial,
    WorkflowStatus,
)
from billing.services.measurement_calc import finalize_period
from billing.services.measurement_lines import add_or_merge_contracted_line, update_contracted_line
from billing.services.workflow import transition_measurement_status
from catalog.models import BudgetItem, BudgetItemAdditionalMaterial, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from stock.issues import allocate_issue_item, confirm_issue, create_issue
from stock.models import Material, StockLocation, StockLocationType, StockMovementType
from stock.services import register_stock_movement


class BillingLinesAndSettlementsRegressionTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="billing-reg-super",
            password="secret123",
            email="billing-reg@example.com",
        )
        self.client.force_login(self.user)

        self.client_obj = Client.objects.create(name="Cliente Billing Reg")
        self.project = Project.objects.create(name="Obra Billing Reg", client=self.client_obj)
        self.other_project = Project.objects.create(name="Obra Outra", client=self.client_obj)
        self.loc_a = ProjectLocation.objects.create(project=self.project, code="101", name="Apto 101")
        self.loc_b = ProjectLocation.objects.create(project=self.project, code="102", name="Apto 102")
        self.other_loc = ProjectLocation.objects.create(project=self.other_project, code="201", name="Outro 201")

        self.unit = Unit.objects.create(code="UN", name="Unidade")
        self.discipline = Discipline.objects.create(name="Eletrica Reg", code="ELR")
        self.item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.01",
            description="Caixa 4x2",
            unit=self.unit,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
            discipline=self.discipline,
        )
        self.additional_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.02",
            description="Parafuso 4mm",
            unit=self.unit,
            qty_contracted=Decimal("50.000"),
            pu_material=Decimal("1.0000"),
            pu_labor=Decimal("0.0000"),
            discipline=self.discipline,
        )
        self.other_item = BudgetItem.objects.create(
            project=self.other_project,
            eap_code="1.1.01",
            description="Item Outra Obra",
            unit=self.unit,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
            discipline=self.discipline,
        )
        self.period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )

    def test_editing_contracted_line_does_not_double_count_self_against_balance(self):
        line, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("8.000"),
            created_by=self.user,
        )

        response = self.client.post(
            reverse("billing:line_edit", args=[line.pk]),
            {
                "item": str(self.item.pk),
                "location": str(self.loc_a.pk),
                "qty_period": "9.000",
                "excess_justification": "",
                "note": "Ajuste dentro do saldo",
            },
        )

        self.assertEqual(response.status_code, 302)
        line.refresh_from_db()
        self.assertEqual(line.qty_period, Decimal("9.000"))
        self.assertEqual(line.excess_qty, Decimal("0.000"))
        self.assertEqual(line.excess_justification, "")

    def test_reducing_contracted_line_out_of_excess_and_clearing_justification_succeeds(self):
        line, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("12.000"),
            excess_justification="Excedente inicial",
            created_by=self.user,
        )
        self.assertEqual(line.excess_qty, Decimal("2.000"))

        response = self.client.post(
            reverse("billing:line_edit", args=[line.pk]),
            {
                "item": str(self.item.pk),
                "location": str(self.loc_a.pk),
                "qty_period": "9.000",
                "excess_justification": "",
                "note": "Reduzido abaixo do contrato",
            },
        )

        self.assertEqual(response.status_code, 302)
        line.refresh_from_db()
        self.assertEqual(line.qty_period, Decimal("9.000"))
        self.assertEqual(line.excess_qty, Decimal("0.000"))
        self.assertEqual(line.excess_justification, "")

    def test_editing_contracted_line_rejects_zero_quantity_and_duplicate_item_location(self):
        line_a, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("3.000"),
            created_by=self.user,
        )
        line_b, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_b,
            qty_period=Decimal("2.000"),
            created_by=self.user,
        )

        zero_response = self.client.post(
            reverse("billing:line_edit", args=[line_a.pk]),
            {
                "item": str(self.item.pk),
                "location": str(self.loc_a.pk),
                "qty_period": "0",
            },
        )
        self.assertEqual(zero_response.status_code, 200)
        self.assertContains(zero_response, "qty_period deve ser &gt; 0.")

        with self.assertRaises(ValidationError):
            update_contracted_line(
                line=line_a,
                item=self.item,
                location=self.loc_a,
                qty_period=Decimal("0"),
                created_by=self.user,
            )

        dup_response = self.client.post(
            reverse("billing:line_edit", args=[line_b.pk]),
            {
                "item": str(self.item.pk),
                "location": str(self.loc_a.pk),
                "qty_period": "2.000",
            },
        )
        self.assertEqual(dup_response.status_code, 200)
        self.assertContains(dup_response, "Ja existe uma linha contratada para este item e local")

        with self.assertRaises(ValidationError):
            update_contracted_line(
                line=line_b,
                item=self.item,
                location=self.loc_a,
                qty_period=Decimal("2.000"),
                created_by=self.user,
            )

    def test_cannot_delete_generated_additional_line_directly(self):
        BudgetItemAdditionalMaterial.objects.create(
            parent_item=self.item,
            additional_item=self.additional_item,
            quantity_per_unit=Decimal("2.0000"),
        )
        add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("3.000"),
            use_additional_materials=True,
            created_by=self.user,
        )
        generated_line = MeasurementLine.objects.get(
            period=self.period,
            item=self.additional_item,
            is_generated_additional=True,
        )

        delete_get = self.client.get(
            reverse("billing:line_delete", args=[generated_line.pk]),
            follow=True,
        )
        self.assertEqual(delete_get.status_code, 200)
        self.assertContains(delete_get, "nao podem ser excluidos diretamente")

        delete_resp = self.client.post(
            reverse("billing:line_delete", args=[generated_line.pk]),
            follow=True,
        )
        self.assertEqual(delete_resp.status_code, 200)
        self.assertContains(delete_resp, "nao podem ser excluidos diretamente")
        self.assertTrue(MeasurementLine.objects.filter(pk=generated_line.pk).exists())

    def test_deleting_or_reducing_line_with_stock_allocations_is_blocked(self):
        warehouse = StockLocation.objects.create(
            code="ALM-REG",
            name="Almoxarifado Reg",
            location_type=StockLocationType.PROJECT,
            project=self.project,
            application_issues_enabled=True,
        )
        material = Material.objects.create(
            code="MAT-REG-1",
            name="Caixa 4x2",
            unit=self.unit,
            project=self.project,
        )
        register_stock_movement(
            material=material,
            location=warehouse,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10.000"),
            created_by=self.user,
        )
        line, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("5.000"),
            created_by=self.user,
        )
        history = line.histories.first()

        issue = create_issue(
            request_id=uuid4(),
            location=warehouse,
            header={
                "project_location": self.loc_a,
                "discipline": self.discipline,
                "application_date": date(2026, 5, 10),
                "responsible": "Encarregado",
            },
            lines=[(material, Decimal("4.000"))],
            user=self.user,
        )
        issue_item = issue.items.first()
        confirm_issue(
            issue.pk,
            {issue_item.pk: Decimal("4.000")},
            self.user,
        )
        allocate_issue_item(
            issue_item.pk,
            history.pk,
            Decimal("4.000"),
            Decimal("4.000"),
            "",
            self.user,
        )

        with self.assertRaises(ValidationError):
            line.delete()

        with self.assertRaises(ValidationError):
            update_contracted_line(
                line=line,
                item=self.item,
                location=self.loc_a,
                qty_period=Decimal("2.000"),
                created_by=self.user,
            )

        self.assertTrue(MeasurementLine.objects.filter(pk=line.pk).exists())
        self.assertEqual(history.stock_allocations.count(), 1)

    def test_workflow_draft_to_finalized_delegates_to_finalize_and_preserves_finalized_at(self):
        # Empty DRAFT period must be rejected by finalize_period validation (no bypass).
        with self.assertRaises(ValidationError):
            transition_measurement_status(self.period, WorkflowStatus.FINALIZED, user=self.user)

        add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("2.000"),
            created_by=self.user,
        )

        # Valid DRAFT -> FINALIZED via transition_measurement_status must freeze snapshots.
        finalized = transition_measurement_status(self.period, WorkflowStatus.FINALIZED, user=self.user)
        self.assertEqual(finalized.workflow_status, WorkflowStatus.FINALIZED)
        self.assertEqual(finalized.total_total_snapshot, Decimal("30.00"))
        self.assertEqual(finalized.total_indexed_snapshot, Decimal("30.00"))

        original_finalized_at = timezone.now() - timedelta(days=2)
        MeasurementPeriod.objects.filter(pk=finalized.pk).update(finalized_at=original_finalized_at)
        finalized.refresh_from_db()

        sent = transition_measurement_status(finalized, WorkflowStatus.SENT, user=self.user, note="Enviado")
        returned = transition_measurement_status(sent, WorkflowStatus.FINALIZED, user=self.user, note="Voltou")
        returned.refresh_from_db()
        self.assertEqual(returned.finalized_at, original_finalized_at)

    def test_settlements_blocked_in_draft_and_cancelled_and_require_positive_amount(self):
        form_zero = SettlementForm(
            data={
                "event_date": "2026-05-20",
                "amount": "0",
                "method": "PIX",
            }
        )
        self.assertFalse(form_zero.is_valid())
        self.assertIn("amount", form_zero.errors)

        draft_post = self.client.post(
            reverse("billing:measurement_detail", args=[self.period.pk]),
            {
                "action": "add_settlement",
                "settlement-event_date": "2026-05-20",
                "settlement-amount": "10.00",
                "settlement-method": "PIX",
            },
            follow=True,
        )
        self.assertEqual(draft_post.status_code, 200)
        self.assertContains(draft_post, "apos a finalizacao")
        self.assertFalse(MeasurementSettlement.objects.filter(period=self.period).exists())
        self.period.refresh_from_db()
        self.assertEqual(self.period.financial_status, FinancialStatus.OPEN)

        add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("2.000"),
            created_by=self.user,
        )
        finalize_period(self.period.pk, user=self.user)

        valid_post = self.client.post(
            reverse("billing:measurement_detail", args=[self.period.pk]),
            {
                "action": "add_settlement",
                "settlement-event_date": "2026-05-25",
                "settlement-amount": "30.00",
                "settlement-method": "PIX",
            },
            follow=True,
        )
        self.assertEqual(valid_post.status_code, 200)
        self.assertEqual(MeasurementSettlement.objects.filter(period=self.period).count(), 1)
        self.period.refresh_from_db()
        self.assertEqual(self.period.financial_status, FinancialStatus.PAID)

        cancelled_period = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            workflow_status=WorkflowStatus.CANCELLED,
        )
        with self.assertRaises(ValidationError):
            MeasurementSettlement.objects.create(
                period=cancelled_period,
                event_date=date(2026, 6, 10),
                amount=Decimal("10.00"),
                method="PIX",
            )

    def test_period_dates_extra_negative_prices_and_cross_project_line_blocked(self):
        period_form = MeasurementPeriodForm(
            data={
                "ref_month": "2026-06",
                "start_date": "2026-06-20",
                "end_date": "2026-06-10",
            }
        )
        self.assertFalse(period_form.is_valid())
        self.assertIn("end_date", period_form.errors)

        extra_form = ExtraLineForm(
            data={
                "extra_description": "Servico extra",
                "extra_unit": str(self.unit.pk),
                "extra_pu_material": "-5.00",
                "extra_pu_labor": "10.00",
                "qty_period": "1.000",
            },
            period=self.period,
        )
        self.assertFalse(extra_form.is_valid())
        self.assertIn("extra_pu_material", extra_form.errors)

        with self.assertRaises(ValidationError):
            MeasurementLine.objects.create(
                period=self.period,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=self.other_item,
                qty_period=Decimal("1.000"),
            )

        with self.assertRaises(ValidationError):
            MeasurementLine.objects.create(
                period=self.period,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=self.item,
                location=self.other_loc,
                qty_period=Decimal("1.000"),
            )

    def test_recalc_action_recalculates_excess_and_financial_status(self):
        line, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.loc_a,
            qty_period=Decimal("12.000"),
            excess_justification="Excedente real",
            created_by=self.user,
        )
        MeasurementLine.objects.filter(pk=line.pk).update(excess_qty=Decimal("0.000"))

        resp = self.client.post(
            reverse("billing:measurement_detail", args=[self.period.pk]),
            {"action": "recalc"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        line.refresh_from_db()
        self.assertEqual(line.excess_qty, Decimal("2.000"))

    def test_predefined_environment_invalid_inputs_do_not_500(self):
        env = PredefinedEnvironment.objects.create(project=self.project, name="Quarto Padrao")
        env_disc = PredefinedEnvironmentDiscipline.objects.create(environment=env, discipline=self.discipline)
        mat = PredefinedEnvironmentMaterial.objects.create(
            environment_discipline=env_disc,
            item=self.item,
            default_quantity=Decimal("2.000"),
            order_index=1,
            is_active=False,
        )

        detail_url = reverse("billing:predefined_environment_detail", args=[env.pk])
        bad_qty_resp = self.client.post(
            detail_url,
            {
                "action": "update_discipline_materials",
                "environment_discipline_id": str(env_disc.pk),
                f"default_quantity_{mat.pk}": "abc",
                f"order_index_{mat.pk}": "1",
            },
        )
        self.assertEqual(bad_qty_resp.status_code, 200)
        self.assertContains(bad_qty_resp, "Informe uma quantidade padrao valida")
        mat.refresh_from_db()
        self.assertFalse(mat.is_active)

        bad_disc_resp = self.client.post(
            detail_url,
            {
                "action": "update_discipline_materials",
                "environment_discipline_id": "abc",
            },
        )
        self.assertEqual(bad_disc_resp.status_code, 404)

        bad_del_resp = self.client.post(
            detail_url,
            {"action": "delete_material:abc"},
        )
        self.assertEqual(bad_del_resp.status_code, 404)

        env_add_resp = self.client.get(
            reverse("billing:measurement_environment_materials_add", args=[self.period.pk]),
            {"environment": "abc", "environment_discipline": "xyz"},
        )
        self.assertEqual(env_add_resp.status_code, 200)

    def test_base_template_includes_scroll_preservation_and_error_popup_script(self):
        response = self.client.get(reverse("billing:measurement_detail", args=[self.period.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "js/obrasys_form_feedback.js")

        # Invalid extra form POST returns errorlist for popup script to surface.
        invalid_extra = self.client.post(
            reverse("billing:measurement_detail", args=[self.period.pk]),
            {
                "action": "add_extra",
                "extra-extra_description": "Extra invalido",
                "extra-extra_unit": str(self.unit.pk),
                "extra-extra_pu_material": "-10",
                "extra-extra_pu_labor": "0",
                "extra-qty_period": "1",
            },
        )
        self.assertEqual(invalid_extra.status_code, 200)
        self.assertContains(invalid_extra, "errorlist")
        self.assertContains(invalid_extra, "extra_pu_material deve ser &gt;= 0.")
