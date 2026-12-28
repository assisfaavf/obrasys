import csv
import io
import re
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from openpyxl import load_workbook

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 10_000


def _ensure_file_size_limit(file_field) -> None:
    size = getattr(file_field, "size", None)
    if size is not None and size > MAX_IMPORT_BYTES:
        raise ValidationError(
            f"Arquivo excede o limite de {MAX_IMPORT_BYTES // (1024 * 1024)} MB."
        )


def _detect_csv_dialect(text: str) -> csv.Dialect:
    sample = text[:4096]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;")
    except csv.Error:
        first_line = sample.splitlines()[0] if sample.splitlines() else ""
        if ";" in first_line and "," not in first_line:
            class _SemicolonDialect(csv.excel):
                delimiter = ";"
            return _SemicolonDialect
        return csv.get_dialect("excel")


def read_csv_dict_rows(file_field) -> list[dict]:
    _ensure_file_size_limit(file_field)
    file_field.open("rb")
    try:
        raw = file_field.read(MAX_IMPORT_BYTES + 1)
    finally:
        file_field.close()

    if len(raw) > MAX_IMPORT_BYTES:
        raise ValidationError(
            f"Arquivo excede o limite de {MAX_IMPORT_BYTES // (1024 * 1024)} MB."
        )

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")

    dialect = _detect_csv_dialect(text)
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    rows: list[dict] = []
    for row in reader:
        if len(rows) >= MAX_IMPORT_ROWS:
            raise ValidationError(f"Planilha excede o limite de {MAX_IMPORT_ROWS} linhas.")
        rows.append(row)
    return rows


def read_xlsx_dict_rows(file_field) -> list[dict]:
    _ensure_file_size_limit(file_field)
    file_field.open("rb")
    workbook = None
    try:
        workbook = load_workbook(file_field, read_only=True, data_only=True)
        sheet = workbook.active
        rows_iter = sheet.iter_rows(values_only=True)
        try:
            header_row = next(rows_iter)
        except StopIteration:
            return []
        headers = [str(value or "") for value in header_row]
        dict_rows: list[dict] = []
        for row in rows_iter:
            if len(dict_rows) >= MAX_IMPORT_ROWS:
                raise ValidationError(f"Planilha excede o limite de {MAX_IMPORT_ROWS} linhas.")
            dict_rows.append(
                {headers[index]: row[index] if index < len(row) else "" for index in range(len(headers))}
            )
        return dict_rows
    finally:
        if workbook is not None:
            workbook.close()
        file_field.close()


def parse_spreadsheet_decimal(value, *, places: Decimal = Decimal("0.001")) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None

    text = text.replace(" ", "").replace("\u00a0", "")
    has_comma = "," in text
    has_dot = "." in text

    if has_comma and has_dot:
        if text.rfind(",") > text.rfind("."):
            integer_part, _, fractional_part = text.partition(",")
            if "," in fractional_part or not re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", integer_part):
                return None
            text = f"{integer_part.replace('.', '')}.{fractional_part}"
        else:
            integer_part, _, fractional_part = text.partition(".")
            if "." in fractional_part or not re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", integer_part):
                return None
            text = f"{integer_part.replace(',', '')}.{fractional_part}"
    elif has_comma:
        if text.count(",") > 1:
            if not re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", text):
                return None
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
    elif has_dot:
        if text.count(".") > 1:
            if not re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", text):
                return None
            text = text.replace(".", "")

    if not re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return None

    try:
        return Decimal(text).quantize(places)
    except (InvalidOperation, ValueError):
        return None
