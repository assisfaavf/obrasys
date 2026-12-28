from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import MeasurementLine, MeasurementLineKind, MeasurementPeriod
from billing.services.measurement_calc import (
    compute_indexed_total,
    get_items_cumulative_map,
    refresh_period_excess,
)
from billing.services import measurement_lines as measurement_lines_service
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from exports.services import sienge_export
from exports.services.xlsx_boletim import group_measurement_data_by_discipline
from pricing.models import AdjustmentApplyTo
from rdo.models import (
    DailyWorkActivityEntry,
    DailyWorkLog,
    DailyWorkMaterialEntry,
    DailyWorkOccurrence,
    DailyWorkTeamEntry,
)
from rdo.services.rdo_export import fill_daily_log_sheet
from openpyxl import Workbook


@override_settings(ROOT_URLCONF="config.urls")
class QueryPerformanceRegressionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="perf-qa",
            email="perf@example.com",
            password="secret",
        )
        self.client.force_login(self.user)
        self.api_client = APIClient()
        self.api_client.force_authenticate(self.user)

        self.client_obj = Client.objects.create(name="Cliente Perf")
        self.project = Project.objects.create(name="Obra Perf", client=self.client_obj)
        self.unit_un = Unit.objects.create(code="un", name="Unidade")
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.discipline = Discipline.objects.create(code="01", name="Eletrica")
        self.location = ProjectLocation.objects.create(
            project=self.project,
            code="TORRE-A",
            name="Torre A",
        )

    def _seed_budget_items_and_lines(self, period_1, period_2, start_idx: int, count: int):
        items = []
        for idx in range(start_idx, start_idx + count):
            item = BudgetItem.objects.create(
                project=self.project,
                eap_code=f"1.1.{idx:03d}",
                description=f"Item Perf {idx}",
                unit=self.unit_un if idx % 2 == 0 else self.unit_m,
                discipline=self.discipline,
                qty_contracted=Decimal("100.000"),
                pu_material=Decimal("10.0000"),
                pu_labor=Decimal("5.0000"),
            )
            MeasurementLine.objects.create(
                period=period_1,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=item,
                location=self.location,
                qty_period=Decimal("20.000"),
            )
            MeasurementLine.objects.create(
                period=period_2,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=item,
                location=self.location,
                qty_period=Decimal("15.000"),
            )
            items.append(item)
        return items

    def test_measurement_detail_and_refresh_excess_use_constant_queries_as_items_grow(self):
        period_1 = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 1, 1),
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        period_2 = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 2, 1),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        self._seed_budget_items_and_lines(period_1, period_2, start_idx=1, count=2)

        url = reverse("billing:measurement_detail", args=[period_2.id])
        with CaptureQueriesContext(connection) as ctx_small:
            resp_small = self.client.get(url)
        self.assertEqual(resp_small.status_code, 200)

        with CaptureQueriesContext(connection) as ctx_refresh_small:
            refresh_period_excess(period_2.id)

        # Add 10 more items and lines across both periods
        self._seed_budget_items_and_lines(period_1, period_2, start_idx=3, count=10)

        with CaptureQueriesContext(connection) as ctx_large:
            resp_large = self.client.get(url)
        self.assertEqual(resp_large.status_code, 200)

        with CaptureQueriesContext(connection) as ctx_refresh_large:
            refresh_period_excess(period_2.id)

        # Query count must stay O(1) independent of item count
        self.assertEqual(len(ctx_large), len(ctx_small))
        self.assertEqual(len(ctx_refresh_large), len(ctx_refresh_small))

    def test_bulk_materials_add_runs_rebuild_once_per_batch(self):
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 3, 1),
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
        )
        items = [
            BudgetItem.objects.create(
                project=self.project,
                eap_code=f"2.1.{idx:02d}",
                description=f"Bulk Item {idx}",
                unit=self.unit_un,
                discipline=self.discipline,
                qty_contracted=Decimal("50.000"),
                pu_material=Decimal("4.0000"),
                pu_labor=Decimal("2.0000"),
            )
            for idx in range(1, 6)
        ]

        post_data = {
            "bulk-location": str(self.location.id),
            "bulk-application_date": "2026-03-10",
            "bulk-application_reference": "Apto 101",
            "bulk-note": "Lote perf",
            "items-TOTAL_FORMS": str(len(items)),
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
        }
        for idx, item in enumerate(items):
            post_data[f"items-{idx}-item"] = str(item.id)
            post_data[f"items-{idx}-qty_period"] = "5.000"

        url = reverse("billing:measurement_bulk_materials_add", args=[period.id])
        with patch(
            "billing.views.rebuild_generated_additional_lines",
            wraps=measurement_lines_service.rebuild_generated_additional_lines,
        ) as mock_rebuild:
            resp = self.client.post(url, post_data)

        self.assertRedirects(resp, reverse("billing:measurement_detail", args=[period.id]))
        self.assertEqual(mock_rebuild.call_count, 1)
        self.assertEqual(period.lines.count(), 5)

    def test_rdo_project_list_uses_constant_queries_and_shows_exact_counts(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="3.1.01",
            description="Item RDO",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("50.000"),
            pu_material=Decimal("1.0000"),
            pu_labor=Decimal("1.0000"),
        )

        def create_log(day_num: int):
            log = DailyWorkLog.objects.create(
                project=self.project,
                log_date=date(2026, 4, day_num),
                responsible_name=f"Eng {day_num}",
                created_by=self.user,
            )
            DailyWorkTeamEntry.objects.create(
                daily_log=log, team_name="Equipe A", worker_count=4, activity_description="Instalacao",
            )
            DailyWorkTeamEntry.objects.create(
                daily_log=log, team_name="Equipe B", worker_count=3, activity_description="Acabamento",
            )
            DailyWorkActivityEntry.objects.create(daily_log=log, description="Atividade 1", location=self.location)
            DailyWorkOccurrence.objects.create(daily_log=log, description="Chuva leve")
            DailyWorkMaterialEntry.objects.create(
                daily_log=log, item=item, location=self.location, quantity=Decimal("2.000"), unit_snapshot="un",
            )
            return log

        create_log(1)
        url = reverse("rdo:project_rdo_list", args=[self.project.id])
        with CaptureQueriesContext(connection) as ctx_small:
            resp_small = self.client.get(url)
        self.assertEqual(resp_small.status_code, 200)
        self.assertContains(resp_small, "2 equipe(s)")
        self.assertContains(resp_small, "1 atividade(s)")
        self.assertContains(resp_small, "1 ocorrência(s)")
        self.assertContains(resp_small, "1 material(is)")

        for day_num in range(2, 9):
            create_log(day_num)

        with CaptureQueriesContext(connection) as ctx_large:
            resp_large = self.client.get(url)
        self.assertEqual(resp_large.status_code, 200)
        self.assertEqual(len(ctx_large), len(ctx_small))

    def test_rdo_export_fill_uses_prefetched_relations_without_extra_queries(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="3.2.01",
            description="Item RDO Export",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("50.000"),
            pu_material=Decimal("1.0000"),
            pu_labor=Decimal("1.0000"),
        )
        log = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 4, 20),
            responsible_name="Eng Export",
            created_by=self.user,
        )
        DailyWorkTeamEntry.objects.create(
            daily_log=log,
            team_name="Equipe X",
            worker_count=2,
            location=self.location,
            activity_description="Montagem eletrica",
        )
        DailyWorkActivityEntry.objects.create(
            daily_log=log, description="Montagem", location=self.location, discipline=self.discipline,
        )
        DailyWorkOccurrence.objects.create(daily_log=log, description="Sem ocorrencias")
        DailyWorkMaterialEntry.objects.create(
            daily_log=log, item=item, location=self.location, quantity=Decimal("3.000"), unit_snapshot="un",
        )

        prefetched_log = (
            DailyWorkLog.objects.select_related("project", "project__client", "project__work_order_info")
            .prefetch_related(
                "activity_entries__location",
                "activity_entries__discipline",
                "occurrences",
                "team_entries__location",
                "material_entries__item",
                "material_entries__location",
            )
            .get(pk=log.pk)
        )

        wb = Workbook()
        wb.active.title = "Diário de Obras"
        with self.assertNumQueries(0):
            fill_daily_log_sheet(wb, prefetched_log)
        wb.close()

    def test_api_list_endpoints_use_subquery_counts_without_cartesian_joins(self):
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        for idx in range(1, 4):
            item = BudgetItem.objects.create(
                project=self.project,
                eap_code=f"4.1.{idx:02d}",
                description=f"API Item {idx}",
                unit=self.unit_un,
                qty_contracted=Decimal("10.000"),
                pu_material=Decimal("5.0000"),
                pu_labor=Decimal("5.0000"),
            )
            MeasurementLine.objects.create(
                period=period,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=item,
                location=self.location,
                qty_period=Decimal("2.000"),
            )
        log = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 5, 10),
            responsible_name="Eng API",
            created_by=self.user,
        )
        DailyWorkTeamEntry.objects.create(daily_log=log, team_name="T1", worker_count=2, activity_description="Serv 1")
        DailyWorkTeamEntry.objects.create(daily_log=log, team_name="T2", worker_count=3, activity_description="Serv 2")
        DailyWorkActivityEntry.objects.create(daily_log=log, description="A1")

        for url_name, expected_assertions in (
            ("api:project-list", lambda row: (row["locations_count"] == 1 and row["budget_items_count"] == 3 and row["measurement_periods_count"] == 1 and row["daily_work_logs_count"] == 1)),
            ("api:measurementperiod-list", lambda row: (row["lines_count"] == 3 and row["settlements_count"] == 0)),
            ("api:dailyworklog-list", lambda row: (row["team_entries_count"] == 2 and row["activity_entries_count"] == 1 and row["occurrences_count"] == 0 and row["material_entries_count"] == 0)),
        ):
            with self.subTest(endpoint=url_name):
                with CaptureQueriesContext(connection) as ctx:
                    resp = self.api_client.get(reverse(url_name))
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(expected_assertions(resp.data["results"][0]))
                # Ensure no COUNT(DISTINCT ...) Cartesian join is generated
                sql_blob = "\n".join(q["sql"].upper() for q in ctx.captured_queries)
                self.assertNotIn("COUNT(DISTINCT", sql_blob)

    def test_boletim_grouping_and_sienge_progress_use_grouped_cumulative_queries(self):
        period_1 = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 1, 1),
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        period_2 = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 2, 1),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        items = self._seed_budget_items_and_lines(period_1, period_2, start_idx=1, count=2)

        with CaptureQueriesContext(connection) as ctx_small:
            group_measurement_data_by_discipline(period_2)

        more_items = self._seed_budget_items_and_lines(period_1, period_2, start_idx=3, count=10)
        with CaptureQueriesContext(connection) as ctx_large:
            group_measurement_data_by_discipline(period_2)

        self.assertEqual(len(ctx_large), len(ctx_small))

        # Grouped cumulative helper matches expected totals in a single query
        all_ids = [item.id for item in items + more_items]
        with self.assertNumQueries(1):
            cumulative_map = get_items_cumulative_map(self.project, all_ids, period_1.number)
        self.assertEqual(len(cumulative_map), 12)
        self.assertTrue(all(val == Decimal("20.000") for val in cumulative_map.values()))

        # Shared compute_indexed_total quantizes to 2 decimal places across all modes
        self.assertEqual(
            compute_indexed_total(
                total_material=Decimal("10.00"),
                total_labor=Decimal("5.00"),
                apply_to=AdjustmentApplyTo.TOTAL,
                factor=Decimal("1.111111"),
            ),
            Decimal("16.67"),
        )

    def test_sienge_workbook_generation_builds_contract_progress_once_per_period(self):
        period_1 = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 1, 1),
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )
        period_2 = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 2, 1),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        self._seed_budget_items_and_lines(period_1, period_2, start_idx=1, count=4)

        periods = list(
            self.project.measurement_periods.prefetch_related(
                "lines__item__unit", "lines__location", "lines__extra_unit", "lines__histories"
            ).order_by("number")
        )
        with patch.object(
            sienge_export,
            "_build_contract_progress",
            wraps=sienge_export._build_contract_progress,
        ) as mock_progress:
            workbook, summary = sienge_export._generate_workbook_for_periods(
                project=self.project,
                periods=periods,
            )
            workbook.close()

        self.assertEqual(mock_progress.call_count, 2)
        self.assertEqual(summary["period_count"], 2)

    def test_bulk_add_exposes_real_balances_and_reports_exact_offending_items_on_excess(self):
        period_1 = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
        )
        period_2 = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 7, 1),
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 31),
        )
        item_a = BudgetItem.objects.create(
            project=self.project,
            eap_code="5.1.01",
            description="Cabo Excedente A",
            unit=self.unit_m,
            discipline=self.discipline,
            qty_contracted=Decimal("50.000"),
            pu_material=Decimal("4.0000"),
            pu_labor=Decimal("2.0000"),
        )
        item_b = BudgetItem.objects.create(
            project=self.project,
            eap_code="5.1.02",
            description="Tubo Excedente B",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("20.000"),
            pu_material=Decimal("3.0000"),
            pu_labor=Decimal("1.0000"),
        )
        item_ok = BudgetItem.objects.create(
            project=self.project,
            eap_code="5.1.03",
            description="Caixa Dentro Saldo",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("40.000"),
            pu_material=Decimal("2.0000"),
            pu_labor=Decimal("1.0000"),
        )
        # Consume 30m of item_a in period 1 and 8m in period 2 -> remaining available = 12m
        MeasurementLine.objects.create(
            period=period_1, line_kind=MeasurementLineKind.CONTRACTED, item=item_a, location=self.location, qty_period=Decimal("30.000"),
        )
        MeasurementLine.objects.create(
            period=period_2, line_kind=MeasurementLineKind.CONTRACTED, item=item_a, location=self.location, qty_period=Decimal("8.000"),
        )

        url = reverse("billing:measurement_bulk_materials_add", args=[period_2.id])
        get_resp = self.client.get(url)
        self.assertEqual(get_resp.status_code, 200)
        balances = get_resp.context["bulk_item_balances"]
        self.assertEqual(Decimal(balances[str(item_a.id)]["available"]), Decimal("12.000"))
        self.assertEqual(Decimal(balances[str(item_b.id)]["available"]), Decimal("20.000"))
        self.assertContains(get_resp, "bulk-item-balances-data")
        self.assertContains(get_resp, "Saldo contratual")

        # Submit batch where item_a (20 > 12) and item_b (25 > 20) exceed without justification
        post_resp = self.client.post(
            url,
            {
                "bulk-location": str(self.location.id),
                "bulk-application_date": "2026-07-10",
                "bulk-application_reference": "Apto 202",
                "bulk-note": "",
                "bulk-excess_justification": "",
                "items-TOTAL_FORMS": "3",
                "items-INITIAL_FORMS": "0",
                "items-MIN_NUM_FORMS": "0",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-item": str(item_a.id),
                "items-0-qty_period": "20.000",
                "items-0-excess_justification": "",
                "items-1-item": str(item_b.id),
                "items-1-qty_period": "25.000",
                "items-1-excess_justification": "",
                "items-2-item": str(item_ok.id),
                "items-2-qty_period": "10.000",
                "items-2-excess_justification": "",
            },
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertContains(post_resp, "5.1.01 - Cabo Excedente A")
        self.assertContains(post_resp, "excedente de 8,00 m")
        self.assertContains(post_resp, "5.1.02 - Tubo Excedente B")
        self.assertContains(post_resp, "excedente de 5,00 un")
        # Nothing new was saved because validation failed atomically
        self.assertEqual(period_2.lines.count(), 1)

    def test_bulk_add_per_row_excess_justification_overrides_shared_fallback(self):
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 8, 1),
            start_date=date(2026, 8, 1),
            end_date=date(2026, 8, 31),
        )
        item_a = BudgetItem.objects.create(
            project=self.project,
            eap_code="6.1.01",
            description="Item Motivo Proprio",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("5.0000"),
            pu_labor=Decimal("2.0000"),
        )
        item_b = BudgetItem.objects.create(
            project=self.project,
            eap_code="6.1.02",
            description="Item Motivo Geral",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("5.0000"),
            pu_labor=Decimal("2.0000"),
        )
        item_c = BudgetItem.objects.create(
            project=self.project,
            eap_code="6.1.03",
            description="Item Sem Excedente",
            unit=self.unit_un,
            discipline=self.discipline,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("5.0000"),
            pu_labor=Decimal("2.0000"),
        )

        url = reverse("billing:measurement_bulk_materials_add", args=[period.id])
        resp = self.client.post(
            url,
            {
                "bulk-location": str(self.location.id),
                "bulk-application_date": "2026-08-12",
                "bulk-application_reference": "Torre A",
                "bulk-note": "Medicao agosto",
                "bulk-excess_justification": "Revisao geral de projeto Rev. 04",
                "items-TOTAL_FORMS": "3",
                "items-INITIAL_FORMS": "0",
                "items-MIN_NUM_FORMS": "0",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-item": str(item_a.id),
                "items-0-qty_period": "15.000",
                "items-0-excess_justification": "Divergencia especifica planilha vs obra",
                "items-1-item": str(item_b.id),
                "items-1-qty_period": "12.000",
                "items-1-excess_justification": "",
                "items-2-item": str(item_c.id),
                "items-2-qty_period": "5.000",
                "items-2-excess_justification": "",
            },
        )
        self.assertRedirects(resp, reverse("billing:measurement_detail", args=[period.id]))

        line_a = period.lines.get(item=item_a)
        line_b = period.lines.get(item=item_b)
        line_c = period.lines.get(item=item_c)
        self.assertEqual(line_a.excess_qty, Decimal("5.000"))
        self.assertEqual(line_a.excess_justification, "Divergencia especifica planilha vs obra")
        self.assertEqual(line_b.excess_qty, Decimal("2.000"))
        self.assertEqual(line_b.excess_justification, "Revisao geral de projeto Rev. 04")
        self.assertEqual(line_c.excess_qty, Decimal("0.000"))
        self.assertEqual(line_c.excess_justification, "")
