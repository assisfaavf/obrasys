import csv
import io
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from openpyxl import load_workbook

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 10_000


def ensure_file_size_limit(file_field, *, max_bytes: int = MAX_IMPORT_BYTES) -> None:
    size = getattr(file_field, "size", None)
    if size is not None and size > max_bytes:
        raise ValidationError(f"Arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")


def decode_csv_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def detect_csv_dialect(text: str) -> csv.Dialect:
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


def normalize_spreadsheet_header(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    normalized = normalized.upper().strip()
    normalized = re.sub(r"[^A-Z0-9]+", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized


def read_csv_bytes_bounded(source, *, max_bytes: int = MAX_IMPORT_BYTES) -> bytes:
    if isinstance(source, bytes):
        raw = source
    elif isinstance(source, str):
        raw = source.encode("utf-8")
    else:
        ensure_file_size_limit(source, max_bytes=max_bytes)
        opened_here = False
        if hasattr(source, "open") and getattr(source, "closed", False):
            source.open("rb")
            opened_here = True
        try:
            raw = source.read(max_bytes + 1)
        finally:
            if opened_here:
                source.close()
        if isinstance(raw, str):
            raw = raw.encode("utf-8")

    if len(raw) > max_bytes:
        raise ValidationError(f"Arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")
    return raw


def read_csv_dict_rows(
    file_field,
    *,
    max_bytes: int = MAX_IMPORT_BYTES,
    max_rows: int = MAX_IMPORT_ROWS,
) -> list[dict]:
    ensure_file_size_limit(file_field, max_bytes=max_bytes)
    file_field.open("rb")
    try:
        raw = file_field.read(max_bytes + 1)
    finally:
        file_field.close()

    if len(raw) > max_bytes:
        raise ValidationError(f"Arquivo excede o limite de {max_bytes // (1024 * 1024)} MB.")

    text = decode_csv_bytes(raw)
    dialect = detect_csv_dialect(text)
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    rows: list[dict] = []
    for row in reader:
        if len(rows) >= max_rows:
            raise ValidationError(f"Planilha excede o limite de {max_rows} linhas.")
        rows.append(row)
    return rows


def read_xlsx_dict_rows(
    file_field,
    *,
    max_bytes: int = MAX_IMPORT_BYTES,
    max_rows: int = MAX_IMPORT_ROWS,
) -> list[dict]:
    ensure_file_size_limit(file_field, max_bytes=max_bytes)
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
            if len(dict_rows) >= max_rows:
                raise ValidationError(f"Planilha excede o limite de {max_rows} linhas.")
            dict_rows.append(
                {headers[index]: row[index] if index < len(row) else "" for index in range(len(headers))}
            )
        return dict_rows
    finally:
        if workbook is not None:
            workbook.close()
        file_field.close()


def parse_decimal_strict(raw_value, *, empty_is_zero: bool = False) -> Decimal:
    if raw_value is None:
        if empty_is_zero:
            return Decimal("0")
        raise ValueError("valor vazio")

    value = str(raw_value).strip()
    if value == "":
        if empty_is_zero:
            return Decimal("0")
        raise ValueError("valor vazio")

    value = value.replace(" ", "").replace("\u00a0", "")
    has_comma = "," in value
    has_dot = "." in value

    if has_comma and has_dot:
        if value.rfind(",") > value.rfind("."):
            integer_part, _, fractional_part = value.partition(",")
            if "," in fractional_part or not re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", integer_part):
                raise ValueError(f"valor numerico invalido: {raw_value!r}")
            value = f"{integer_part.replace('.', '')}.{fractional_part}"
        else:
            integer_part, _, fractional_part = value.partition(".")
            if "." in fractional_part or not re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", integer_part):
                raise ValueError(f"valor numerico invalido: {raw_value!r}")
            value = f"{integer_part.replace(',', '')}.{fractional_part}"
    elif has_comma:
        if value.count(",") > 1:
            if not re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", value):
                raise ValueError(f"valor numerico invalido: {raw_value!r}")
            value = value.replace(",", "")
        else:
            value = value.replace(",", ".")
    elif has_dot:
        if value.count(".") > 1:
            if not re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", value):
                raise ValueError(f"valor numerico invalido: {raw_value!r}")
            value = value.replace(".", "")

    if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        raise ValueError(f"valor numerico invalido: {raw_value!r}")

    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"valor numerico invalido: {raw_value!r}") from exc


def parse_spreadsheet_decimal(value, *, places: Decimal = Decimal("0.001")) -> Decimal | None:
    try:
        parsed = parse_decimal_strict(value, empty_is_zero=False)
    except ValueError:
        return None

    try:
        return parsed.quantize(places)
    except (InvalidOperation, ValueError):
        return None
