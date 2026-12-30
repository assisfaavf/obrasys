from datetime import date
from decimal import Decimal
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from billing.models import (
    FinancialStatus,
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    MeasurementSettlement,
    SettlementMethod,
    WorkflowStatus,
)
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, LocationTemplate, LocationTemplateItem, Project, ProjectLocation
from exports.models import ExportStatus, ExportType, MeasurementExport
from stock.models import (
    MeasurementStockAction,
    MeasurementStockRule,
    ProjectStockSettings,
    StockLocation,
    StockLocationType,
)


@override_settings(ROOT_URLCONF="config.urls")
class BillingPostViewsCoverageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="billing-views-qa",
            email="billingviews@example.com",
            password="secret",
        )
        self.client.force_login(self.user)

        self.client_obj = Client.objects.create(name="Cliente Views Billing")
        self.project = Project.objects.create(name="Obra Views Billing", client=self.client_obj)
        self.unit_un = Unit.objects.create(code="un", name="Unidade")
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.discipline = Discipline.objects.create(code="01", name="Eletrica")
        self.location = ProjectLocation.objects.create(
            project=self.project,
            code="TORRE-1",
            name="Torre 1",
        )
        self.contracted_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.01",
            description="Servico Eletrico",
            unit=self.unit_m,
            discipline=self.discipline,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
            is_supply=False,
        )
        self.supply_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.2.01",
            description="Cabo Insumo",
            unit=self.unit_m,
            discipline=self.discipline,
            qty_contracted=Decimal("200.000"),
            pu_material=Decimal("4.0000"),
            pu_labor=Decimal("0.0000"),
            is_supply=True,
        )

    def _create_period(self, number=1, status=WorkflowStatus.DRAFT):
        return MeasurementPeriod.objects.create(
            project=self.project,
            number=number,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
            workflow_status=status,
        )

    def test_project_detail_saves_and_applies_location_template(self):
        template = LocationTemplate.objects.create(name="Template Torre QA")
        LocationTemplateItem.objects.create(template=template, code="PAV-01", name="Pavimento 01", order_index=1)
        LocationTemplateItem.objects.create(template=template, code="PAV-02", name="Pavimento 02", order_index=2)

        url = reverse("billing:project_detail", args=[self.project.id])
        resp_save = self.client.post(
            url,
            {
                "action": "save_location_template",
                "project-location_template": str(template.id),
            },
        )
        self.assertRedirects(resp_save, url)
        self.project.refresh_from_db()
        self.assertEqual(self.project.location_template, template)

        resp_apply = self.client.post(
            url,
            {
                "action": "apply_location_template",
                "project-location_template": str(template.id),
            },
            follow=True,
        )
        self.assertEqual(resp_apply.status_code, 200)
        self.assertTrue(self.project.locations.filter(code="PAV-01").exists())
        self.assertTrue(self.project.locations.filter(code="PAV-02").exists())

    def test_measurement_new_view_creates_sequential_periods_and_rejects_inverted_dates(self):
        url = reverse("billing:measurement_new", args=[self.project.id])

        resp_bad = self.client.post(
            url,
            {
                "ref_month": "2026-05",
                "start_date": "2026-05-31",
                "end_date": "2026-05-01",
                "notes": "Invalida",
            },
        )
        self.assertEqual(resp_bad.status_code, 200)
        self.assertEqual(MeasurementPeriod.objects.filter(project=self.project).count(), 0)

        resp_first = self.client.post(
            url,
            {
                "ref_month": "2026-05",
                "start_date": "2026-05-01",
                "end_date": "2026-05-31",
                "notes": "Medicao 1",
            },
        )
        first = MeasurementPeriod.objects.get(project=self.project, number=1)
        self.assertRedirects(resp_first, reverse("billing:measurement_detail", args=[first.id]))

        resp_second = self.client.post(
            url,
            {
                "ref_month": "2026-06",
                "start_date": "2026-06-01",
                "end_date": "2026-06-30",
                "notes": "Medicao 2",
            },
        )
        second = MeasurementPeriod.objects.get(project=self.project, number=2)
        self.assertRedirects(resp_second, reverse("billing:measurement_detail", args=[second.id]))

    def test_measurement_detail_add_supply_and_add_extra_post_flows(self):
        period = self._create_period()
        warehouse = StockLocation.objects.create(
            code="ALM-VIEWS-01",
            name="Almoxarifado Obra Views",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )
        ProjectStockSettings.objects.create(project=self.project, warehouse=warehouse)
        MeasurementStockRule.objects.create(
            item=self.supply_item,
            action=MeasurementStockAction.IGNORE,
        )
        url = reverse("billing:measurement_detail", args=[period.id])

        # Add supply line (requires location)
        resp_supply_no_loc = self.client.post(
            url,
            {
                "action": "add_supply",
                "supply-item": str(self.supply_item.id),
                "supply-location": "",
                "supply-qty_period": "15.000",
                "supply-use_today": "on",
            },
        )
        self.assertEqual(resp_supply_no_loc.status_code, 200)
        self.assertEqual(period.lines.count(), 0)

        resp_supply = self.client.post(
            url,
            {
                "action": "add_supply",
                "supply-item": str(self.supply_item.id),
                "supply-location": str(self.location.id),
                "supply-qty_period": "15.000",
                "supply-use_today": "on",
                "supply-note": "Insumo teste",
            },
        )
        self.assertRedirects(resp_supply, url)
        supply_line = period.lines.get(item=self.supply_item)
        self.assertEqual(supply_line.qty_period, Decimal("15.000"))

        # Add extra line (validates non-negative PU)
        resp_extra_bad = self.client.post(
            url,
            {
                "action": "add_extra",
                "extra-extra_description": "Servico Extra Negativo",
                "extra-extra_unit": str(self.unit_un.id),
                "extra-extra_pu_material": "-5.00",
                "extra-extra_pu_labor": "10.00",
                "extra-qty_period": "2.000",
                "extra-justification": "Justificativa extra",
            },
        )
        self.assertEqual(resp_extra_bad.status_code, 200)
        self.assertFalse(period.lines.filter(line_kind=MeasurementLineKind.EXTRA).exists())

        resp_extra = self.client.post(
            url,
            {
                "action": "add_extra",
                "extra-extra_description": "Servico Extra Valido",
                "extra-extra_unit": str(self.unit_un.id),
                "extra-extra_pu_material": "25.00",
                "extra-extra_pu_labor": "15.00",
                "extra-qty_period": "2.000",
                "extra-location": str(self.location.id),
                "extra-justification": "Aditivo aprovado",
            },
        )
        self.assertRedirects(resp_extra, url)
        extra_line = period.lines.get(line_kind=MeasurementLineKind.EXTRA)
        self.assertEqual(extra_line.extra_description, "Servico Extra Valido")

    def test_measurement_detail_finalize_and_settlement_post_flows(self):
        period = self._create_period()
        url = reverse("billing:measurement_detail", args=[period.id])

        # Finalize empty period fails cleanly with flash error
        resp_empty = self.client.post(url, {"action": "finalize"}, follow=True)
        self.assertEqual(resp_empty.status_code, 200)
        period.refresh_from_db()
        self.assertEqual(period.workflow_status, WorkflowStatus.DRAFT)

        # Add line (qty=10 * (10+5) = 150.00) and finalize
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=self.contracted_item,
            location=self.location,
            qty_period=Decimal("10.000"),
        )
        fake_ok_export = MeasurementExport(status=ExportStatus.OK, export_type=ExportType.SIENGE_SNAPSHOT)
        with (
            patch("billing.views.generate_sienge_snapshot", return_value=(fake_ok_export, None)),
            patch("billing.views.generate_sienge_master", return_value=(fake_ok_export, None)),
        ):
            resp_fin = self.client.post(url, {"action": "finalize"}, follow=True)
        self.assertEqual(resp_fin.status_code, 200)
        period.refresh_from_db()
        self.assertEqual(period.workflow_status, WorkflowStatus.FINALIZED)
        self.assertEqual(period.total_total_snapshot, Decimal("150.00"))
        self.assertEqual(period.financial_status, FinancialStatus.OPEN)

        # Partial settlement -> PARTIALLY_PAID
        resp_settle_1 = self.client.post(
            url,
            {
                "action": "add_settlement",
                "settlement-event_date": "2026-06-05",
                "settlement-amount": "50.00",
                "settlement-method": SettlementMethod.PIX,
                "settlement-reference": "PIX-01",
                "settlement-notes": "Primeira parcela",
            },
        )
        self.assertRedirects(resp_settle_1, url)
        period.refresh_from_db()
        self.assertEqual(period.financial_status, FinancialStatus.PARTIALLY_PAID)

        # Remaining settlement -> PAID
        resp_settle_2 = self.client.post(
            url,
            {
                "action": "add_settlement",
                "settlement-event_date": "2026-06-10",
                "settlement-amount": "100.00",
                "settlement-method": SettlementMethod.TRANSFER,
                "settlement-reference": "TED-02",
                "settlement-notes": "Quitacao",
            },
        )
        self.assertRedirects(resp_settle_2, url)
        period.refresh_from_db()
        self.assertEqual(period.financial_status, FinancialStatus.PAID)
        self.assertEqual(MeasurementSettlement.objects.filter(period=period).count(), 2)

    def test_billing_export_post_views_return_attachment_or_redirect_on_error(self):
        period = self._create_period()

        with tempfile.TemporaryDirectory() as tmp:
            sample_xlsx = Path(tmp) / "export_test.xlsx"
            sample_xlsx.write_bytes(b"PK\x03\x04fake-xlsx")

            ok_record = MeasurementExport(status=ExportStatus.OK, export_type=ExportType.XLSX_BOLETIM)
            err_record = MeasurementExport(
                id=99,
                status=ExportStatus.ERROR,
                export_type=ExportType.XLSX_BOLETIM,
                error_message="Template ausente",
            )

            cases = [
                (
                    reverse("billing:measurement_export_xlsx", args=[period.id]),
                    "billing.views.generate_xlsx_boletim",
                    reverse("billing:measurement_detail", args=[period.id]),
                ),
                (
                    reverse("billing:measurement_export_sienge_snapshot", args=[period.id]),
                    "billing.views.generate_sienge_snapshot",
                    reverse("billing:measurement_detail", args=[period.id]),
                ),
                (
                    reverse("billing:project_export_sienge_master", args=[self.project.id]),
                    "billing.views.generate_sienge_master",
                    reverse("billing:project_detail", args=[self.project.id]),
                ),
            ]

            for url, target_fn, fallback_redirect in cases:
                with self.subTest(url=url, mode="success"):
                    with patch(target_fn, return_value=(ok_record, sample_xlsx)):
                        resp = self.client.post(url)
                    self.assertEqual(resp.status_code, 200)
                    self.assertIn("attachment", resp["Content-Disposition"])
                    for closer in list(getattr(resp, "_resource_closers", ())):
                        closer()
                    if hasattr(resp, "_resource_closers"):
                        resp._resource_closers.clear()

                with self.subTest(url=url, mode="error"):
                    with patch(target_fn, return_value=(err_record, None)):
                        resp = self.client.post(url)
                    self.assertRedirects(resp, fallback_redirect)

    def test_measurement_export_xlsx_forwards_detail_mode_and_renders_dropdown(self):
        period = self._create_period()
        detail_resp = self.client.get(reverse("billing:measurement_detail", args=[period.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'name="detail_mode"')
        self.assertContains(detail_resp, 'value="by_location"')
        self.assertContains(detail_resp, 'value="consolidated"')

        url = reverse("billing:measurement_export_xlsx", args=[period.id])
        with tempfile.TemporaryDirectory() as tmp:
            sample_xlsx = Path(tmp) / "export_mode.xlsx"
            sample_xlsx.write_bytes(b"PK\x03\x04fake-xlsx")
            ok_record = MeasurementExport(status=ExportStatus.OK, export_type=ExportType.XLSX_BOLETIM)

            for posted, expected in (
                ("consolidated", "consolidated"),
                ("by_location", "by_location"),
                ("invalido", "by_location"),
            ):
                with patch(
                    "billing.views.generate_xlsx_boletim",
                    return_value=(ok_record, sample_xlsx),
                ) as mock_gen:
                    resp = self.client.post(url, {"detail_mode": posted})
                self.assertEqual(resp.status_code, 200)
                mock_gen.assert_called_once_with(
                    period.id,
                    detail_mode=expected,
                    created_by=self.user,
                )
                for closer in list(getattr(resp, "_resource_closers", ())):
                    closer()
                if hasattr(resp, "_resource_closers"):
                    resp._resource_closers.clear()
