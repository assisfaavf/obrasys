import importlib
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase
from openpyxl import Workbook, load_workbook

from utils import paths
from utils.excel import atomic_save_workbook, escape_excel_formula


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
