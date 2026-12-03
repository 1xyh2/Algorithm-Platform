from __future__ import annotations

import csv
import io
import re
import time
import zipfile

import pytest
from openpyxl import Workbook

from app.modules.auth.passwords import validate_password_policy
from app.modules.orgs.bulk_import import (
    MAX_IMPORT_ROWS,
    BulkImportFormatError,
    parse_student_import_file,
    validate_student_import_rows,
)
from app.modules.orgs.receipts import (
    CredentialReceiptEntry,
    escape_csv_cell,
    render_credentials_csv,
)
from app.modules.orgs.validators import (
    DEFAULT_ORG_TIMEZONE,
    generate_temporary_password,
    validate_class_name,
    validate_display_name,
    validate_org_name,
    validate_org_slug,
    validate_timezone,
    validate_username,
)


def _build_xlsx(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_iana_timezone_validation() -> None:
    assert validate_timezone(DEFAULT_ORG_TIMEZONE) == "Asia/Shanghai"
    assert validate_timezone("  UTC  ") == "UTC"
    assert validate_timezone("America/New_York") == "America/New_York"

    for invalid in ("", "   ", "Mars/Olympus", "Asia/Not_A_City", "asia/shanghai"):
        with pytest.raises(ValueError):
            validate_timezone(invalid)


def test_org_user_and_class_validators() -> None:
    assert validate_org_name("  Xinghuo OI Academy ") == "Xinghuo OI Academy"
    assert validate_org_slug("  Xinghuo-OI-01 ") == "xinghuo-oi-01"
    assert validate_username("  stu_2026.a-1 ") == "stu_2026.a-1"
    assert validate_display_name("  张同学 Alice ") == "张同学 Alice"
    assert validate_class_name("  NOIP 提高班 A ") == "NOIP 提高班 A"

    for bad_slug in ("", "a", "-bad", "bad-", "bad_slug", "bad slug"):
        with pytest.raises(ValueError):
            validate_org_slug(bad_slug)

    for bad_user in ("", "a", "_lead", "has space", "bad/slash", "bad,comma"):
        with pytest.raises(ValueError):
            validate_username(bad_user)

    for bad_text in ("", "   ", "bad\nline", "x" * 129):
        with pytest.raises(ValueError):
            validate_display_name(bad_text)
        with pytest.raises(ValueError):
            validate_class_name(bad_text)


def test_temporary_password_generation() -> None:
    samples = {generate_temporary_password() for _ in range(30)}
    assert len(samples) == 30
    for pw in samples:
        assert len(pw) == 14
        validate_password_policy(pw)
        assert pw[0].isalpha()
        assert not pw.startswith(("=", "+", "-", "@"))
        assert escape_csv_cell(pw) == pw

    with pytest.raises(ValueError):
        generate_temporary_password(4)


def test_credential_receipt_csv_escaping_and_rfc4180() -> None:
    assert escape_csv_cell("normal") == "normal"
    assert escape_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert escape_csv_cell("+1+1") == "'+1+1"
    assert escape_csv_cell("-2+3") == "'-2+3"
    assert escape_csv_cell("@SUM(A1:A2)") == "'@SUM(A1:A2)"
    assert escape_csv_cell("  =HYPERLINK(\"http://evil\")") == "'  =HYPERLINK(\"http://evil\")"
    assert escape_csv_cell("\t=1+1") == "'\t=1+1"
    assert escape_csv_cell(None) == ""

    csv_text = render_credentials_csv(
        [
            CredentialReceiptEntry(
                username="stu_01",
                display_name='=SUM(1,2), "Quoted"',
                role="student",
                temporary_password="Abcd2345!#xyzQ",
                must_change_password=True,
                org_slug="xinghuo-oi",
                class_name="NOIP, Group A",
            )
        ]
    )
    assert "\r\n" in csv_text
    parsed = list(csv.reader(io.StringIO(csv_text)))
    assert parsed[0] == [
        "username",
        "display_name",
        "role",
        "temporary_password",
        "must_change_password",
        "org_slug",
        "class_name",
    ]
    assert parsed[1] == [
        "stu_01",
        '\'=SUM(1,2), "Quoted"',
        "student",
        "Abcd2345!#xyzQ",
        "true",
        "xinghuo-oi",
        "NOIP, Group A",
    ]


def test_csv_bulk_import_parse_and_row_validation() -> None:
    csv_payload = (
        "\ufeffusername,display_name,initial_password\n"
        "stu_alpha,Alice Zhang,\n"
        "stu_beta,Bob Li,CustomPass#2026\n"
        "\n"
        "STU_ALPHA,Duplicate Case,AnotherPass#2026\n"
        "bad user,Bad Username,\n"
        "stu_empty_name,   ,\n"
        "stu_weak_pw,Weak Pw,123\n"
        "stu_extra,Extra Col,ValidPass#2026,unexpected\n"
    ).encode("utf-8")

    raw_rows = parse_student_import_file("roster.csv", csv_payload)
    assert [r.row_number for r in raw_rows] == [2, 3, 5, 6, 7, 8, 9]

    result = validate_student_import_rows(raw_rows)
    assert result.total_rows == 7
    assert len(result.valid_rows) == 2
    assert result.valid_rows[0].username == "stu_alpha"
    assert result.valid_rows[0].password_generated is True
    validate_password_policy(result.valid_rows[0].temporary_password)

    assert result.valid_rows[1].username == "stu_beta"
    assert result.valid_rows[1].temporary_password == "CustomPass#2026"
    assert result.valid_rows[1].password_generated is False

    errors_by_row = {err.row_number: err for err in result.errors}
    assert set(errors_by_row.keys()) == {5, 6, 7, 8, 9}
    assert "Duplicate" in errors_by_row[5].reason
    assert "Username" in errors_by_row[6].reason
    assert "Display name" in errors_by_row[7].reason
    assert "at least 8" in errors_by_row[8].reason
    assert "extra columns" in errors_by_row[9].reason


def test_xlsx_bulk_import_parse_and_validation() -> None:
    xlsx_bytes = _build_xlsx(
        [
            ["username", "display_name", "initial_password"],
            [20260001, "Chen One", None],
            ["stu_xlsx_2", "Lin Two", "ExcelPass#2026"],
            ["stu_xlsx_2", "Dup Two", None],
            ["stu_xlsx_3", "", None],
        ]
    )

    raw_rows = parse_student_import_file("students.xlsx", xlsx_bytes)
    result = validate_student_import_rows(raw_rows)
    assert result.total_rows == 4
    assert [r.username for r in result.valid_rows] == ["20260001", "stu_xlsx_2"]
    assert result.valid_rows[0].password_generated is True
    assert result.valid_rows[1].temporary_password == "ExcelPass#2026"
    assert [(e.row_number, e.username) for e in result.errors] == [
        (4, "stu_xlsx_2"),
        (5, "stu_xlsx_3"),
    ]


def test_bulk_import_format_errors() -> None:
    with pytest.raises(BulkImportFormatError) as unsupported:
        parse_student_import_file("roster.txt", b"username,display_name\na,b\n")
    assert unsupported.value.code == "UNSUPPORTED_FILE_FORMAT"

    with pytest.raises(BulkImportFormatError) as empty:
        parse_student_import_file("roster.csv", b"")
    assert empty.value.code == "EMPTY_IMPORT_FILE"

    with pytest.raises(BulkImportFormatError) as bad_encoding:
        parse_student_import_file("roster.csv", b"\xff\xfe\x00\x00")
    assert bad_encoding.value.code == "INVALID_FILE_ENCODING"

    with pytest.raises(BulkImportFormatError) as missing_header:
        parse_student_import_file("roster.csv", b"username,wrong_col\nstu_1,Alice\n")
    assert missing_header.value.code == "INVALID_IMPORT_HEADER"

    with pytest.raises(BulkImportFormatError) as corrupt_xlsx:
        parse_student_import_file("broken.xlsx", b"not-a-zip-file")
    assert corrupt_xlsx.value.code == "INVALID_XLSX_FILE"


def _strip_xlsx_dimension(xlsx_bytes: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = re.sub(rb"<dimension[^>]*/>", b"", data)
            zout.writestr(item, data)
    return out.getvalue()


def test_csv_bulk_import_strict_rejects_unclosed_and_malformed_quotes() -> None:
    unclosed_quote = (
        'username,display_name,initial_password\n'
        'stu_ok,Alice Zhang,\n'
        'stu_bad,"Unclosed display name\n'
        'stu_after,Bob Li,\n'
    ).encode("utf-8")
    with pytest.raises(BulkImportFormatError) as exc_info:
        parse_student_import_file("unclosed.csv", unclosed_quote)
    assert exc_info.value.code == "INVALID_CSV_FILE"

    malformed_quote = (
        'username,display_name\n'
        'stu_bad,"Bad"Trailing\n'
    ).encode("utf-8")
    with pytest.raises(BulkImportFormatError) as bad_mid:
        parse_student_import_file("malformed.csv", malformed_quote)
    assert bad_mid.value.code == "INVALID_CSV_FILE"


def test_xlsx_bulk_import_bounded_rows_and_sparse_coordinates() -> None:
    exact_rows: list[list[object]] = [["username", "display_name"]]
    exact_rows.extend([[f"stu_{i}", f"Student {i}"] for i in range(MAX_IMPORT_ROWS)])
    exact_xlsx = _build_xlsx(exact_rows)
    parsed_exact = parse_student_import_file("exact.xlsx", exact_xlsx)
    assert len(parsed_exact) == MAX_IMPORT_ROWS

    too_many_rows: list[list[object]] = [["username", "display_name"]]
    too_many_rows.extend([[f"stu_{i}", f"Student {i}"] for i in range(MAX_IMPORT_ROWS + 1)])
    too_many_xlsx = _build_xlsx(too_many_rows)
    with pytest.raises(BulkImportFormatError) as too_many_exc:
        parse_student_import_file("too_many.xlsx", too_many_xlsx)
    assert too_many_exc.value.code == "TOO_MANY_ROWS"

    too_many_no_dim = _strip_xlsx_dimension(too_many_xlsx)
    with pytest.raises(BulkImportFormatError) as too_many_nodim_exc:
        parse_student_import_file("too_many_nodim.xlsx", too_many_no_dim)
    assert too_many_nodim_exc.value.code == "TOO_MANY_ROWS"

    wb_sparse_row = Workbook()
    ws_row = wb_sparse_row.active
    assert ws_row is not None
    ws_row.append(["username", "display_name"])
    ws_row.append(["stu_1", "Alice"])
    ws_row["A1000000"] = "sparse_far_row"
    buf_row = io.BytesIO()
    wb_sparse_row.save(buf_row)
    sparse_row_bytes = buf_row.getvalue()

    t0 = time.monotonic()
    with pytest.raises(BulkImportFormatError) as sparse_row_exc:
        parse_student_import_file("sparse_row.xlsx", sparse_row_bytes)
    assert sparse_row_exc.value.code == "TOO_MANY_ROWS"
    assert time.monotonic() - t0 < 2.0

    t1 = time.monotonic()
    with pytest.raises(BulkImportFormatError) as sparse_row_nodim_exc:
        parse_student_import_file("sparse_row_nodim.xlsx", _strip_xlsx_dimension(sparse_row_bytes))
    assert sparse_row_nodim_exc.value.code == "TOO_MANY_ROWS"
    assert time.monotonic() - t1 < 2.0

    wb_sparse_col = Workbook()
    ws_col = wb_sparse_col.active
    assert ws_col is not None
    ws_col.append(["username", "display_name"])
    ws_col["XFD1"] = "sparse_far_col"
    buf_col = io.BytesIO()
    wb_sparse_col.save(buf_col)

    t2 = time.monotonic()
    with pytest.raises(BulkImportFormatError) as sparse_col_exc:
        parse_student_import_file("sparse_col.xlsx", buf_col.getvalue())
    assert sparse_col_exc.value.code == "TOO_MANY_COLUMNS"
    assert time.monotonic() - t2 < 2.0

    wide_data_xlsx = _build_xlsx(
        [
            ["username", "display_name"],
            ["stu_wide", "Wide Row", "Pass#2026", "c4", "c5", "c6", "c7", "c8", "c9"],
        ]
    )
    with pytest.raises(BulkImportFormatError) as wide_data_exc:
        parse_student_import_file("wide_data.xlsx", wide_data_xlsx)
    assert wide_data_exc.value.code == "TOO_MANY_COLUMNS"


def test_parse_xlsx_write_only_rejects_2001_rows_and_column_17() -> None:
    wb_rows = Workbook(write_only=True)
    ws_rows = wb_rows.create_sheet()
    ws_rows.append(["username", "display_name"])
    for idx in range(MAX_IMPORT_ROWS + 1):
        ws_rows.append([f"stu_{idx:04d}", f"Student {idx}"])
    buf_rows = io.BytesIO()
    wb_rows.save(buf_rows)
    with pytest.raises(BulkImportFormatError) as row_exc:
        parse_student_import_file("write_only_too_many.xlsx", buf_rows.getvalue())
    assert row_exc.value.code == "TOO_MANY_ROWS"

    wb_cols = Workbook(write_only=True)
    ws_cols = wb_cols.create_sheet()
    ws_cols.append(["username", "display_name"])
    wide_row = ["stu_wide", "Wide Student"] + [""] * 14 + ["col17_secret"]
    ws_cols.append(wide_row)
    buf_cols = io.BytesIO()
    wb_cols.save(buf_cols)
    with pytest.raises(BulkImportFormatError) as col_exc:
        parse_student_import_file("write_only_col17.xlsx", buf_cols.getvalue())
    assert col_exc.value.code == "TOO_MANY_COLUMNS"


def test_parse_xlsx_validates_only_active_worksheet_ignoring_wide_inactive_sheet() -> None:
    wb = Workbook()
    ws_students = wb.active
    assert ws_students is not None
    ws_students.title = "Students"
    ws_students.append(["username", "display_name"])
    ws_students.append(["stu_active_01", "Active Student"])

    ws_summary = wb.create_sheet("Summary")
    ws_summary["Q1"] = "wide_summary_note"

    buf = io.BytesIO()
    wb.save(buf)
    rows = parse_student_import_file("multi_sheet_ok.xlsx", buf.getvalue())
    assert len(rows) == 1
    assert rows[0].username == "stu_active_01"

    # Switching active tab to the wide summary sheet must still be rejected.
    wb.active = 1
    buf_wide_active = io.BytesIO()
    wb.save(buf_wide_active)
    with pytest.raises(BulkImportFormatError) as exc:
        parse_student_import_file("multi_sheet_wide_active.xlsx", buf_wide_active.getvalue())
    assert exc.value.code == "TOO_MANY_COLUMNS"


def test_parse_xlsx_uses_first_workbook_view_and_releases_non_row_xml_nodes() -> None:
    import xml.etree.ElementTree as ET
    import zipfile

    from app.modules.orgs.bulk_import import _resolve_active_xlsx_sheet_path

    wb = Workbook()
    ws_students = wb.active
    assert ws_students is not None
    ws_students.title = "Students"
    ws_students.append(["username", "display_name"])
    ws_students.append(["stu_view0", "First View Student"])
    ws_summary = wb.create_sheet("Summary")
    ws_summary["Q1"] = "wide_summary"
    buf = io.BytesIO()
    wb.save(buf)

    # Inject a second workbookView pointing at activeTab="1" (Summary); openpyxl uses views[0].
    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out_buf, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                xml_text = data.decode("utf-8").replace(
                    "</bookViews>",
                    '<workbookView activeTab="1"/></bookViews>',
                )
                data = xml_text.encode("utf-8")
            zout.writestr(item, data)

    with zipfile.ZipFile(io.BytesIO(out_buf.getvalue()), "r") as zcheck:
        assert _resolve_active_xlsx_sheet_path(zcheck) == "xl/worksheets/sheet1.xml"
    rows = parse_student_import_file("two_views.xlsx", out_buf.getvalue())
    assert len(rows) == 1
    assert rows[0].username == "stu_view0"
