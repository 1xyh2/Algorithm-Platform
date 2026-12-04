from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from app.core.clock import normalize_optional_utc_naive, normalize_utc_naive
from app.modules.orgs.receipts import escape_csv_cell


class AssignmentStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class AssignmentTargetType(StrEnum):
    CLASS = "class"
    STUDENT = "student"


class AssignmentCellStatus(StrEnum):
    NOT_STARTED = "not_started"
    ATTEMPTED = "attempted"
    PRE_ASSIGNED_AC = "pre_assigned_ac"
    ON_TIME_AC = "on_time_ac"
    LATE_AC = "late_ac"


class UserProblemStatusLike(Protocol):
    status: str
    first_ac_at: dt.datetime | None


@dataclass(frozen=True)
class ProblemStatusSnapshot:
    status: str
    first_ac_at: dt.datetime | None
    attempt_count: int = 0


@dataclass(frozen=True)
class AssignmentProgressSummary:
    total_problems: int
    pre_assigned_count: int
    on_time_count: int
    completed_on_time: int
    completed_late: int
    completed_total: int
    completion_rate: float


@dataclass(frozen=True)
class CsvAssignmentProblemColumn:
    problem_id: int
    problem_code: str
    title: str


@dataclass(frozen=True)
class CsvAssignmentCellData:
    status: AssignmentCellStatus
    first_ac_at: dt.datetime | None


@dataclass(frozen=True)
class CsvAssignmentStudentRow:
    username: str
    display_name: str
    class_names: tuple[str, ...]
    cells_by_problem: Mapping[int, CsvAssignmentCellData]
    completed_on_time: int
    completed_late: int
    completion_rate: float


def derive_assignment_cell_status(
    status_row: UserProblemStatusLike | None,
    *,
    published_at: dt.datetime | None,
    due_at: dt.datetime | None,
    hard_deadline: bool,
) -> AssignmentCellStatus:
    if status_row is None:
        return AssignmentCellStatus.NOT_STARTED
    if status_row.status != "ac" or status_row.first_ac_at is None:
        return AssignmentCellStatus.ATTEMPTED

    first_ac = normalize_utc_naive(status_row.first_ac_at)
    pub = normalize_optional_utc_naive(published_at)
    due = normalize_optional_utc_naive(due_at)

    if pub is None:
        return AssignmentCellStatus.PRE_ASSIGNED_AC
    if first_ac < pub:
        return AssignmentCellStatus.PRE_ASSIGNED_AC
    if due is None or first_ac <= due:
        return AssignmentCellStatus.ON_TIME_AC
    if hard_deadline:
        return AssignmentCellStatus.ATTEMPTED
    return AssignmentCellStatus.LATE_AC


def compute_assignment_progress(
    cell_statuses: Sequence[AssignmentCellStatus],
) -> AssignmentProgressSummary:
    total_problems = len(cell_statuses)
    pre_assigned_count = sum(1 for st in cell_statuses if st == AssignmentCellStatus.PRE_ASSIGNED_AC)
    on_time_count = sum(1 for st in cell_statuses if st == AssignmentCellStatus.ON_TIME_AC)
    completed_on_time = pre_assigned_count + on_time_count
    completed_late = sum(1 for st in cell_statuses if st == AssignmentCellStatus.LATE_AC)
    completed_total = completed_on_time + completed_late
    completion_rate = round(completed_total / total_problems, 4) if total_problems > 0 else 0.0
    return AssignmentProgressSummary(
        total_problems=total_problems,
        pre_assigned_count=pre_assigned_count,
        on_time_count=on_time_count,
        completed_on_time=completed_on_time,
        completed_late=completed_late,
        completed_total=completed_total,
        completion_rate=completion_rate,
    )


def format_utc_iso(value: dt.datetime | None) -> str:
    if value is None:
        return ""
    naive = normalize_utc_naive(value)
    return naive.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def format_completion_rate_csv(rate: float) -> str:
    return f"{rate * 100:.1f}%"


def iter_assignment_matrix_csv(
    problems: Sequence[CsvAssignmentProblemColumn],
    rows: Sequence[CsvAssignmentStudentRow],
) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)

    def _flush_row(values: Sequence[object]) -> str:
        writer.writerow(values)
        line = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return line

    header: list[object] = ["username", "display_name", "class_names"]
    for prob in problems:
        header.append(escape_csv_cell(f"{prob.problem_code}_status"))
        header.append(escape_csv_cell(f"{prob.problem_code}_first_ac_at"))
    header.extend(["completed_on_time", "completed_late", "completion_rate"])

    yield "\ufeff" + _flush_row(header)

    for row in rows:
        class_names_joined = "; ".join(row.class_names)
        cells: list[object] = [
            escape_csv_cell(row.username),
            escape_csv_cell(row.display_name),
            escape_csv_cell(class_names_joined),
        ]
        for prob in problems:
            cell = row.cells_by_problem.get(prob.problem_id)
            if cell is None:
                cells.append(AssignmentCellStatus.NOT_STARTED.value)
                cells.append("")
            else:
                cells.append(cell.status.value)
                cells.append(format_utc_iso(cell.first_ac_at))
        cells.extend(
            [
                row.completed_on_time,
                row.completed_late,
                format_completion_rate_csv(row.completion_rate),
            ]
        )
        yield _flush_row(cells)
