import base64
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from openpyxl import Workbook, load_workbook

from billing.models import MeasurementLine, MeasurementLineHistory, MeasurementLineKind, MeasurementPeriod
from billing.services.measurement_calc import finalize_period
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation, ProjectStage
from exports.models import ExportStatus, ExportType, MeasurementExport
from exports.services.sienge_export import (
    generate_sienge_master,
    generate_sienge_snapshot,
    get_measurement_sheet_name,
)
from exports.services.xlsx_boletim import (
    DEFAULT_DISCIPLINE,
    DETAIL_MODE_BY_LOCATION,
    DETAIL_MODE_CONSOLIDATED,
    generate_xlsx_boletim,
    group_measurement_data_by_discipline,
)


class XlsxBoletimServiceTests(TestCase):
    def setUp(self):
        self.client_obj = Client.objects.create(name="Cliente Export")
        self.project = Project.objects.create(name="Projeto Export", client=self.client_obj)
        self.unit = Unit.objects.create(code="M2_EXPORT", name="Metro quadrado")
        self.discipline_electrical = Discipline.objects.create(name="ELETRICA")
        self.item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Item teste",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        self.period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 2, 1),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        MeasurementLine.objects.create(
            period=self.period,
            line_kind="CONTRACTED",
            item=self.item,
            qty_period=Decimal("5"),
            justification="Linha base",
        )
        MeasurementLine.objects.create(
            period=self.period,
            line_kind="EXTRA",
            extra_description="Servico extra",
            extra_unit=self.unit,
            qty_period=Decimal("2"),
            extra_pu_material=Decimal("12"),
            extra_pu_labor=Decimal("8"),
            justification="Necessidade adicional",
        )
        finalize_period(self.period.id)
        self.period.refresh_from_db()

    def _create_template(self, path: Path) -> Path:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Boletim"
        sheet["A1"] = "Template base"
        workbook.save(path)
        return path

    def _create_logo(self, path: Path) -> Path:
        png_base64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO7Yw3QAAAAASUVORK5CYII="
        path.write_bytes(base64.b64decode(png_base64))
        return path

    def _template_side_effect(self, template_path: Path, logo_path: Path):
        def _resolver(template_name: str) -> Path:
            if template_name == "boletim_template.xlsx":
                return template_path
            if template_name == "Logo-rem.png":
                return logo_path
            raise FileNotFoundError(template_name)

        return _resolver

    def _create_template_with_merged_cells(self, path: Path) -> Path:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Boletim"
        sheet["A1"] = "Cabecalho mesclado"
        sheet.merge_cells("A1:D1")
        sheet["B3"] = "Meta"
        sheet.merge_cells("B3:E3")
        sheet["I3"] = "Meta"
        sheet.merge_cells("I3:K3")
        workbook.save(path)
        return path

    def test_generate_xlsx_boletim_creates_file(self):
        with tempfile.TemporaryDirectory(prefix="xlsx-template-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(self.period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertIsNotNone(output_path)
            self.assertTrue(Path(output_path).exists())
            self.assertTrue(str(output_path).endswith(".xlsx"))

            workbook = load_workbook(output_path)
            sheet = workbook[workbook.sheetnames[0]]
            self.assertEqual(sheet["D1"].value, "RUA CONSELHEIRO RODRIGUES JUNIOR, 359, CENTRO - SOBRAL - CE.")
            self.assertEqual(sheet["D2"].value, "FONE: (88) 988021038 - EMAIL: spateeng@gmail.com")
            self.assertEqual(sheet["D3"].value, "C.G.C.: 23.471.824/0001 - 45")
            self.assertEqual(sheet["D4"].value, "C.G.F. : 06.853.399 - 3")
            self.assertEqual(sheet["B5"].value, "F A ALVES VASCONCELOS LTDA.")
            self.assertEqual(sheet["D1"].value, "RUA CONSELHEIRO RODRIGUES JUNIOR, 359, CENTRO - SOBRAL - CE.")
            self.assertEqual(sheet["B5"].value, "F A ALVES VASCONCELOS LTDA.")
            self.assertEqual(sheet["B7"].value, "BOLETIM DE MEDICAO")
            self.assertEqual(sheet["D9"].value, self.project.name)
            for col_letter in ("A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L"):
                self.assertFalse(sheet.column_dimensions[col_letter].hidden)
            self.assertLessEqual(sheet.max_column, 12)
            self.assertIn("$B$1:$L$", str(sheet.print_area))
            self.assertEqual(len(sheet._images), 1)
            all_values = [
                cell.value
                for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row)
                for cell in row
                if cell.value not in (None, "")
            ]
            self.assertIn(f"Responsável — {self.client_obj.name}", all_values)
            self.assertIn("Responsável — F A ALVES VASCONCELOS LTDA.", all_values)
            self.assertIn("__________________, _____ de ___________________ de _____", all_values)
            self.assertTrue(
                any(
                    "R$" in str(cell.number_format or "")
                    for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row)
                    for cell in row
                )
            )

    def test_generate_xlsx_boletim_creates_measurement_export_record(self):
        with tempfile.TemporaryDirectory(prefix="xlsx-export-record-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, _ = generate_xlsx_boletim(self.period.id)

            self.assertEqual(export_record.export_type, ExportType.XLSX_BOLETIM)
            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertTrue(export_record.file_path.endswith(".xlsx"))
            self.assertTrue(
                MeasurementExport.objects.filter(
                    period=self.period,
                    export_type=ExportType.XLSX_BOLETIM,
                    status=ExportStatus.OK,
                ).exists()
            )

    def test_generate_xlsx_boletim_succeeds_with_merged_cells_in_template(self):
        with tempfile.TemporaryDirectory(prefix="xlsx-merged-template-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template_with_merged_cells(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(self.period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertIsNotNone(output_path)
            self.assertTrue(Path(output_path).exists())

    @patch("exports.services.xlsx_boletim.get_template_path")
    def test_generate_xlsx_boletim_missing_template_returns_error(self, template_mock):
        template_mock.side_effect = FileNotFoundError("missing")

        export_record, output_path = generate_xlsx_boletim(self.period.id)

        self.assertEqual(export_record.status, ExportStatus.ERROR)
        self.assertEqual(export_record.export_type, ExportType.XLSX_BOLETIM)
        self.assertIsNone(output_path)
        self.assertIn("boletim_template.xlsx", export_record.error_message)

    def test_generate_xlsx_boletim_allows_draft_period_with_realtime_totals(self):
        draft_period = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 3, 1),
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
        )
        MeasurementLine.objects.create(
            period=draft_period,
            line_kind="CONTRACTED",
            item=self.item,
            qty_period=Decimal("1"),
        )

        with tempfile.TemporaryDirectory(prefix="xlsx-draft-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(draft_period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertIsNotNone(output_path)

            workbook = load_workbook(output_path)
            sheet = workbook[workbook.sheetnames[0]]
            self.assertEqual(sheet["B7"].value, "BOLETIM PRELIMINAR")
            self.assertEqual(sheet["I11"].value, "RASCUNHO")

            total_medicao = None
            for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, values_only=True):
                if "Total medicao" not in row:
                    continue
                label_col = row.index("Total medicao")
                total_medicao = row[label_col + 1]
                break

            self.assertIsNotNone(total_medicao)
            self.assertEqual(Decimal(str(total_medicao)), Decimal("15"))

    def test_generate_xlsx_boletim_separates_contracted_effective_and_excess(self):
        item_excess = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.1",
            description="Item com excedente",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        period_prev = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 3, 1),
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
        )
        MeasurementLine.objects.create(
            period=period_prev,
            line_kind="CONTRACTED",
            item=item_excess,
            qty_period=Decimal("80"),
        )
        finalize_period(period_prev.id)

        period_current = MeasurementPeriod.objects.create(
            project=self.project,
            number=3,
            ref_month=date(2026, 4, 1),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        MeasurementLine.objects.create(
            period=period_current,
            line_kind="CONTRACTED",
            item=item_excess,
            qty_period=Decimal("30"),
            excess_justification="Aprovacao tecnica",
        )
        finalize_period(period_current.id)

        with tempfile.TemporaryDirectory(prefix="xlsx-excess-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(period_current.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            sheet = workbook[workbook.sheetnames[0]]

            contracted_row = None
            overflow_row = None
            for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, values_only=True):
                if "2.1" not in row or "Item com excedente" not in row:
                    continue
                if "Aprovacao tecnica" in row:
                    overflow_row = row
                else:
                    contracted_row = row

            self.assertIsNotNone(contracted_row)
            self.assertIsNotNone(overflow_row)

            contracted_eap_idx = contracted_row.index("2.1")
            overflow_eap_idx = overflow_row.index("2.1")
            # EAP de Itens Contratados e Itens com Excedente ficam alinhados na mesma coluna (B)
            self.assertEqual(contracted_eap_idx, overflow_eap_idx)
            # Descricao ocupa C:D (2 colunas), entao Periodo fica em +7, Excedente em +4, Justificativa em +6
            self.assertEqual(Decimal(str(contracted_row[contracted_eap_idx + 7])), Decimal("20"))
            self.assertEqual(Decimal(str(overflow_row[overflow_eap_idx + 4])), Decimal("10"))
            self.assertEqual(overflow_row[overflow_eap_idx + 6], "Aprovacao tecnica")

    def test_group_measurement_data_by_discipline(self):
        electrical = Discipline.objects.create(name="ELETRICA TESTE")
        hydraulic = Discipline.objects.create(name="HIDROSSANITARIA")
        electrical_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.1",
            description="Eletrica",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
            discipline=electrical,
        )
        hydraulic_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="3.1",
            description="Hidraulica",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("8"),
            pu_labor=Decimal("4"),
            discipline=hydraulic,
        )
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=4,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=hydraulic_item,
            qty_period=Decimal("2"),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=electrical_item,
            qty_period=Decimal("3"),
        )

        grouped = group_measurement_data_by_discipline(period)

        self.assertEqual(list(grouped.keys()), ["ELETRICA TESTE", "HIDROSSANITARIA"])
        self.assertEqual(grouped["ELETRICA TESTE"]["contracted"][0][0], "2.1")
        self.assertEqual(grouped["HIDROSSANITARIA"]["contracted"][0][0], "3.1")

    def test_group_measurement_data_orders_disciplines_by_numeric_code(self):
        discipline_10 = Discipline.objects.create(name="Disciplina dez", code="10")
        discipline_2 = Discipline.objects.create(name="Disciplina dois", code="2")
        discipline_1 = Discipline.objects.create(name="Disciplina um", code="1")
        discipline_3 = Discipline.objects.create(name="Disciplina tres", code="3")
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=7,
            ref_month=date(2026, 8, 1),
            start_date=date(2026, 8, 1),
            end_date=date(2026, 8, 31),
        )

        for index, discipline in enumerate(
            [discipline_10, discipline_2, discipline_1, discipline_3, None],
            start=1,
        ):
            item = BudgetItem.objects.create(
                project=self.project,
                eap_code=f"7.{index}",
                description=f"Item {index}",
                unit=self.unit,
                qty_contracted=Decimal("100"),
                pu_material=Decimal("10"),
                pu_labor=Decimal("5"),
                discipline=discipline,
            )
            MeasurementLine.objects.create(
                period=period,
                line_kind=MeasurementLineKind.CONTRACTED,
                item=item,
                qty_period=Decimal("1"),
            )

        grouped = group_measurement_data_by_discipline(period)

        self.assertEqual(
            list(grouped.keys()),
            [
                "Disciplina um",
                "Disciplina dois",
                "Disciplina tres",
                "Disciplina dez",
                DEFAULT_DISCIPLINE,
            ],
        )

    def test_group_measurement_data_uses_sem_disciplina_fallback(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="4.1",
            description="Sem disciplina",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=5,
            ref_month=date(2026, 6, 1),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("2"),
        )

        grouped = group_measurement_data_by_discipline(period)

        self.assertEqual(list(grouped.keys()), [DEFAULT_DISCIPLINE])
        self.assertEqual(grouped[DEFAULT_DISCIPLINE]["contracted"][0][0], "4.1")

    def test_excess_grouped_by_original_item_discipline(self):
        discipline = Discipline.objects.create(name="ESTRUTURAL")
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="5.1",
            description="Item excedente",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
            discipline=discipline,
        )
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=6,
            ref_month=date(2026, 7, 1),
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 31),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("12"),
            excess_qty=Decimal("2"),
            excess_justification="Necessario em campo",
        )

        grouped = group_measurement_data_by_discipline(period)

        self.assertEqual(grouped["ESTRUTURAL"]["contracted"][0][0], "5.1")
        self.assertEqual(grouped["ESTRUTURAL"]["overflow"][0][0], "5.1")
        self.assertEqual(grouped["ESTRUTURAL"]["overflow"][0][5], "Necessario em campo")

    def test_generate_xlsx_boletim_renders_discipline_blocks(self):
        self.item.discipline = self.discipline_electrical
        self.item.save(update_fields=["discipline"])

        with tempfile.TemporaryDirectory(prefix="xlsx-discipline-block-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(self.period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            sheet = workbook[workbook.sheetnames[0]]
            values = [
                cell
                for row in sheet.iter_rows(values_only=True)
                for cell in row
                if cell not in (None, "")
            ]
            self.assertIn("DISCIPLINA: ELETRICA", values)
            self.assertIn(f"DISCIPLINA: {DEFAULT_DISCIPLINE}", values)
            self.assertIn("ITENS CONTRATADOS", values)
            self.assertIn("ITENS EXTRAS", values)
            self.assertIn("Assinaturas", values)

    def test_generate_xlsx_boletim_by_location_splits_exact_locations_and_excess(self):
        loc_202 = ProjectLocation.objects.create(project=self.project, code="202", name="Apto 202")
        loc_203 = ProjectLocation.objects.create(project=self.project, code="203", name="Apto 203")
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="8.1",
            description="Caixa de passagem 4x2",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
            discipline=self.discipline_electrical,
        )
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=8,
            ref_month=date(2026, 9, 1),
            start_date=date(2026, 9, 1),
            end_date=date(2026, 9, 30),
        )
        line_202 = MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            location=loc_202,
            qty_period=Decimal("95"),
            excess_qty=Decimal("5"),
            excess_justification="Ajuste em campo",
        )
        MeasurementLineHistory.objects.create(
            line=line_202,
            quantity_added=Decimal("60"),
            application_date=date(2026, 9, 5),
            application_reference="banheiro suíte 2",
        )
        MeasurementLineHistory.objects.create(
            line=line_202,
            quantity_added=Decimal("35"),
            application_date=date(2026, 9, 6),
            application_reference="banheiro social",
        )
        line_203 = MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            location=loc_203,
            qty_period=Decimal("10"),
        )
        MeasurementLineHistory.objects.create(
            line=line_203,
            quantity_added=Decimal("10"),
            application_date=date(2026, 9, 7),
            application_reference="cozinha",
        )

        grouped = group_measurement_data_by_discipline(period, detail_mode=DETAIL_MODE_BY_LOCATION)
        contracted_rows = grouped["ELETRICA"]["contracted"]
        overflow_rows = grouped["ELETRICA"]["overflow"]

        # 3 linhas distintas (1 por local exato) com quantidades exatas e acumulado crescente
        self.assertEqual(len(contracted_rows), 3)
        by_loc = {row[2]: row for row in contracted_rows}
        self.assertEqual(
            set(by_loc.keys()),
            {"banheiro suíte 2 - 202", "banheiro social - 202", "cozinha - 203"},
        )
        self.assertEqual(by_loc["banheiro suíte 2 - 202"][6], Decimal("60"))
        self.assertEqual(by_loc["banheiro social - 202"][6], Decimal("30"))
        self.assertEqual(by_loc["cozinha - 203"][6], Decimal("10"))
        self.assertEqual(
            [row[7] for row in contracted_rows],
            sorted(row[7] for row in contracted_rows),
        )
        self.assertEqual(contracted_rows[-1][7], Decimal("100"))

        # Excedente alocado exatamente no local onde ultrapassou (banheiro social - 202)
        self.assertEqual(len(overflow_rows), 1)
        self.assertEqual(overflow_rows[0][0], "8.1")
        self.assertEqual(overflow_rows[0][2], "banheiro social - 202")
        self.assertEqual(overflow_rows[0][3], Decimal("5"))

        with tempfile.TemporaryDirectory(prefix="xlsx-by-location-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(
                    period.id,
                    detail_mode=DETAIL_MODE_BY_LOCATION,
                )

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertTrue(output_path.name.endswith("_por_local.xlsx"))
            wb = load_workbook(output_path)
            sheet = wb[wb.sheetnames[0]]
            all_values = [
                cell
                for row in sheet.iter_rows(values_only=True)
                for cell in row
                if cell not in (None, "")
            ]
            self.assertIn("Local", all_values)
            self.assertIn("banheiro suíte 2 - 202", all_values)
            self.assertIn("banheiro social - 202", all_values)
            self.assertIn("cozinha - 203", all_values)

    def test_generate_xlsx_boletim_consolidated_omits_local_and_sums_item_rows(self):
        loc_202 = ProjectLocation.objects.create(project=self.project, code="202", name="Apto 202")
        loc_203 = ProjectLocation.objects.create(project=self.project, code="203", name="Apto 203")
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="9.1",
            description="Cabo flexível 2,5mm",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
            discipline=self.discipline_electrical,
        )
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=9,
            ref_month=date(2026, 10, 1),
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 31),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            location=loc_202,
            application_reference="banheiro suíte 2",
            qty_period=Decimal("70"),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            location=loc_203,
            application_reference="cozinha",
            qty_period=Decimal("40"),
            excess_qty=Decimal("10"),
            excess_justification="Excedente aprovado",
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.EXTRA,
            extra_description="Serviço extra consolidado",
            extra_unit=self.unit,
            location=loc_202,
            qty_period=Decimal("2"),
            extra_pu_material=Decimal("20"),
            extra_pu_labor=Decimal("10"),
            justification="Aditivo",
        )

        grouped = group_measurement_data_by_discipline(period, detail_mode=DETAIL_MODE_CONSOLIDATED)
        contracted_rows = grouped["ELETRICA"]["contracted"]
        overflow_rows = grouped["ELETRICA"]["overflow"]
        extra_rows = grouped[DEFAULT_DISCIPLINE]["extras"]

        # Consolida as duas linhas do mesmo item em apenas 1 linha contratada (70 + 40 - 10 = 100)
        self.assertEqual(len(contracted_rows), 1)
        self.assertEqual(contracted_rows[0][0], "9.1")
        self.assertEqual(contracted_rows[0][5], Decimal("100"))
        self.assertEqual(contracted_rows[0][6], Decimal("100"))
        self.assertEqual(len(overflow_rows), 1)
        self.assertEqual(overflow_rows[0][0], "9.1")
        self.assertEqual(overflow_rows[0][2], Decimal("10"))
        self.assertEqual(overflow_rows[0][4], "Excedente aprovado")
        self.assertEqual(len(extra_rows), 1)
        self.assertEqual(extra_rows[0][0], "Serviço extra consolidado")

        with tempfile.TemporaryDirectory(prefix="xlsx-consolidated-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_template(temp_root / "boletim_template.xlsx")
            logo_path = self._create_logo(temp_root / "Logo-rem.png")
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.xlsx_boletim.get_template_path",
                side_effect=self._template_side_effect(template_path, logo_path),
            ), patch(
                "exports.services.xlsx_boletim.get_exports_dir", return_value=exports_dir
            ):
                export_record, output_path = generate_xlsx_boletim(
                    period.id,
                    detail_mode=DETAIL_MODE_CONSOLIDATED,
                )

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertTrue(output_path.name.endswith("_consolidado.xlsx"))
            wb = load_workbook(output_path)
            sheet = wb[wb.sheetnames[0]]
            all_values = [
                cell
                for row in sheet.iter_rows(values_only=True)
                for cell in row
                if cell not in (None, "")
            ]
            self.assertNotIn("Local", all_values)
            self.assertNotIn("banheiro suíte 2 - 202", all_values)

            # EAP de Itens Contratados e Itens com Excedente continuam alinhados na coluna B
            contracted_eap_cols = []
            for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, values_only=True):
                if "9.1" in row:
                    contracted_eap_cols.append(row.index("9.1"))
            self.assertEqual(len(contracted_eap_cols), 2)
            self.assertEqual(contracted_eap_cols[0], contracted_eap_cols[1])


class SiengeExportServiceTests(TestCase):
    def setUp(self):
        self.client_obj = Client.objects.create(
            name="Cliente Sienge",
            document="12.345.678/0001-99",
            email="cliente@example.com",
            phone="(88) 99999-0000",
        )
        self.project = Project.objects.create(
            name="Projeto Sienge",
            client=self.client_obj,
            address="Rua das Flores, 123",
        )
        self.unit = Unit.objects.create(code="M2_SIENGE", name="Metro quadrado")

    def _create_period(self, number: int, ref_month: date) -> MeasurementPeriod:
        return MeasurementPeriod.objects.create(
            project=self.project,
            number=number,
            ref_month=ref_month,
            start_date=ref_month,
            end_date=ref_month.replace(day=28),
        )

    def _create_sienge_template(self, path: Path, *, capacity: int = 4) -> Path:
        workbook = Workbook()
        workbook.remove(workbook.active)

        institutional = workbook.create_sheet("Cadastro Institucional")
        institutional["D6"] = "Modelo"
        institutional["D9"] = "Modelo"

        stages = workbook.create_sheet("Etapas")
        stages["A5"] = "Etapa"
        stages["B5"] = "Descrição"
        for row in range(6, 6 + capacity):
            stages.cell(row=row, column=1).value = f"S{row}"
            stages.cell(row=row, column=2).value = f"Etapa {row}"

        contract = workbook.create_sheet("Itens de Contrato")
        headers = [
            "Etapa",
            "Item",
            "Descrição",
            "Unidade",
            "Quantidade",
            "Valor Unitário Material",
            "Valor Unitário Mão de Obra",
            "Valor Total Material",
            "Valor Total Mão de obra",
            "Valor Total (Com BDI e Leis Sociais)",
        ]
        for index, header in enumerate(headers, start=1):
            contract.cell(row=5, column=index).value = header
        for row in range(6, 6 + capacity):
            contract.cell(row=row, column=1).value = f"S{row}"
            contract.cell(row=row, column=2).value = f"SAMPLE-{row}"
            contract.cell(row=row, column=3).value = f"Item {row}"

        consolidated_items = workbook.create_sheet("Medição Consolidada (Itens de C")
        item_headers = [
            "Etapa",
            "Item",
            "Descrição",
            "Quantidade Contratada",
            "Valor Contratado",
            "Saldo Total à Medir",
            "Quantidade Executada",
            "% Executado",
            "Valor Executado",
        ]
        for index, header in enumerate(item_headers, start=1):
            consolidated_items.cell(row=5, column=index).value = header
        for row in range(6, 6 + capacity):
            consolidated_items.cell(row=row, column=2).value = f"SAMPLE-{row}"

        consolidated_stages = workbook.create_sheet("Medição Consolidada (Etapas)")
        stage_headers = [
            "Código",
            "Etapa",
            "Quantidade Contratada",
            "Valor Contratado",
            "Saldo",
            "Quantidade Executada",
            "%",
            "Valor Executado",
        ]
        for index, header in enumerate(stage_headers, start=1):
            consolidated_stages.cell(row=5, column=index).value = header
        for row in range(6, 6 + capacity):
            consolidated_stages.cell(row=row, column=2).value = f"Etapa {row}"

        for number in range(1, 13):
            sheet = workbook.create_sheet(f"Medição {number:02d}")
            sheet["H2"] = "Medição Nº"
            sheet["I2"] = "Período"
            for index, header in enumerate(item_headers, start=1):
                sheet.cell(row=5, column=index).value = header
            for row in range(6, 6 + capacity):
                sheet.cell(row=row, column=2).value = f"SAMPLE-{row}"

        extras = workbook.create_sheet("EXTRAS (Lançamentos)")
        extra_headers = [
            "Medição Nº",
            "Referência (MM/AAAA)",
            "Período Início",
            "Período Fim",
            "Etapa",
            "Descrição",
            "Unidade",
            "Quantidade",
            "PU Material",
            "PU MDO",
            "Total (MAT+MDO)",
            "Justificativa/Obs",
        ]
        for index, header in enumerate(extra_headers, start=1):
            extras.cell(row=1, column=index).value = header

        workbook.save(path)
        return path

    def _template_side_effect(self, template_path: Path):
        def _resolver(template_name: str) -> Path:
            if template_name == "sienge_template.xlsx":
                return template_path
            raise FileNotFoundError(template_name)

        return _resolver

    def test_get_measurement_sheet_name_uses_zero_padded_number(self):
        self.assertEqual(get_measurement_sheet_name(1), "Medição 01")
        self.assertEqual(get_measurement_sheet_name(9), "Medição 09")
        self.assertEqual(get_measurement_sheet_name(10), "Medição 10")

    def test_generate_sienge_snapshot_with_contracted_extra_and_excess(self):
        ProjectStage.objects.create(
            project=self.project,
            code="1.1",
            name="Infraestrutura elétrica",
        )
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.1",
            description="Alvenaria",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        period = self._create_period(1, date(2026, 4, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("12"),
            excess_justification="Ajuste de campo",
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.EXTRA,
            extra_description="Servico extra",
            extra_unit=self.unit,
            qty_period=Decimal("3"),
            extra_pu_material=Decimal("2"),
            extra_pu_labor=Decimal("1"),
            justification="Complemento aprovado",
        )

        with tempfile.TemporaryDirectory(prefix="sienge-snapshot-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertEqual(export_record.export_type, ExportType.SIENGE_SNAPSHOT)
            self.assertIsNotNone(output_path)

            workbook = load_workbook(output_path)
            stages_sheet = workbook["Etapas"]
            self.assertEqual(stages_sheet["A6"].value, "1.1")
            self.assertEqual(stages_sheet["B6"].value, "Infraestrutura elétrica")
            self.assertEqual(workbook["Itens de Contrato"]["A6"].value, "Infraestrutura elétrica")
            measurement_sheet = workbook["Medição 01"]
            self.assertEqual(measurement_sheet["A6"].value, "Infraestrutura elétrica")
            self.assertEqual(Decimal(str(measurement_sheet["G6"].value)), Decimal("10.000"))
            self.assertEqual(Decimal(str(measurement_sheet["I6"].value)), Decimal("150.00"))

            extras_sheet = workbook["EXTRAS (Lançamentos)"]
            self.assertEqual(extras_sheet["E2"].value, "EXTRA")
            self.assertEqual(extras_sheet["F2"].value, "Servico extra")
            self.assertEqual(extras_sheet["E3"].value, "1.1")
            self.assertIn("1.1.1 - Alvenaria", extras_sheet["F3"].value)
            self.assertEqual(export_record.summary_json["items_filled_count"], 1)
            self.assertEqual(export_record.summary_json["extras_filled_count"], 1)
            self.assertEqual(export_record.summary_json["excess_filled_count"], 1)
            self.assertEqual(export_record.summary_json["missing_stage_count"], 0)

    def test_generate_sienge_snapshot_uses_project_stage_for_multiple_items_with_same_prefix(self):
        ProjectStage.objects.create(
            project=self.project,
            code="1.1",
            name="Infraestrutura elétrica",
        )
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.14",
            description="Quadro eletrico",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("4"),
            pu_labor=Decimal("6"),
        )
        BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.15",
            description="Circuito eletrico",
            unit=self.unit,
            qty_contracted=Decimal("5"),
            pu_material=Decimal("3"),
            pu_labor=Decimal("2"),
        )
        period = self._create_period(1, date(2026, 4, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("4"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-stage-snapshot-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            self.assertEqual(workbook["Etapas"]["A6"].value, "1.1")
            self.assertEqual(workbook["Etapas"]["B6"].value, "Infraestrutura elétrica")
            self.assertIsNone(workbook["Etapas"]["A7"].value)
            self.assertEqual(workbook["Itens de Contrato"]["A6"].value, "Infraestrutura elétrica")
            self.assertEqual(workbook["Itens de Contrato"]["A7"].value, "Infraestrutura elétrica")
            self.assertEqual(workbook["Medição 01"]["A6"].value, "Infraestrutura elétrica")
            self.assertEqual(workbook["Medição Consolidada (Itens de C"]["A6"].value, "Infraestrutura elétrica")
            self.assertEqual(workbook["Medição Consolidada (Etapas)"]["A6"].value, "1.1")
            self.assertEqual(workbook["Medição Consolidada (Etapas)"]["B6"].value, "Infraestrutura elétrica")
            self.assertEqual(export_record.summary_json["missing_stage_count"], 0)
            self.assertEqual(export_record.summary_json["missing_stage_prefixes"], [])

    def test_generate_sienge_snapshot_uses_prefix_fallback_and_logs_missing_stage(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.3",
            description="Item sem etapa cadastrada",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("2"),
            pu_labor=Decimal("3"),
        )
        period = self._create_period(1, date(2026, 4, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("4"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-stage-fallback-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            self.assertEqual(workbook["Etapas"]["A6"].value, "2")
            self.assertEqual(workbook["Etapas"]["B6"].value, "2")
            self.assertEqual(workbook["Itens de Contrato"]["A6"].value, "2")
            self.assertEqual(workbook["Medição 01"]["A6"].value, "2")
            self.assertEqual(export_record.summary_json["missing_stage_count"], 1)
            self.assertEqual(export_record.summary_json["missing_stage_prefixes"], ["2"])
            self.assertEqual(
                export_record.summary_json["items_with_missing_stage"],
                [
                    {
                        "eap_code": "2.3",
                        "stage_prefix": "2",
                        "description": "Item sem etapa cadastrada",
                    }
                ],
            )
            self.assertIn("Etapas ausentes: 2", export_record.error_message)

    def test_generate_sienge_snapshot_writes_real_template_individual_sheet(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.1",
            description="Item template real",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("2"),
            pu_labor=Decimal("3"),
        )
        period = self._create_period(1, date(2026, 4, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("4"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-real-template-") as tmp_dir:
            temp_root = Path(tmp_dir)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            measurement_sheet = workbook["Medição 01"]
            self.assertEqual(measurement_sheet["B6"].value, "1.1.1")
            self.assertEqual(Decimal(str(measurement_sheet["G6"].value)), Decimal("4.000"))
            self.assertEqual(Decimal(str(measurement_sheet["I6"].value)), Decimal("20.00"))

    def test_generate_sienge_snapshot_individual_sheet_shows_only_applied_items(self):
        BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.1",
            description="Item sem aplicacao",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("2"),
            pu_labor=Decimal("3"),
        )
        applied_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1.2",
            description="Item aplicado",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("4"),
            pu_labor=Decimal("6"),
        )
        period = self._create_period(1, date(2026, 4, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=applied_item,
            qty_period=Decimal("5"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-only-applied-items-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            contract_sheet = workbook["Itens de Contrato"]
            measurement_sheet = workbook["Medição 01"]
            self.assertEqual(contract_sheet["B6"].value, "1.1.1")
            self.assertEqual(contract_sheet["B7"].value, "1.1.2")
            self.assertEqual(measurement_sheet["B6"].value, "1.1.2")
            self.assertEqual(Decimal(str(measurement_sheet["G6"].value)), Decimal("5.000"))
            self.assertIsNone(measurement_sheet["B7"].value)
            self.assertEqual(export_record.summary_json["periods"][0]["measurement_cells_written"], ["G6"])

    def test_generate_sienge_master_with_two_measurements(self):
        ProjectStage.objects.create(
            project=self.project,
            code="2.1",
            name="Cabeamento",
        )
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.1.1",
            description="Piso",
            unit=self.unit,
            qty_contracted=Decimal("20"),
            pu_material=Decimal("7"),
            pu_labor=Decimal("3"),
        )
        period1 = self._create_period(1, date(2026, 1, 1))
        period2 = self._create_period(2, date(2026, 2, 1))
        MeasurementLine.objects.create(
            period=period1,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("4"),
        )
        MeasurementLine.objects.create(
            period=period2,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("3"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-master-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_master(self.project.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertEqual(export_record.export_type, ExportType.SIENGE_MASTER)
            self.assertIsNotNone(output_path)

            workbook = load_workbook(output_path)
            self.assertEqual(workbook["Etapas"]["A6"].value, "2.1")
            self.assertEqual(workbook["Etapas"]["B6"].value, "Cabeamento")
            self.assertEqual(workbook["Medição 01"]["A6"].value, "Cabeamento")
            self.assertEqual(workbook["Medição 02"]["A6"].value, "Cabeamento")
            self.assertEqual(Decimal(str(workbook["Medição 01"]["G6"].value)), Decimal("4.000"))
            self.assertEqual(Decimal(str(workbook["Medição 02"]["G6"].value)), Decimal("3.000"))
            self.assertEqual(workbook["Medição Consolidada (Etapas)"]["B6"].value, "Cabeamento")
            self.assertEqual(workbook["Medição Consolidada (Itens de C"]["A6"].value, "Cabeamento")
            self.assertEqual(
                Decimal(str(workbook["Medição Consolidada (Itens de C"]["G6"].value)),
                Decimal("7.000"),
            )
            self.assertEqual(export_record.summary_json["missing_stage_count"], 0)

    def test_generate_sienge_master_writes_each_period_to_its_individual_sheet(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.1.2",
            description="Forro",
            unit=self.unit,
            qty_contracted=Decimal("20"),
            pu_material=Decimal("5"),
            pu_labor=Decimal("5"),
        )
        period1 = self._create_period(1, date(2026, 1, 1))
        period2 = self._create_period(2, date(2026, 2, 1))
        MeasurementLine.objects.create(
            period=period1,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("6"),
        )
        MeasurementLine.objects.create(
            period=period2,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("8"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-master-individual-sheets-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_master(self.project.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            self.assertEqual(Decimal(str(workbook["Medição 01"]["G6"].value)), Decimal("6.000"))
            self.assertEqual(Decimal(str(workbook["Medição 01"]["I6"].value)), Decimal("60.00"))
            self.assertEqual(Decimal(str(workbook["Medição 02"]["G6"].value)), Decimal("8.000"))
            self.assertEqual(Decimal(str(workbook["Medição 02"]["I6"].value)), Decimal("80.00"))
            self.assertEqual(export_record.summary_json["periods"][0]["sheet_name_used"], "Medição 01")
            self.assertEqual(export_record.summary_json["periods"][1]["sheet_name_used"], "Medição 02")

    def test_generate_sienge_master_reuses_existing_file(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.2.1",
            description="Revestimento",
            unit=self.unit,
            qty_contracted=Decimal("20"),
            pu_material=Decimal("6"),
            pu_labor=Decimal("4"),
        )
        period1 = self._create_period(1, date(2026, 1, 1))
        MeasurementLine.objects.create(
            period=period1,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("4"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-master-reuse-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                first_export_record, first_output_path = generate_sienge_master(self.project.id)

                workbook = load_workbook(first_output_path)
                manual_sheet = workbook.create_sheet("Ajustes Manuais")
                manual_sheet["A1"] = "preservar"
                workbook.save(first_output_path)

                period2 = self._create_period(2, date(2026, 2, 1))
                MeasurementLine.objects.create(
                    period=period2,
                    line_kind=MeasurementLineKind.CONTRACTED,
                    item=item,
                    qty_period=Decimal("3"),
                )
                second_export_record, second_output_path = generate_sienge_master(self.project.id)

            self.assertEqual(first_export_record.status, ExportStatus.OK)
            self.assertEqual(second_export_record.status, ExportStatus.OK)
            self.assertEqual(first_output_path, second_output_path)

            workbook = load_workbook(second_output_path)
            self.assertIn("Ajustes Manuais", workbook.sheetnames)
            self.assertEqual(workbook["Ajustes Manuais"]["A1"].value, "preservar")
            self.assertEqual(Decimal(str(workbook["Medição 02"]["G6"].value)), Decimal("3.000"))

    def test_generate_sienge_snapshot_clones_measurement_sheet_above_12(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="3.1.1",
            description="Cobertura",
            unit=self.unit,
            qty_contracted=Decimal("5"),
            pu_material=Decimal("8"),
            pu_labor=Decimal("2"),
        )
        period = self._create_period(13, date(2026, 3, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("2"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-clone-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            self.assertIn("Medição 13", workbook.sheetnames)
            self.assertEqual(workbook["Medição 13"]["H3"].value, 13)

    def test_generate_sienge_snapshot_clones_missing_individual_sheet_and_fills_it(self):
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="3.2.1",
            description="Pintura",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("3"),
            pu_labor=Decimal("2"),
        )
        period = self._create_period(2, date(2026, 3, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("4"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-missing-individual-sheet-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=4)
            workbook = load_workbook(template_path)
            del workbook["Medição 02"]
            workbook.save(template_path)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            workbook = load_workbook(output_path)
            self.assertIn("Medição 02", workbook.sheetnames)
            self.assertEqual(workbook["Medição 02"]["H3"].value, 2)
            self.assertEqual(Decimal(str(workbook["Medição 02"]["G6"].value)), Decimal("4.000"))
            self.assertEqual(Decimal(str(workbook["Medição 02"]["I6"].value)), Decimal("20.00"))

    def test_generate_sienge_snapshot_logs_missing_eap_without_breaking(self):
        item_found = BudgetItem.objects.create(
            project=self.project,
            eap_code="4.1.1",
            description="Item encontrado",
            unit=self.unit,
            qty_contracted=Decimal("5"),
            pu_material=Decimal("4"),
            pu_labor=Decimal("1"),
        )
        item_missing = BudgetItem.objects.create(
            project=self.project,
            eap_code="4.1.2",
            description="Item sem linha",
            unit=self.unit,
            qty_contracted=Decimal("5"),
            pu_material=Decimal("4"),
            pu_labor=Decimal("1"),
        )
        period = self._create_period(1, date(2026, 5, 1))
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item_found,
            qty_period=Decimal("1"),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item_missing,
            qty_period=Decimal("2"),
        )

        with tempfile.TemporaryDirectory(prefix="sienge-missing-eap-") as tmp_dir:
            temp_root = Path(tmp_dir)
            template_path = self._create_sienge_template(temp_root / "sienge_template.xlsx", capacity=1)
            exports_dir = temp_root / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)

            with patch(
                "exports.services.sienge_export.get_template_path",
                side_effect=self._template_side_effect(template_path),
            ), patch(
                "exports.services.sienge_export.get_exports_dir",
                return_value=exports_dir,
            ):
                export_record, output_path = generate_sienge_snapshot(period.id)

        self.assertEqual(export_record.status, ExportStatus.OK)
        self.assertIsNotNone(output_path)
        self.assertEqual(export_record.summary_json["missing_eap_count"], 1)
        self.assertEqual(export_record.summary_json["missing_eap_list"], ["4.1.2"])
        self.assertIn("EAPs ausentes", export_record.error_message)
