from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.test import TestCase
from openpyxl import Workbook, load_workbook

from billing.models import MeasurementLine, MeasurementLineKind, MeasurementPeriod
from billing.services.measurement_calc import compute_period_totals
from billing.services.measurement_lines import add_or_merge_contracted_line
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation, ProjectStage
from exports.models import ExportStatus
from exports.services.sienge_export import generate_sienge_master, generate_sienge_snapshot
from exports.services.xlsx_boletim import (
    CURRENCY_FORMAT,
    _compute_indexed_total,
    generate_xlsx_boletim,
    group_measurement_data_by_discipline,
)
from pricing.models import AdjustmentApplyTo
from utils.excel import escape_excel_formula


def _build_minimal_sienge_template(path: Path, *, capacity: int = 10) -> Path:
    wb = Workbook()
    ws_inst = wb.active
    ws_inst.title = "Cadastro Institucional"

    ws_stages = wb.create_sheet("Etapas")
    ws_stages.cell(row=5, column=1, value="Codigo")
    ws_stages.cell(row=5, column=2, value="Descricao")
    for r in range(6, 6 + capacity):
        ws_stages.cell(row=r, column=1, value=f"1.{r}")

    ws_contract = wb.create_sheet("Itens de Contrato")
    headers_c = [
        "Etapa", "Item", "Descricao", "Unid", "Qtd", "PU Mat", "PU MDO", "Tot Mat", "Tot MDO", "Tot Geral"
    ]
    for col, h in enumerate(headers_c, start=1):
        ws_contract.cell(row=5, column=col, value=h)
    for r in range(6, 6 + capacity):
        ws_contract.cell(row=r, column=2, value=f"TPL.{r}")

    ws_cons_item = wb.create_sheet("Medição Consolidada (Itens de C")
    headers_m = [
        "Etapa", "Item", "Descricao", "Quantidade Contratada", "Valor Contratado",
        "Saldo Total a Medir", "Quantidade Executada", "% Executado", "Valor Executado",
    ]
    for col, h in enumerate(headers_m, start=1):
        ws_cons_item.cell(row=5, column=col, value=h)
    for r in range(6, 6 + capacity):
        ws_cons_item.cell(row=r, column=2, value=f"TPL.{r}")

    ws_cons_stage = wb.create_sheet("Medição Consolidada (Etapas)")
    for col in range(1, 9):
        ws_cons_stage.cell(row=5, column=col, value=f"Col {col}")

    ws_m1 = wb.create_sheet("Medição 01")
    for col, h in enumerate(headers_m, start=1):
        ws_m1.cell(row=5, column=col, value=h)
    for r in range(6, 6 + capacity):
        ws_m1.cell(row=r, column=2, value=f"TPL.{r}")

    ws_extras = wb.create_sheet("EXTRAS (Lançamentos)")
    ws_extras.cell(row=1, column=1, value="Medicao")

    wb.save(path)
    wb.close()
    return path


class ExportIntegrityRegressionTests(TestCase):
    def setUp(self):
        self.client_obj = Client.objects.create(name="Cliente Export")
        self.project = Project.objects.create(name="Obra Export", client=self.client_obj)
        self.loc_a = ProjectLocation.objects.create(project=self.project, code="101", name="Apto 101")
        self.loc_b = ProjectLocation.objects.create(project=self.project, code="102", name="Apto 102")
        self.unit = Unit.objects.create(code="UN", name="Unidade")
        self.discipline = Discipline.objects.create(name="Eletrica Exp", code="1")
        ProjectStage.objects.create(project=self.project, code="1.1", name="Instalacoes", order_index=1)

    def test_escape_excel_formula_neutralizes_prefixes_and_preserves_single_dash(self):
        self.assertEqual(escape_excel_formula("-"), "-")
        self.assertEqual(escape_excel_formula("Texto normal"), "Texto normal")
        self.assertEqual(escape_excel_formula("=SUM(A1:A2)"), "'=SUM(A1:A2)")
        self.assertEqual(escape_excel_formula("+1+1"), "'+1+1")
        self.assertEqual(escape_excel_formula("-1+1"), "'-1+1")
        self.assertEqual(escape_excel_formula("@SUM(1)"), "'@SUM(1)")
        self.assertEqual(escape_excel_formula(Decimal("12.34")), Decimal("12.34"))

    def test_sienge_master_second_run_preserves_all_contract_items(self):
        item1 = BudgetItem.objects.create(
            project=self.project, eap_code="1.1.1", description="Item 1",
            unit=self.unit, qty_contracted=Decimal("10"), pu_material=Decimal("5"), pu_labor=Decimal("5"),
        )
        BudgetItem.objects.create(
            project=self.project, eap_code="1.1.2", description="Item 2",
            unit=self.unit, qty_contracted=Decimal("20"), pu_material=Decimal("5"), pu_labor=Decimal("5"),
        )
        BudgetItem.objects.create(
            project=self.project, eap_code="1.1.3", description="Item 3",
            unit=self.unit, qty_contracted=Decimal("30"), pu_material=Decimal("5"), pu_labor=Decimal("5"),
        )
        period1 = MeasurementPeriod.objects.create(
            project=self.project, number=1,
            ref_month=date(2026, 5, 1), start_date=date(2026, 5, 1), end_date=date(2026, 5, 31),
        )
        MeasurementLine.objects.create(
            period=period1, line_kind=MeasurementLineKind.CONTRACTED, item=item1, qty_period=Decimal("2"),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            template_path = _build_minimal_sienge_template(tmp_path / "sienge_template.xlsx", capacity=10)
            exports_dir = tmp_path / "exports"
            with (
                patch("exports.services.sienge_export.get_template_path", return_value=template_path),
                patch("exports.services.sienge_export.get_exports_dir", return_value=exports_dir),
            ):
                rec1, path1 = generate_sienge_master(self.project.id)
                self.assertEqual(rec1.status, ExportStatus.OK)
                self.assertEqual(rec1.summary_json["missing_eap_count"], 0)

                # Run 2 reloads Mestre_<slug>.xlsx where Medição 01 only has 1 item!
                rec2, path2 = generate_sienge_master(self.project.id)
                self.assertEqual(rec2.status, ExportStatus.OK)
                self.assertEqual(rec2.summary_json["missing_eap_count"], 0)

                wb = load_workbook(path2)
                try:
                    contract_ws = wb["Itens de Contrato"]
                    eaps = [contract_ws.cell(row=r, column=2).value for r in (6, 7, 8)]
                    self.assertEqual(eaps, ["1.1.1", "1.1.2", "1.1.3"])
                finally:
                    wb.close()

    def test_sienge_master_recovers_from_corrupted_existing_file(self):
        BudgetItem.objects.create(
            project=self.project, eap_code="1.1.1", description="Item 1",
            unit=self.unit, qty_contracted=Decimal("10"), pu_material=Decimal("5"), pu_labor=Decimal("5"),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            template_path = _build_minimal_sienge_template(tmp_path / "sienge_template.xlsx", capacity=5)
            exports_dir = tmp_path / "exports"
            corrupt_path = exports_dir / str(self.project.id) / "sienge" / "Mestre_obra-export.xlsx"
            corrupt_path.parent.mkdir(parents=True, exist_ok=True)
            corrupt_path.write_bytes(b"corrupted-not-a-zip")

            with (
                patch("exports.services.sienge_export.get_template_path", return_value=template_path),
                patch("exports.services.sienge_export.get_exports_dir", return_value=exports_dir),
            ):
                rec, out_path = generate_sienge_master(self.project.id)
                self.assertEqual(rec.status, ExportStatus.OK)
                self.assertIsNotNone(out_path)
                wb = load_workbook(out_path)
                try:
                    self.assertEqual(wb["Itens de Contrato"].cell(row=6, column=2).value, "1.1.1")
                finally:
                    wb.close()

    def test_sienge_preserves_four_decimal_unit_prices_and_escapes_formulas(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.1",
            description="=CMD|' /C calc'!A0",
            unit=self.unit,
            qty_contracted=Decimal("1000.000"),
            pu_material=Decimal("0.0040"),
            pu_labor=Decimal("0.0040"),
        )
        period = MeasurementPeriod.objects.create(
            project=self.project, number=1,
            ref_month=date(2026, 5, 1), start_date=date(2026, 5, 1), end_date=date(2026, 5, 31),
        )
        MeasurementLine.objects.create(
            period=period, line_kind=MeasurementLineKind.CONTRACTED, item=item, qty_period=Decimal("1000.000"),
        )
        _, _, expected_total = compute_period_totals(period.id)
        self.assertEqual(expected_total, Decimal("8.00"))

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            template_path = _build_minimal_sienge_template(tmp_path / "sienge_template.xlsx", capacity=5)
            exports_dir = tmp_path / "exports"
            with (
                patch("exports.services.sienge_export.get_template_path", return_value=template_path),
                patch("exports.services.sienge_export.get_exports_dir", return_value=exports_dir),
            ):
                rec, out_path = generate_sienge_snapshot(period.id)
                self.assertEqual(rec.status, ExportStatus.OK)
                wb = load_workbook(out_path)
                try:
                    contract_ws = wb["Itens de Contrato"]
                    self.assertEqual(contract_ws.cell(row=6, column=3).value, "'=CMD|' /C calc'!A0")
                    self.assertEqual(Decimal(str(contract_ws.cell(row=6, column=10).value)), Decimal("8.00"))
                    m1_ws = wb["Medição 01"]
                    self.assertEqual(Decimal(str(m1_ws.cell(row=6, column=9).value)), Decimal("8.00"))
                finally:
                    wb.close()

    def test_boletim_xlsx_accumulates_multiple_lines_reads_history_reference_and_escapes_formulas(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.1",
            description="=SUM(A1:A2)",
            unit=self.unit,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
            discipline=self.discipline,
        )
        period1 = MeasurementPeriod.objects.create(
            project=self.project, number=1,
            ref_month=date(2026, 4, 1), start_date=date(2026, 4, 1), end_date=date(2026, 4, 30),
        )
        add_or_merge_contracted_line(
            period=period1, item=item, location=self.loc_a, qty_period=Decimal("2.000"),
        )
        period2 = MeasurementPeriod.objects.create(
            project=self.project, number=2,
            ref_month=date(2026, 5, 1), start_date=date(2026, 5, 1), end_date=date(2026, 5, 31),
        )
        add_or_merge_contracted_line(
            period=period2,
            item=item,
            location=self.loc_a,
            qty_period=Decimal("3.000"),
            application_reference="Quarto Suite",
        )
        add_or_merge_contracted_line(
            period=period2,
            item=item,
            location=self.loc_b,
            qty_period=Decimal("4.000"),
            application_reference="Banheiro Social",
        )

        grouped = group_measurement_data_by_discipline(period2)
        rows = grouped["Eletrica Exp"]["contracted"]
        self.assertEqual(len(rows), 2)
        # Line 1 (ordenacao por local exato): previous=2 + 4 = 6 (60%); referencia vem do MeasurementLineHistory.
        self.assertEqual(rows[0][2], "Banheiro Social - 102")
        self.assertEqual(rows[0][7], Decimal("6.000"))
        self.assertEqual(rows[0][8], Decimal("0.6"))
        # Line 2: running accumulated = 2 + 4 + 3 = 9 (90%), not 2 + 3 = 5.
        self.assertEqual(rows[1][2], "Quarto Suite - 101")
        self.assertEqual(rows[1][7], Decimal("9.000"))
        self.assertEqual(rows[1][8], Decimal("0.9"))

        # Quantization of DRAFT indexed total.
        self.assertEqual(
            _compute_indexed_total(
                total_material=Decimal("10.00"),
                total_labor=Decimal("5.00"),
                apply_to=AdjustmentApplyTo.TOTAL,
                factor=Decimal("1.005555"),
            ),
            Decimal("15.08"),
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            tpl = Workbook()
            tpl_path = tmp_path / "boletim_template.xlsx"
            tpl.save(tpl_path)
            tpl.close()
            exports_dir = tmp_path / "exports"

            with (
                patch("exports.services.xlsx_boletim.get_template_path", side_effect=lambda name: tpl_path if name == "boletim_template.xlsx" else (_ for _ in ()).throw(FileNotFoundError())),
                patch("exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir),
            ):
                rec, out_path = generate_xlsx_boletim(period2.id)
                self.assertEqual(rec.status, ExportStatus.OK)
                wb = load_workbook(out_path)
                try:
                    ws = wb.active
                    values = [cell.value for row in ws.iter_rows() for cell in row]
                    self.assertIn("'=SUM(A1:A2)", values)
                    self.assertNotIn("=SUM(A1:A2)", values)
                    # Text summary rows must not receive currency number format.
                    for row_cells in ws.iter_rows():
                        for idx, cell in enumerate(row_cells):
                            if cell.value in ("INCC indice", "INCC base", "INCC fator") and idx + 1 < len(row_cells):
                                self.assertNotEqual(row_cells[idx + 1].number_format, CURRENCY_FORMAT)
                finally:
                    wb.close()
