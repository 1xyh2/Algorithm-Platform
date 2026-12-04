from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field, field_validator

from app.modules.assignments.domain import AssignmentCellStatus, AssignmentStatus
from app.modules.problems.schemas import ProblemDifficulty, ProblemStatus, ProblemVisibility
from app.modules.submissions.schemas import SubmissionDetailResponse


class AssignmentCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    due_at: dt.datetime | None = None
    hard_deadline: bool = False
    problem_ids: list[int] | None = None
    class_ids: list[int] | None = None
    student_ids: list[int] | None = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Assignment title must not be blank")
        return cleaned

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AssignmentUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    due_at: dt.datetime | None = None
    hard_deadline: bool | None = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Assignment title must not be blank")
        return cleaned

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AssignmentProblemsPutRequest(BaseModel):
    problem_ids: list[int] = Field(default_factory=list, max_length=200)


class AssignmentTargetsPutRequest(BaseModel):
    class_ids: list[int] = Field(default_factory=list, max_length=200)
    student_ids: list[int] = Field(default_factory=list, max_length=500)


class AssignmentProblemItemResponse(BaseModel):
    problem_id: int
    problem_code: str
    title: str
    difficulty: ProblemDifficulty
    status: ProblemStatus
    visibility: ProblemVisibility
    sort_order: int


class AssignmentClassTargetResponse(BaseModel):
    class_id: int
    class_name: str
    status: str


class AssignmentStudentTargetResponse(BaseModel):
    student_id: int
    username: str
    display_name: str
    status: str


class AssignmentTargetsResponse(BaseModel):
    classes: list[AssignmentClassTargetResponse]
    students: list[AssignmentStudentTargetResponse]


class TeachAssignmentSummaryResponse(BaseModel):
    id: int
    org_id: int
    title: str
    description: str | None = None
    created_by: int
    created_by_username: str
    created_by_display_name: str
    status: AssignmentStatus
    published_at: dt.datetime | None = None
    due_at: dt.datetime | None = None
    hard_deadline: bool
    problem_count: int
    target_class_count: int
    target_student_count: int
    target_classes: list[AssignmentClassTargetResponse]
    resolved_student_count: int
    created_at: dt.datetime
    updated_at: dt.datetime


class TeachAssignmentListResponse(BaseModel):
    items: list[TeachAssignmentSummaryResponse]


class TeachAssignmentDetailResponse(TeachAssignmentSummaryResponse):
    problems: list[AssignmentProblemItemResponse]
    targets: AssignmentTargetsResponse


class AssignmentMatrixCellResponse(BaseModel):
    problem_id: int
    problem_code: str
    status: AssignmentCellStatus
    first_ac_at: dt.datetime | None = None
    attempt_count: int = 0


class AssignmentMatrixStudentRowResponse(BaseModel):
    student_id: int
    username: str
    display_name: str
    class_ids: list[int]
    class_names: list[str]
    cells: list[AssignmentMatrixCellResponse]
    pre_assigned_count: int
    on_time_count: int
    completed_on_time: int
    completed_late: int
    completed_total: int
    total_problems: int
    completion_rate: float


class AssignmentMatrixProblemSummaryResponse(BaseModel):
    problem_id: int
    problem_code: str
    title: str
    completed_on_time: int
    completed_late: int
    completed_total: int
    completion_rate: float


class AssignmentMatrixSummaryResponse(BaseModel):
    total_students: int
    total_problems: int
    average_completion_rate: float
    per_problem: list[AssignmentMatrixProblemSummaryResponse]


class AssignmentMatrixHeaderResponse(BaseModel):
    id: int
    org_id: int
    title: str
    description: str | None = None
    status: AssignmentStatus
    published_at: dt.datetime | None = None
    due_at: dt.datetime | None = None
    hard_deadline: bool


class AssignmentMatrixResponse(BaseModel):
    assignment: AssignmentMatrixHeaderResponse
    filter_class_id: int | None = None
    available_classes: list[AssignmentClassTargetResponse]
    problems: list[AssignmentProblemItemResponse]
    rows: list[AssignmentMatrixStudentRowResponse]
    summary: AssignmentMatrixSummaryResponse


class AssignmentCellSubmissionsResponse(BaseModel):
    assignment_id: int
    student_id: int
    username: str
    display_name: str
    problem_id: int
    problem_code: str
    problem_title: str
    cell_status: AssignmentCellStatus
    first_ac_at: dt.datetime | None = None
    attempt_count: int
    items: list[SubmissionDetailResponse]


class StudentAssignmentProgressResponse(BaseModel):
    total_problems: int
    pre_assigned_count: int
    on_time_count: int
    completed_on_time: int
    completed_late: int
    completed_total: int
    completion_rate: float


class StudentAssignmentSummaryResponse(BaseModel):
    id: int
    title: str
    description: str | None = None
    status: AssignmentStatus
    published_at: dt.datetime | None = None
    due_at: dt.datetime | None = None
    hard_deadline: bool
    is_overdue: bool
    progress: StudentAssignmentProgressResponse


class StudentAssignmentListResponse(BaseModel):
    items: list[StudentAssignmentSummaryResponse]


class StudentAssignmentProblemResponse(BaseModel):
    problem_id: int
    problem_code: str
    title: str
    difficulty: ProblemDifficulty
    sort_order: int
    cell_status: AssignmentCellStatus
    first_ac_at: dt.datetime | None = None
    attempt_count: int = 0


class StudentAssignmentDetailResponse(StudentAssignmentSummaryResponse):
    problems: list[StudentAssignmentProblemResponse]
