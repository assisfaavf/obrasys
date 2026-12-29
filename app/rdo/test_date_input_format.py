from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import translation

from billing.forms import (
    BulkContractedLineCommonForm,
    ContractedLineAddForm,
    EnvironmentMaterialApplicationForm,
    MeasurementLineHistoryEditForm,
    MeasurementPeriodForm,
    SettlementForm,
)
from billing.models import MeasurementLine, MeasurementLineHistory, MeasurementPeriod
from billing.services.measurement_lines import add_or_merge_contracted_line
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from rdo.forms import DailyWorkLogForm, ProjectWorkOrderInfoForm
from rdo.models import DailyWorkLog, ProjectWorkOrderInfo
from stock.issue_forms import IssueHeaderForm, WithdrawalApplicationForm
from stock.models import StockLocation, StockLocationType

User = get_user_model()


class Html5DateInputIsoFormatTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username="date_admin",
            email="date_admin@example.com",
            password="secret",
        )
        self.client.force_login(self.admin)

        self.client_obj = Client.objects.create(name="Cliente Data", document="55444333000122")
        self.project = Project.objects.create(client=self.client_obj, name="Obra Data ISO")
        self.unit = Unit.objects.create(code="un", name="Unidade")
        self.discipline = Discipline.objects.create(name="Eletrica")
        self.location = ProjectLocation.objects.create(
            project=self.project,
            code="L01",
            name="Local 01",
            order_index=1,
        )
        self.item = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.01",
            description="Luminaria LED",
            unit=self.unit,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("50.0000"),
            pu_labor=Decimal("20.0000"),
        )
        self.period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 12, 1),
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
        )
        self.line, _ = add_or_merge_contracted_line(
            period=self.period,
            item=self.item,
            location=self.location,
            qty_period=Decimal("2.000"),
            application_date=date(2026, 12, 15),
            created_by=self.admin,
        )
        self.history = self.line.histories.first()
        self.rdo = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 12, 5),
            responsible_name="Eng. Teste",
            created_by=self.admin,
        )
        self.work_order = ProjectWorkOrderInfo.objects.create(
            project=self.project,
            work_start_date=date(2026, 1, 10),
            expected_end_date=date(2026, 12, 20),
        )
        self.warehouse = StockLocation.objects.create(
            project=self.project,
            code="ALM-01",
            name="Almoxarifado Obra",
            location_type=StockLocationType.PROJECT,
            is_active=True,
        )

    def test_rdo_and_work_order_edit_pages_render_iso_date_values_in_pt_br(self):
        with translation.override("pt-br"):
            rdo_resp = self.client.get(reverse("rdo:daily_log_detail", args=[self.rdo.pk]))
            self.assertEqual(rdo_resp.status_code, 200)
            self.assertContains(rdo_resp, 'name="log_date" value="2026-12-05"')
            self.assertNotContains(rdo_resp, 'name="log_date" value="05/12/2026"')

            wo_resp = self.client.get(reverse("rdo:work_order", args=[self.project.pk]))
            self.assertEqual(wo_resp.status_code, 200)
            self.assertContains(wo_resp, 'name="work_start_date" value="2026-01-10"')
            self.assertContains(wo_resp, 'name="expected_end_date" value="2026-12-20"')

    def test_billing_and_stock_forms_render_iso_date_values_in_pt_br(self):
        with translation.override("pt-br"):
            # MeasurementPeriodForm
            meas_resp = self.client.get(reverse("billing:measurement_detail", args=[self.period.pk]))
            self.assertEqual(meas_resp.status_code, 200)
            self.assertContains(meas_resp, 'name="period-start_date" value="2026-12-01"')
            self.assertContains(meas_resp, 'name="period-end_date" value="2026-12-31"')

            # MeasurementLineHistoryEditForm
            hist_resp = self.client.get(reverse("billing:line_history_edit", args=[self.history.pk]))
            self.assertEqual(hist_resp.status_code, 200)
            self.assertContains(hist_resp, 'name="application_date" value="2026-12-15"')

            # Direct form widget checks for remaining forms with initial dates
            sample_date = date(2026, 12, 22)
            forms_to_check = [
                (DailyWorkLogForm(instance=self.rdo, project=self.project), "log_date", "2026-12-05"),
                (ProjectWorkOrderInfoForm(instance=self.work_order), "work_start_date", "2026-01-10"),
                (MeasurementPeriodForm(instance=self.period), "start_date", "2026-12-01"),
                (MeasurementLineHistoryEditForm(instance=self.history), "application_date", "2026-12-15"),
                (ContractedLineAddForm(period=self.period, initial={"application_date": sample_date}), "application_date", "2026-12-22"),
                (BulkContractedLineCommonForm(period=self.period, initial={"application_date": sample_date}), "application_date", "2026-12-22"),
                (EnvironmentMaterialApplicationForm(period=self.period, initial={"application_date": sample_date}), "application_date", "2026-12-22"),
                (SettlementForm(initial={"event_date": sample_date}), "event_date", "2026-12-22"),
                (
                    IssueHeaderForm(
                        location=self.warehouse,
                        user=self.admin,
                        request_id="11111111-1111-1111-1111-111111111111",
                    ),
                    "application_date",
                    None,
                ),
            ]
            for form_obj, field_name, expected_iso in forms_to_check:
                with self.subTest(form=type(form_obj).__name__, field=field_name):
                    rendered = str(form_obj[field_name])
                    self.assertIn('type="date"', rendered)
                    if expected_iso:
                        self.assertIn(f'value="{expected_iso}"', rendered)
                    else:
                        # Must be ISO YYYY-MM-DD (never DD/MM/YYYY with slashes)
                        self.assertNotIn("/", rendered.split('value="', 1)[1].split('"', 1)[0])

            # Also ensure WithdrawalApplicationForm widget uses ISO format
            self.assertEqual(WithdrawalApplicationForm.base_fields["application_date"].widget.format, "%Y-%m-%d")
