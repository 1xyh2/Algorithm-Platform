from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_LEADING_AFTER_SPACE = ("=", "+", "-", "@")


@dataclass(frozen=True)
class CredentialReceiptEntry:
    username: str
    display_name: str
    role: str
    temporary_password: str
    must_change_password: bool = True
    org_slug: str | None = None
    class_name: str | None = None


def escape_csv_cell(value: str | None) -> str:
    if value is None or value == "":
        return ""
    if value.startswith(_FORMULA_PREFIXES) or value.lstrip(" ").startswith(
        _FORMULA_LEADING_AFTER_SPACE
    ):
        return f"'{value}"
    return value


def render_credentials_csv(entries: Sequence[CredentialReceiptEntry]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(
        [
            "username",
            "display_name",
            "role",
            "temporary_password",
            "must_change_password",
            "org_slug",
            "class_name",
        ]
    )
    for entry in entries:
        writer.writerow(
            [
                escape_csv_cell(entry.username),
                escape_csv_cell(entry.display_name),
                escape_csv_cell(entry.role),
                escape_csv_cell(entry.temporary_password),
                "true" if entry.must_change_password else "false",
                escape_csv_cell(entry.org_slug),
                escape_csv_cell(entry.class_name),
            ]
        )
    return buffer.getvalue()
