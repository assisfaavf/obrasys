from decimal import Decimal
import importlib
from io import BytesIO
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook, load_workbook

from utils import paths
from utils.excel import atomic_save_workbook, escape_excel_formula
from utils.spreadsheets import (
    decode_csv_bytes,
    detect_csv_dialect,
    normalize_spreadsheet_header,
    parse_decimal_strict,
    parse_spreadsheet_decimal,
    read_csv_bytes_bounded,
    read_csv_dict_rows,
    read_xlsx_dict_rows,
)


class PathsUtilsTests(SimpleTestCase):
    def test_importing_paths_does_not_create_exports_dir_side_effect(self):
        with patch.object(Path, "mkdir") as mock_mkdir:
            importlib.reload(paths)
            mock_mkdir.assert_not_called()

    def test_get_exports_dir_creates_directory_lazily(self):
        with tempfile.TemporaryDirectory() as tmp:
            custom_exports = Path(tmp) / "nested" / "exports"
            self.assertFalse(custom_exports.exists())
            with patch.object(paths, "EXPORTS_DIR", custom_exports):
                resolved = paths.get_exports_dir()
            self.assertEqual(resolved, custom_exports)
            self.assertTrue(custom_exports.is_dir())

    def test_get_template_path_resolves_valid_file_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "templates"
            root.mkdir()
            valid_file = root / "boletim.xlsx"
            valid_file.write_bytes(b"ok")
            subdir = root / "subdir"
            subdir.mkdir()
            outside = Path(tmp) / "secret.txt"
            outside.write_text("secret", encoding="utf-8")

            with patch.object(paths, "TEMPLATES_DIR", root):
                self.assertEqual(paths.get_template_path("boletim.xlsx"), valid_file.resolve())

                with self.assertRaises(FileNotFoundError):
                    paths.get_template_path("missing.xlsx")

                for bad_name in ("", "   ", "../secret.txt", "subdir/../../secret.txt", str(outside), "."):
                    with self.subTest(bad_name=bad_name):
                        with self.assertRaises(ValueError):
                            paths.get_template_path(bad_name)

                with self.assertRaises(FileNotFoundError):
                    paths.get_template_path("subdir")


class ExcelUtilsTests(SimpleTestCase):
    def test_escape_excel_formula_neutralizes_dangerous_prefixes_only(self):
        self.assertEqual(escape_excel_formula("=SUM(A1:A5)"), "'=SUM(A1:A5)")
        self.assertEqual(escape_excel_formula("+1+2"), "'+1+2")
        self.assertEqual(escape_excel_formula("-100"), "'-100")
        self.assertEqual(escape_excel_formula("@cmd"), "'@cmd")
        self.assertEqual(escape_excel_formula("\t=1"), "'\t=1")
        self.assertEqual(escape_excel_formula("\r=1"), "'\r=1")
        # Preserves standalone dash placeholder, empty strings, normal text, and non-strings
        self.assertEqual(escape_excel_formula("-"), "-")
        self.assertEqual(escape_excel_formula(""), "")
        self.assertEqual(escape_excel_formula("Cabo 2,5mm"), "Cabo 2,5mm")
        self.assertEqual(escape_excel_formula(42), 42)
        self.assertIsNone(escape_excel_formula(None))

    def test_atomic_save_workbook_writes_cleanly_and_cleans_temp_file_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_path = Path(tmp) / "out" / "planilha.xlsx"
            wb = Workbook()
            wb.active["A1"] = "Obrasys OK"
            atomic_save_workbook(wb, output_path)

            self.assertTrue(output_path.is_file())
            reloaded = load_workbook(output_path)
            try:
                self.assertEqual(reloaded.active["A1"].value, "Obrasys OK")
            finally:
                reloaded.close()

            # Simulate save failure -> temp file must be cleaned up and original preserved
            failing_wb = Workbook()
            with patch.object(failing_wb, "save", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    atomic_save_workbook(failing_wb, output_path)
            leftovers = list(output_path.parent.glob("*.tmp.xlsx"))
            self.assertEqual(leftovers, [])
            self.assertTrue(output_path.is_file())


class SpreadsheetsUtilsTests(SimpleTestCase):
    def test_parse_decimal_strict_and_spreadsheet_decimal_handle_br_us_and_3_decimal_places(self):
        self.assertEqual(parse_decimal_strict("1.234,56"), Decimal("1234.56"))
        self.assertEqual(parse_decimal_strict("1,234.56"), Decimal("1234.56"))
        # 3-decimal numbers must NEVER be misread as thousands separators (x1000 bug)
        self.assertEqual(parse_decimal_strict("1.500"), Decimal("1.500"))
        self.assertEqual(parse_decimal_strict("2,250"), Decimal("2.250"))
        self.assertEqual(parse_decimal_strict("", empty_is_zero=True), Decimal("0"))
        with self.assertRaises(ValueError):
            parse_decimal_strict("", empty_is_zero=False)
        with self.assertRaises(ValueError):
            parse_decimal_strict("1.23,45")

        self.assertEqual(parse_spreadsheet_decimal("1.500"), Decimal("1.500"))
        self.assertEqual(parse_spreadsheet_decimal("1.234,5"), Decimal("1234.500"))
        self.assertIsNone(parse_spreadsheet_decimal("abc"))
        self.assertIsNone(parse_spreadsheet_decimal(""))

    def test_decode_detect_and_header_normalization(self):
        self.assertEqual(decode_csv_bytes("código;descrição".encode("utf-8-sig")), "código;descrição")
        self.assertEqual(decode_csv_bytes("descrição".encode("latin-1")), "descrição")
        self.assertEqual(detect_csv_dialect("code;name\n1;A\n").delimiter, ";")
        self.assertEqual(detect_csv_dialect("code;name").delimiter, ";")
        self.assertEqual(normalize_spreadsheet_header("  Descrição / Material (Un.) "), "DESCRICAO MATERIAL UN")

    def test_bounded_csv_and_xlsx_readers_enforce_size_and_row_limits(self):
        with self.assertRaises(ValidationError):
            read_csv_bytes_bounded(b"a" * 20, max_bytes=10)

        csv_upload = SimpleUploadedFile("itens.csv", b"code;qty\nA;1,5\nB;2,0\n", content_type="text/csv")
        rows = read_csv_dict_rows(csv_upload, max_rows=5)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["code"], "A")

        csv_too_many = SimpleUploadedFile("itens.csv", b"code;qty\nA;1\nB;2\nC;3\n", content_type="text/csv")
        with self.assertRaises(ValidationError):
            read_csv_dict_rows(csv_too_many, max_rows=2)

        buf = BytesIO()
        wb = Workbook()
        ws = wb.active
        ws.append(["code", "qty"])
        ws.append(["M1", 10])
        ws.append(["M2", 20])
        wb.save(buf)
        wb.close()
        xlsx_upload = SimpleUploadedFile("itens.xlsx", buf.getvalue())
        xlsx_rows = read_xlsx_dict_rows(xlsx_upload, max_rows=5)
        self.assertEqual(len(xlsx_rows), 2)
        self.assertEqual(xlsx_rows[1]["code"], "M2")

        xlsx_too_many = SimpleUploadedFile("itens.xlsx", buf.getvalue())
        with self.assertRaises(ValidationError):
            read_xlsx_dict_rows(xlsx_too_many, max_rows=1)


class ModularizationCompatibilityTests(SimpleTestCase):
    def test_stock_models_and_billing_views_are_modular_packages_with_compat_exports(self):
        import billing.views as billing_views
        import stock.models as stock_models

        self.assertTrue(hasattr(stock_models, "__path__"))
        self.assertTrue(hasattr(billing_views, "__path__"))
        self.assertEqual(stock_models.Material._meta.app_label, "stock")
        self.assertEqual(stock_models.StockReceipt._meta.app_label, "stock")
        self.assertEqual(stock_models.StockIssue._meta.app_label, "stock")
        self.assertTrue(callable(billing_views.measurement_detail_view))
        self.assertTrue(callable(billing_views.measurement_export_xlsx_view))
        self.assertTrue(callable(billing_views.generate_sienge_master))
