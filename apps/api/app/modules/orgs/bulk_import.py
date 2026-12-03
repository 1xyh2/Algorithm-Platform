from __future__ import annotations

import csv
import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable, Iterator, Sequence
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
MAX_IMPORT_COLUMNS = 16
MAX_XLSX_SCAN_ROWS = MAX_IMPORT_ROWS + 2
MAX_ROW_NON_EMPTY_CELLS = 8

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


def _extract_rows(numbered_rows: Iterable[tuple[int, Sequence[str]]]) -> list[RawImportRow]:
    header_col_map: dict[str, int] | None = None
    header_width = 0
    extracted: list[RawImportRow] = []

    for row_number, cells in numbered_rows:
        trimmed_len = len(cells)
        while trimmed_len > 0 and not cells[trimmed_len - 1].strip():
            trimmed_len -= 1
        if trimmed_len == 0:
            continue
        if trimmed_len > MAX_IMPORT_COLUMNS:
            raise BulkImportFormatError(
                "TOO_MANY_COLUMNS",
                f"Row {row_number} exceeds maximum allowed width of {MAX_IMPORT_COLUMNS} columns",
            )
        if sum(1 for cell in cells[:trimmed_len] if cell.strip()) > MAX_ROW_NON_EMPTY_CELLS:
            raise BulkImportFormatError(
                "TOO_MANY_COLUMNS",
                f"Row {row_number} contains too many populated columns",
            )

        if header_col_map is None:
            header_col_map, header_width = _normalize_header_row(cells[:trimmed_len])
            continue

        if len(extracted) >= MAX_IMPORT_ROWS:
            raise BulkImportFormatError(
                "TOO_MANY_ROWS",
                f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
            )

        def cell_at(column: str) -> str:
            idx = header_col_map.get(column)
            if idx is None or idx >= trimmed_len:
                return ""
            return cells[idx]

        extra = tuple(cell.strip() for cell in cells[header_width:trimmed_len] if cell.strip())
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


def _iter_csv_rows(decoded: str) -> Iterator[tuple[int, list[str]]]:
    reader = csv.reader(io.StringIO(decoded, newline=""), strict=True)
    for row in reader:
        yield reader.line_num, row


def _parse_csv_bytes(content: bytes) -> list[RawImportRow]:
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BulkImportFormatError(
            "INVALID_FILE_ENCODING",
            "CSV file must be valid UTF-8",
        ) from exc

    try:
        return _extract_rows(_iter_csv_rows(decoded))
    except csv.Error as exc:
        raise BulkImportFormatError(
            "INVALID_CSV_FILE",
            f"Malformed CSV file: {exc}",
        ) from exc


_CELL_COL_RE = re.compile(r"^([A-Za-z]+)([0-9]+)$")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _resolve_active_xlsx_sheet_path(archive: zipfile.ZipFile) -> str | None:
    names = set(archive.namelist())
    if "xl/workbook.xml" in names:
        with archive.open("xl/workbook.xml") as wb_stream:
            wb_root = ET.parse(wb_stream).getroot()

        active_tab: int | None = None
        sheet_rids: list[str] = []
        for elem in wb_root.iter():
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag == "workbookView":
                if active_tab is None:
                    raw_tab = elem.attrib.get("activeTab")
                    active_tab = int(raw_tab) if (raw_tab is not None and raw_tab.isdigit()) else 0
            elif tag == "sheet":
                rid = next(
                    (
                        val
                        for key, val in elem.attrib.items()
                        if key.endswith("}id") or key == "r:id"
                    ),
                    None,
                )
                if rid:
                    sheet_rids.append(rid)

        if sheet_rids:
            resolved_tab = active_tab or 0
            target_rid = (
                sheet_rids[resolved_tab]
                if 0 <= resolved_tab < len(sheet_rids)
                else sheet_rids[0]
            )
            if "xl/_rels/workbook.xml.rels" in names:
                with archive.open("xl/_rels/workbook.xml.rels") as rels_stream:
                    rels_root = ET.parse(rels_stream).getroot()
                for rel in rels_root.iter():
                    if rel.tag.rsplit("}", 1)[-1] != "Relationship":
                        continue
                    if rel.attrib.get("Id") != target_rid:
                        continue
                    raw_target = rel.attrib.get("Target", "").strip()
                    if not raw_target:
                        break
                    resolved = (
                        posixpath.normpath(raw_target.lstrip("/"))
                        if raw_target.startswith("/")
                        else posixpath.normpath(posixpath.join("xl", raw_target))
                    )
                    if resolved in names:
                        return resolved
                    break

    if "xl/worksheets/sheet1.xml" in names:
        return "xl/worksheets/sheet1.xml"
    fallback_sheets = sorted(
        name
        for name in names
        if name.startswith("xl/worksheets/") and name.endswith(".xml")
    )
    return fallback_sheets[0] if fallback_sheets else None


def _validate_xlsx_sheet_bounds(archive: zipfile.ZipFile) -> None:
    sheet_name = _resolve_active_xlsx_sheet_path(archive)
    if sheet_name is None:
        return
    row_count = 0
    col_in_row = 0
    parent_stack: list[ET.Element] = []
    with archive.open(sheet_name) as stream:
        for event, elem in ET.iterparse(stream, events=("start", "end")):
            tag = elem.tag.rsplit("}", 1)[-1]
            if event == "start":
                parent_stack.append(elem)
                if tag == "row":
                    row_count += 1
                    col_in_row = 0
                    raw_r = elem.attrib.get("r")
                    if raw_r and raw_r.isdigit() and int(raw_r) > MAX_XLSX_SCAN_ROWS:
                        raise BulkImportFormatError(
                            "TOO_MANY_ROWS",
                            f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
                        )
                    if row_count > MAX_XLSX_SCAN_ROWS:
                        raise BulkImportFormatError(
                            "TOO_MANY_ROWS",
                            f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
                        )
                elif tag == "c":
                    col_in_row += 1
                    raw_ref = elem.attrib.get("r", "")
                    match = _CELL_COL_RE.match(raw_ref)
                    if match:
                        col_idx = _col_letters_to_index(match.group(1))
                        row_idx = int(match.group(2))
                        if row_idx > MAX_XLSX_SCAN_ROWS:
                            raise BulkImportFormatError(
                                "TOO_MANY_ROWS",
                                f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
                            )
                        if col_idx > MAX_IMPORT_COLUMNS:
                            raise BulkImportFormatError(
                                "TOO_MANY_COLUMNS",
                                f"Worksheet exceeds maximum allowed width of {MAX_IMPORT_COLUMNS} columns",
                            )
                    elif col_in_row > MAX_IMPORT_COLUMNS:
                        raise BulkImportFormatError(
                            "TOO_MANY_COLUMNS",
                            f"Worksheet exceeds maximum allowed width of {MAX_IMPORT_COLUMNS} columns",
                        )
            else:
                finished = parent_stack.pop()
                finished.clear()
                if parent_stack:
                    parent_stack[-1].remove(finished)


def _parse_xlsx_bytes(content: bytes) -> list[RawImportRow]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            total_uncompressed = sum(info.file_size for info in archive.infolist())
            if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise BulkImportFormatError(
                    "FILE_TOO_LARGE",
                    "Uncompressed .xlsx workbook exceeds maximum allowed size",
                )
            _validate_xlsx_sheet_bounds(archive)
    except BulkImportFormatError:
        raise
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise BulkImportFormatError(
            "INVALID_XLSX_FILE",
            "Uploaded file is not a valid .xlsx workbook",
        ) from exc

    workbook = None
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.active
        if sheet is None:
            raise BulkImportFormatError("EMPTY_IMPORT_FILE", "Workbook has no active worksheet")

        if sheet.max_column is not None and sheet.max_column > MAX_IMPORT_COLUMNS:
            raise BulkImportFormatError(
                "TOO_MANY_COLUMNS",
                f"Worksheet exceeds maximum allowed width of {MAX_IMPORT_COLUMNS} columns",
            )
        if sheet.max_row is not None and sheet.max_row > MAX_XLSX_SCAN_ROWS:
            raise BulkImportFormatError(
                "TOO_MANY_ROWS",
                f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
            )

        rows_seen = 0
        last_row_blank = False

        def _bounded_rows() -> Iterator[tuple[int, list[str]]]:
            nonlocal rows_seen, last_row_blank
            for idx, row in enumerate(
                sheet.iter_rows(
                    min_row=1,
                    values_only=True,
                ),
                start=1,
            ):
                cells = [_normalize_cell_value(cell) for cell in row]
                rows_seen = idx
                last_row_blank = all(not cell.strip() for cell in cells)
                yield idx, cells

        extracted = _extract_rows(_bounded_rows())
        if (
            rows_seen >= MAX_XLSX_SCAN_ROWS
            and last_row_blank
            and (sheet.max_row is None or rows_seen > sheet.max_row)
        ):
            raise BulkImportFormatError(
                "TOO_MANY_ROWS",
                f"Import file exceeds maximum of {MAX_IMPORT_ROWS} student rows",
            )
        return extracted
    except BulkImportFormatError:
        raise
    except (
        InvalidFileException,
        zipfile.BadZipFile,
        ET.ParseError,
        KeyError,
        ValueError,
        OSError,
    ) as exc:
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
