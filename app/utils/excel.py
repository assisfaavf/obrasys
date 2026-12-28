import os
from pathlib import Path
import tempfile

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def escape_excel_formula(value):
    if not isinstance(value, str) or not value or value == "-":
        return value
    if value[0] in FORMULA_PREFIXES:
        return f"'{value}"
    return value


def atomic_save_workbook(workbook, output_path: Path) -> None:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=output_path.parent,
            prefix=f".{output_path.stem}_",
            suffix=".tmp.xlsx",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
        workbook.save(tmp_path)
        os.replace(tmp_path, output_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            workbook.close()
        except Exception:
            pass
