from __future__ import annotations

import csv
import io

import pytest
from openpyxl import Workbook

from app.modules.auth.passwords import validate_password_policy
from app.modules.orgs.bulk_import import (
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
