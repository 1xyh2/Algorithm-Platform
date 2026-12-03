from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.modules.auth.passwords import validate_password_policy
from app.modules.orgs.validators import (
    generate_temporary_password,
    validate_display_name,
    validate_username,
)

MAX_IMPORT_FILE_BYTES = 5 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED_BYTES = 25 * 1024 * 1024
MAX_IMPORT_ROWS = 2000

REQUIRED_IMPORT_COLUMNS = ("username", "display_name")
ALLOWED_IMPORT_COLUMNS = frozenset({"username", "display_name", "initial_password"})


class BulkImportFormatError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class RawImportRow:
    row_number: int
    username: str
    display_name: str
    initial_password: str
    extra_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class ValidatedStudentImportRow:
    row_number: int
    username: str
    display_name: str
    temporary_password: str
    password_generated: bool


@dataclass(frozen=True)
class ImportRowError:
    row_number: int
    username: str | None
    reason: str


@dataclass(frozen=True)
class ImportValidationResult:
    total_rows: int
    valid_rows: list[ValidatedStudentImportRow]
    errors: list[ImportRowError]


def _normalize_cell_value(raw: object) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        if raw.is_integer():
            return str(int(raw))
        return str(raw)
    return str(raw)


def _normalize_header_row(raw_cells: Sequence[str]) -> tuple[dict[str, int], int]:
    trimmed_len = len(raw_cells)
    while trimmed_len > 0 and not raw_cells[trimmed_len - 1].strip():
        trimmed_len -= 1
    header_cells = [cell.strip().lower() for cell in raw_cells[:trimmed_len]]
    if not header_cells:
        raise BulkImportFormatError("INVALID_IMPORT_HEADER", "Import file has an empty header row")

    col_map: dict[str, int] = {}
    for idx, name in enumerate(header_cells):
        if not name:
            raise BulkImportFormatError(
                "INVALID_IMPORT_HEADER",
                f"Header column {idx + 1} must not be blank",
            )
        if name in col_map:
            raise BulkImportFormatError(
                "INVALID_IMPORT_HEADER",
                f"Duplicate header column: {name}",
            )
        if name not in ALLOWED_IMPORT_COLUMNS:
            raise BulkImportFormatError(
                "INVALID_IMPORT_HEADER",
                f"Unsupported header column '{name}'; expected username, display_name, and optional initial_password",
            )
        col_map[name] = idx

    missing = [col for col in REQUIRED_IMPORT_COLUMNS if col not in col_map]
    if missing:
        raise BulkImportFormatError(
            "INVALID_IMPORT_HEADER",
            f"Missing required column(s): {', '.join(missing)}",
        )
    return col_map, trimmed_len


def _extract_rows(numbered_rows: Sequence[tuple[int, list[str]]]) -> list[RawImportRow]:
    header_col_map: dict[str, int] | None = None
    header_width = 0
    extracted: list[RawImportRow] = []

    for row_number, cells in numbered_rows:
        if all(not cell.strip() for cell in cells):
            continue
        if header_col_map is None:
            header_col_map, header_width = _normalize_header_row(cells)
            continue

        if len(extracted) >= MAX_IMPORT_ROWS:
            raise BulkImportFormatError(
                "TOO_MANY_ROWS",
                f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
            )

        def cell_at(column: str) -> str:
            idx = header_col_map.get(column)
            if idx is None or idx >= len(cells):
                return ""
            return cells[idx]

        extra = tuple(cell.strip() for cell in cells[header_width:] if cell.strip())
        extracted.append(
            RawImportRow(
                row_number=row_number,
                username=cell_at("username"),
                display_name=cell_at("display_name"),
                initial_password=cell_at("initial_password"),
                extra_columns=extra,
            )
        )

    if header_col_map is None:
        raise BulkImportFormatError("EMPTY_IMPORT_FILE", "Import file contains no header row")
    return extracted


def _parse_csv_bytes(content: bytes) -> list[RawImportRow]:
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BulkImportFormatError(
            "INVALID_FILE_ENCODING",
            "CSV file must be valid UTF-8",
        ) from exc

    reader = csv.reader(io.StringIO(decoded))
    numbered_rows: list[tuple[int, list[str]]] = []
    try:
        for row in reader:
            numbered_rows.append((reader.line_num, row))
    except csv.Error as exc:
        raise BulkImportFormatError(
            "INVALID_CSV_FILE",
            f"Malformed CSV file: {exc}",
        ) from exc
    return _extract_rows(numbered_rows)


def _parse_xlsx_bytes(content: bytes) -> list[RawImportRow]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            total_uncompressed = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise BulkImportFormatError(
            "INVALID_XLSX_FILE",
            "Uploaded file is not a valid .xlsx workbook",
        ) from exc

    if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
        raise BulkImportFormatError(
            "FILE_TOO_LARGE",
            "Uncompressed .xlsx workbook exceeds maximum allowed size",
        )

    workbook = None
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.active
        if sheet is None:
            raise BulkImportFormatError("EMPTY_IMPORT_FILE", "Workbook has no active worksheet")
        numbered_rows: list[tuple[int, list[str]]] = []
        for idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            numbered_rows.append((idx, [_normalize_cell_value(cell) for cell in row]))
        return _extract_rows(numbered_rows)
    except BulkImportFormatError:
        raise
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise BulkImportFormatError(
            "INVALID_XLSX_FILE",
            "Uploaded file is not a valid .xlsx workbook",
        ) from exc
    finally:
        if workbook is not None:
            workbook.close()


def parse_student_import_file(filename: str, content: bytes) -> list[RawImportRow]:
    if not content:
        raise BulkImportFormatError("EMPTY_IMPORT_FILE", "Uploaded file is empty")
    if len(content) > MAX_IMPORT_FILE_BYTES:
        raise BulkImportFormatError(
            "FILE_TOO_LARGE",
            f"Uploaded file exceeds maximum size of {MAX_IMPORT_FILE_BYTES // (1024 * 1024)} MiB",
        )

    suffix = Path(filename or "").suffix.lower()
    if suffix == ".csv":
        return _parse_csv_bytes(content)
    if suffix == ".xlsx":
        return _parse_xlsx_bytes(content)
    raise BulkImportFormatError(
        "UNSUPPORTED_FILE_FORMAT",
        "Only .csv and .xlsx files are supported for student bulk import",
    )


def validate_student_import_rows(
    rows: Sequence[RawImportRow],
    *,
    password_generator: Callable[[], str] = generate_temporary_password,
) -> ImportValidationResult:
    valid_rows: list[ValidatedStudentImportRow] = []
    errors: list[ImportRowError] = []
    seen_usernames: set[str] = set()

    for row in rows:
        raw_username = row.username.strip() or None
        if row.extra_columns:
            errors.append(
                ImportRowError(
                    row_number=row.row_number,
                    username=raw_username,
                    reason="Row has unexpected extra columns",
                )
            )
            continue

        try:
            username = validate_username(row.username)
        except ValueError as exc:
            errors.append(
                ImportRowError(
                    row_number=row.row_number,
                    username=raw_username,
                    reason=str(exc),
                )
            )
            continue

        try:
            display_name = validate_display_name(row.display_name)
        except ValueError as exc:
            errors.append(
                ImportRowError(
                    row_number=row.row_number,
                    username=username,
                    reason=str(exc),
                )
            )
            continue

        username_key = username.lower()
        if username_key in seen_usernames:
            errors.append(
                ImportRowError(
                    row_number=row.row_number,
                    username=username,
                    reason="Duplicate username in upload file",
                )
            )
            continue

        if row.initial_password != "":
            try:
                validate_password_policy(row.initial_password)
            except ValueError as exc:
                errors.append(
                    ImportRowError(
                        row_number=row.row_number,
                        username=username,
                        reason=str(exc),
                    )
                )
                continue
            temp_password = row.initial_password
            password_generated = False
        else:
            temp_password = password_generator()
            password_generated = True

        seen_usernames.add(username_key)
        valid_rows.append(
            ValidatedStudentImportRow(
                row_number=row.row_number,
                username=username,
                display_name=display_name,
                temporary_password=temp_password,
                password_generated=password_generated,
            )
        )

    return ImportValidationResult(
        total_rows=len(rows),
        valid_rows=valid_rows,
        errors=errors,
    )
