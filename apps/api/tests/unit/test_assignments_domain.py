from __future__ import annotations

import csv
import datetime as dt
import io
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import (
    TEST_CLOCK_REDIS_KEY,
    get_clock_now,
    normalize_utc_naive,
    parse_utc_iso_timestamp,
)
from app.core.config import Settings
from app.core.db import Base
from app.models import (
    AssignmentTarget,
    Classroom,
    ClassStudent,
    ClassTeacher,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    User,
    UserProblemStatus,
)
from app.models.org_user import utc_now
from app.modules.assignments.domain import (
    AssignmentCellStatus,
    AssignmentStatus,
    CsvAssignmentCellData,
    CsvAssignmentProblemColumn,
    CsvAssignmentStudentRow,
    ProblemStatusSnapshot,
    compute_assignment_progress,
    derive_assignment_cell_status,
    iter_assignment_matrix_csv,
)
from app.modules.assignments.schemas import (
    AssignmentCreateRequest,
    AssignmentUpdateRequest,
)
from app.modules.assignments.service import (
    archive_assignment,
    build_assignment_matrix_csv_stream,
    create_assignment,
    get_assignment_cell_submissions,
    get_assignment_matrix,
    get_student_assignment_detail,
    get_teach_assignment_detail,
    list_student_assignments,
    list_teach_assignments,
    publish_assignment,
    replace_assignment_problems,
    replace_assignment_targets,
    update_assignment,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.governance import seams as governance_seams


class _FakeRedis:
    def __init__(self, initial: dict[str, str | bytes] | None = None) -> None:
        self._store: dict[str, str | bytes] = dict(initial or {})

    def get(self, key: str) -> str | bytes | None:
        return self._store.get(key)


def _make_settings(app_env: str = "test") -> Settings:
    return Settings(
        app_env=app_env,  # type: ignore[arg-type]
        mysql_password=SecretStr("pw"),
        redis_cache_password=SecretStr("pw"),
        redis_mq_password=SecretStr("pw"),
        session_secret_salt=SecretStr("salt"),
        fortune_secret_salt=SecretStr("fortune"),
    )


def _make_sqlite_session_factory() -> sessionmaker[Session]:
    engine = create_engine("sqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _make_auth_ctx(user: User, org: Organization | None) -> AuthContext:
    actor = ActorUser(
        id=user.id,
        org_id=user.org_id,
        org_name=org.name if org is not None else None,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=False,
        avatar_url=None,
        preferred_language=user.preferred_language,
        bio=None,
    )
    acting = (
        ActingOrg(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        )
        if org is not None and user.role == Role.SUPER_ADMIN.value
        else None
    )
    return AuthContext(
        actor_user=actor,
        effective_org_id=org.id if org is not None else user.org_id,
        is_acting_org=acting is not None,
        session_id="test-session",
        acting_org=acting,
    )


def _make_scoped_ctx(user: User, org: Organization) -> OrgScopedAuthContext:
    auth = _make_auth_ctx(user, org)
    return OrgScopedAuthContext(
        auth=auth,
        org=ActingOrg(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        ),
    )


def test_clock_seam_precedence_and_production_guard() -> None:
    aware = dt.datetime(2026, 12, 5, 18, 30, 15, 654987, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    normalized = normalize_utc_naive(aware)
    assert normalized == dt.datetime(2026, 12, 5, 10, 30, 15, 654000)
    assert normalized.tzinfo is None

    assert parse_utc_iso_timestamp("2026-12-05T10:30:15.123Z") == dt.datetime(
        2026, 12, 5, 10, 30, 15, 123000
    )
    assert parse_utc_iso_timestamp("not-a-timestamp") is None

    fixed = dt.datetime(2026, 12, 6, 9, 0, 0)
    redis_override = _FakeRedis({TEST_CLOCK_REDIS_KEY: "2026-12-10T12:00:00Z"})

    assert get_clock_now(clock=lambda: fixed, redis_cache=redis_override, settings=_make_settings("test")) == fixed

    app_state_custom = SimpleNamespace(
        clock=lambda: fixed,
        settings=_make_settings("test"),
        redis_clients=SimpleNamespace(cache=redis_override),
    )
    assert get_clock_now(app_state=app_state_custom) == fixed

    app_state_default = SimpleNamespace(
        clock=utc_now,
        settings=_make_settings("test"),
        redis_clients=SimpleNamespace(cache=redis_override),
    )
    assert get_clock_now(app_state=app_state_default) == dt.datetime(2026, 12, 10, 12, 0, 0)

    worker_ctx_prod = SimpleNamespace(
        clock=None,
        settings=_make_settings("production"),
        redis_clients=SimpleNamespace(cache=redis_override),
    )
    prod_now = get_clock_now(worker_ctx=worker_ctx_prod)
    assert prod_now != dt.datetime(2026, 12, 10, 12, 0, 0)


def test_derive_assignment_cell_status_all_five_states_and_boundaries() -> None:
    published_at = dt.datetime(2026, 12, 5, 10, 0, 0)
    due_at = dt.datetime(2026, 12, 5, 12, 0, 0)

    assert (
        derive_assignment_cell_status(
            None, published_at=published_at, due_at=due_at, hard_deadline=False
        )
        == AssignmentCellStatus.NOT_STARTED
    )

    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="attempted", first_ac_at=None, attempt_count=2),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=False,
        )
        == AssignmentCellStatus.ATTEMPTED
    )

    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=dt.datetime(2026, 12, 5, 9, 59, 59)),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=True,
        )
        == AssignmentCellStatus.PRE_ASSIGNED_AC
    )

    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=published_at),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=True,
        )
        == AssignmentCellStatus.ON_TIME_AC
    )

    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=due_at),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=True,
        )
        == AssignmentCellStatus.ON_TIME_AC
    )

    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=dt.datetime(2026, 12, 9, 0, 0, 0)),
            published_at=published_at,
            due_at=None,
            hard_deadline=True,
        )
        == AssignmentCellStatus.ON_TIME_AC
    )

    after_due = dt.datetime(2026, 12, 5, 12, 0, 1)
    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=after_due),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=False,
        )
        == AssignmentCellStatus.LATE_AC
    )

    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=after_due),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=True,
        )
        == AssignmentCellStatus.ATTEMPTED
    )

    aware_ac = dt.datetime(2026, 12, 5, 19, 30, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    assert (
        derive_assignment_cell_status(
            ProblemStatusSnapshot(status="ac", first_ac_at=aware_ac),
            published_at=published_at,
            due_at=due_at,
            hard_deadline=False,
        )
        == AssignmentCellStatus.ON_TIME_AC
    )


def test_compute_assignment_progress_counts_pre_assigned_as_on_time_credit() -> None:
    empty = compute_assignment_progress([])
    assert empty.total_problems == 0
    assert empty.completion_rate == 0.0

    summary = compute_assignment_progress(
        [
            AssignmentCellStatus.PRE_ASSIGNED_AC,
            AssignmentCellStatus.ON_TIME_AC,
            AssignmentCellStatus.LATE_AC,
            AssignmentCellStatus.ATTEMPTED,
            AssignmentCellStatus.NOT_STARTED,
        ]
    )
    assert summary.total_problems == 5
    assert summary.pre_assigned_count == 1
    assert summary.on_time_count == 1
    assert summary.completed_on_time == 2
    assert summary.completed_late == 1
    assert summary.completed_total == 3
    assert summary.completion_rate == 0.6


def test_iter_assignment_matrix_csv_bom_rfc4180_and_formula_neutralization() -> None:
    cols = [
        CsvAssignmentProblemColumn(problem_id=10, problem_code="P1001", title="A + B"),
        CsvAssignmentProblemColumn(problem_id=11, problem_code="P1002", title="Graphs"),
    ]
    rows = [
        CsvAssignmentStudentRow(
            username="=cmd|'/C calc'!A0",
            display_name="+SUM(1,2), \"Quoted\"",
            class_names=("-Class A", "@Class B"),
            cells_by_problem={
                10: CsvAssignmentCellData(
                    status=AssignmentCellStatus.ON_TIME_AC,
                    first_ac_at=dt.datetime(2026, 12, 5, 11, 0, 0),
                ),
                11: CsvAssignmentCellData(
                    status=AssignmentCellStatus.LATE_AC,
                    first_ac_at=dt.datetime(2026, 12, 5, 13, 0, 0),
                ),
            },
            completed_on_time=1,
            completed_late=1,
            completion_rate=1.0,
        ),
        CsvAssignmentStudentRow(
            username="\tevil",
            display_name="\revil",
            class_names=("Class C",),
            cells_by_problem={},
            completed_on_time=0,
            completed_late=0,
            completion_rate=0.0,
        ),
    ]

    raw_csv = "".join(iter_assignment_matrix_csv(cols, rows))
    assert raw_csv.startswith("\ufeff")
    assert "\r\n" in raw_csv

    parsed = list(csv.reader(io.StringIO(raw_csv.lstrip("\ufeff"))))
    assert parsed[0] == [
        "username",
        "display_name",
        "class_names",
        "P1001_status",
        "P1001_first_ac_at",
        "P1002_status",
        "P1002_first_ac_at",
        "completed_on_time",
        "completed_late",
        "completion_rate",
    ]
    assert parsed[1][0] == "'=cmd|'/C calc'!A0"
    assert parsed[1][1] == "'+SUM(1,2), \"Quoted\""
    assert parsed[1][2] == "'-Class A; @Class B"
    assert parsed[1][3] == "on_time_ac"
    assert parsed[1][4] == "2026-12-05T11:00:00.000Z"
    assert parsed[1][5] == "late_ac"
    assert parsed[1][7:10] == ["1", "1", "100.0%"]

    assert parsed[2][0] == "'\tevil"
    assert parsed[2][1] == "'\revil"
    assert parsed[2][3] == "not_started"
    assert parsed[2][4] == ""
    assert parsed[2][7:10] == ["0", "0", "0.0%"]


def test_assignment_service_rbac_dynamic_roster_seams_and_constraints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory = _make_sqlite_session_factory()
    with session_factory() as db:
        org_a = Organization(name="Org Alpha", slug="org-alpha", timezone="Asia/Shanghai", status="active")
        org_b = Organization(name="Org Beta", slug="org-beta", timezone="Asia/Shanghai", status="active")
        db.add_all([org_a, org_b])
        db.flush()

        org_admin_a = User(
            org_id=org_a.id,
            username="admin_a",
            display_name="Admin A",
            password_hash="h",
            role="org_admin",
            status="active",
        )
        teacher_a1 = User(
            org_id=org_a.id,
            username="teacher_a1",
            display_name="Teacher A1",
            password_hash="h",
            role="teacher",
            status="active",
        )
        teacher_a2 = User(
            org_id=org_a.id,
            username="teacher_a2",
            display_name="Teacher A2",
            password_hash="h",
            role="teacher",
            status="active",
        )
        student_a1 = User(
            org_id=org_a.id,
            username="stu_a1",
            display_name="=Student A1",
            password_hash="h",
            role="student",
            status="active",
        )
        student_a2 = User(
            org_id=org_a.id,
            username="stu_a2",
            display_name="Student A2",
            password_hash="h",
            role="student",
            status="active",
        )
        student_a3 = User(
            org_id=org_a.id,
            username="stu_a3",
            display_name="Student A3",
            password_hash="h",
            role="student",
            status="active",
        )
        teacher_b = User(
            org_id=org_b.id,
            username="teacher_b",
            display_name="Teacher B",
            password_hash="h",
            role="teacher",
            status="active",
        )
        student_b = User(
            org_id=org_b.id,
            username="stu_b1",
            display_name="Student B1",
            password_hash="h",
            role="student",
            status="active",
        )
        db.add_all(
            [
                org_admin_a,
                teacher_a1,
                teacher_a2,
                student_a1,
                student_a2,
                student_a3,
                teacher_b,
                student_b,
            ]
        )
        db.flush()

        cls_a1 = Classroom(org_id=org_a.id, name="Class A1", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name="Class A2", status="active")
        db.add_all([cls_a1, cls_a2])
        db.flush()

        db.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=teacher_a1.id, org_id=org_a.id, is_lead=True),
                ClassTeacher(class_id=cls_a2.id, teacher_id=teacher_a2.id, org_id=org_a.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=student_a1.id, org_id=org_a.id),
            ]
        )

        p_pub = Problem(
            problem_code="P1001",
            visibility="platform_public",
            status="published",
            origin_org_id=org_a.id,
            created_by=teacher_a1.id,
            difficulty="easy",
        )
        p_org = Problem(
            problem_code="P1002",
            visibility="org_only",
            status="published",
            origin_org_id=org_a.id,
            created_by=teacher_a1.id,
            difficulty="medium",
        )
        p_draft = Problem(
            problem_code="P1003",
            visibility="org_only",
            status="draft",
            origin_org_id=org_a.id,
            created_by=teacher_a1.id,
            difficulty="hard",
        )
        p_priv = Problem(
            problem_code="P1004",
            visibility="private",
            status="published",
            origin_org_id=org_a.id,
            created_by=teacher_a1.id,
            difficulty="easy",
        )
        db.add_all([p_pub, p_org, p_draft, p_priv])
        db.flush()
        for prob, title in [
            (p_pub, "Public A+B"),
            (p_org, "Org DP"),
            (p_draft, "Draft Problem"),
            (p_priv, "Private Problem"),
        ]:
            db.add(
                ProblemStatement(
                    problem_id=prob.id,
                    lang="zh",
                    is_original=True,
                    title=title,
                    description_md="desc",
                    input_format_md="in",
                    output_format_md="out",
                    constraints_and_hints_md="c",
                    samples_json=[],
                )
            )
        db.commit()

        t1_ctx = _make_scoped_ctx(teacher_a1, org_a)
        t2_ctx = _make_scoped_ctx(teacher_a2, org_a)
        tb_ctx = _make_scoped_ctx(teacher_b, org_b)
        admin_a_ctx = _make_scoped_ctx(org_admin_a, org_a)

        t0 = dt.datetime(2026, 12, 5, 10, 0, 0)
        due = dt.datetime(2026, 12, 5, 12, 0, 0)

        created = create_assignment(
            db,
            scoped=t1_ctx,
            payload=AssignmentCreateRequest(
                title="Week 1 Practice",
                description="Solve all",
                due_at=due,
                hard_deadline=False,
            ),
            now_utc=t0,
        )
        assert created.status == AssignmentStatus.DRAFT

        with pytest.raises(ApiError) as exc_empty:
            publish_assignment(db, scoped=t1_ctx, assignment_id=created.id, now_utc=t0)
        assert exc_empty.value.status_code == 422
        assert exc_empty.value.code == "ASSIGNMENT_NO_PROBLEMS"

        replace_assignment_problems(
            db,
            scoped=t1_ctx,
            assignment_id=created.id,
            problem_ids=[p_pub.id, p_draft.id],
            now_utc=t0,
        )
        with pytest.raises(ApiError) as exc_draft:
            publish_assignment(db, scoped=t1_ctx, assignment_id=created.id, now_utc=t0)
        assert exc_draft.value.status_code == 422
        assert exc_draft.value.code == "PROBLEM_NOT_PUBLISHED"

        replace_assignment_problems(
            db,
            scoped=t1_ctx,
            assignment_id=created.id,
            problem_ids=[p_priv.id],
            now_utc=t0,
        )
        with pytest.raises(ApiError) as exc_priv:
            publish_assignment(db, scoped=t1_ctx, assignment_id=created.id, now_utc=t0)
        assert exc_priv.value.status_code == 422
        assert exc_priv.value.code == "PROBLEM_NOT_VISIBLE"

        reordered = replace_assignment_problems(
            db,
            scoped=t1_ctx,
            assignment_id=created.id,
            problem_ids=[p_org.id, p_pub.id],
            now_utc=t0,
        )
        assert [p.problem_id for p in reordered.problems] == [p_org.id, p_pub.id]
        assert [p.sort_order for p in reordered.problems] == [0, 1]

        with pytest.raises(ApiError) as exc_no_class:
            publish_assignment(db, scoped=t1_ctx, assignment_id=created.id, now_utc=t0)
        assert exc_no_class.value.status_code == 422
        assert exc_no_class.value.code == "ASSIGNMENT_NO_CLASS_TARGETS"

        with pytest.raises(ApiError) as exc_unassigned_cls:
            replace_assignment_targets(
                db,
                scoped=t1_ctx,
                assignment_id=created.id,
                class_ids=[cls_a2.id],
                student_ids=[],
                now_utc=t0,
            )
        assert exc_unassigned_cls.value.status_code == 403

        targeted = replace_assignment_targets(
            db,
            scoped=t1_ctx,
            assignment_id=created.id,
            class_ids=[cls_a1.id],
            student_ids=[student_a3.id],
            now_utc=t0,
        )
        assert targeted.resolved_student_count == 2

        with pytest.raises(ApiError) as exc_t2:
            get_assignment_matrix(db, scoped=t2_ctx, assignment_id=created.id)
        assert exc_t2.value.status_code == 403

        with pytest.raises(ApiError) as exc_cross_org:
            get_assignment_matrix(db, scoped=tb_ctx, assignment_id=created.id)
        assert exc_cross_org.value.status_code == 404

        published = publish_assignment(db, scoped=t1_ctx, assignment_id=created.id, now_utc=t0)
        assert published.status == AssignmentStatus.PUBLISHED
        assert published.published_at == t0

        with pytest.raises(ApiError) as exc_clear_classes:
            replace_assignment_targets(
                db,
                scoped=t1_ctx,
                assignment_id=created.id,
                class_ids=[],
                student_ids=[student_a3.id],
                now_utc=t0,
            )
        assert exc_clear_classes.value.status_code == 422
        assert exc_clear_classes.value.code == "ASSIGNMENT_NO_CLASS_TARGETS"

        db.add(ClassStudent(class_id=cls_a1.id, student_id=student_a2.id, org_id=org_a.id))
        db.add_all(
            [
                UserProblemStatus(
                    user_id=student_a1.id,
                    problem_id=p_org.id,
                    org_id=org_a.id,
                    status="ac",
                    first_ac_at=t0 - dt.timedelta(hours=1),
                    attempt_count=1,
                ),
                UserProblemStatus(
                    user_id=student_a1.id,
                    problem_id=p_pub.id,
                    org_id=org_a.id,
                    status="ac",
                    first_ac_at=t0 + dt.timedelta(hours=1),
                    attempt_count=2,
                ),
                UserProblemStatus(
                    user_id=student_a2.id,
                    problem_id=p_org.id,
                    org_id=org_a.id,
                    status="ac",
                    first_ac_at=due + dt.timedelta(minutes=5),
                    attempt_count=1,
                ),
                UserProblemStatus(
                    user_id=student_a2.id,
                    problem_id=p_pub.id,
                    org_id=org_a.id,
                    status="attempted",
                    first_ac_at=None,
                    attempt_count=3,
                ),
            ]
        )
        sub_practice = Submission(
            org_id=org_a.id,
            user_id=student_a1.id,
            problem_id=p_pub.id,
            judge_job_id="sub_unit_practice_1",
            context_type="practice",
            language="cpp20",
            bundle_id="b1",
            bundle_version=1,
            status="finished",
            verdict="AC",
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
            created_at=t0 + dt.timedelta(hours=1),
            finished_at=t0 + dt.timedelta(hours=1),
        )
        sub_hidden_contest = Submission(
            org_id=org_a.id,
            user_id=student_a1.id,
            problem_id=p_pub.id,
            judge_job_id="sub_unit_contest_1",
            context_type="contest",
            context_id=777,
            language="cpp20",
            bundle_id="b1",
            bundle_version=1,
            status="finished",
            verdict="AC",
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
            created_at=t0 + dt.timedelta(hours=1, minutes=5),
            finished_at=t0 + dt.timedelta(hours=1, minutes=5),
        )
        db.add_all([sub_practice, sub_hidden_contest])
        db.flush()
        db.add_all(
            [
                SubmissionDetail(submission_id=sub_practice.id, source_code="// practice ac"),
                SubmissionDetail(submission_id=sub_hidden_contest.id, source_code="// hidden contest"),
            ]
        )
        db.commit()

        matrix = get_assignment_matrix(db, scoped=admin_a_ctx, assignment_id=created.id)
        assert [r.username for r in matrix.rows] == ["stu_a1", "stu_a2", "stu_a3"]
        row_a1 = matrix.rows[0]
        assert [c.status for c in row_a1.cells] == [
            AssignmentCellStatus.PRE_ASSIGNED_AC,
            AssignmentCellStatus.ON_TIME_AC,
        ]
        assert row_a1.completed_on_time == 2
        assert row_a1.completed_late == 0

        row_a2 = matrix.rows[1]
        assert [c.status for c in row_a2.cells] == [
            AssignmentCellStatus.LATE_AC,
            AssignmentCellStatus.ATTEMPTED,
        ]
        assert row_a2.completed_late == 1

        row_a3 = matrix.rows[2]
        assert [c.status for c in row_a3.cells] == [
            AssignmentCellStatus.NOT_STARTED,
            AssignmentCellStatus.NOT_STARTED,
        ]

        class_filtered = get_assignment_matrix(
            db, scoped=t1_ctx, assignment_id=created.id, class_id=cls_a1.id
        )
        assert [r.username for r in class_filtered.rows] == ["stu_a1", "stu_a2"]

        update_assignment(
            db,
            scoped=t1_ctx,
            assignment_id=created.id,
            payload=AssignmentUpdateRequest(hard_deadline=True),
            now_utc=t0 + dt.timedelta(minutes=1),
        )
        hard_matrix = get_assignment_matrix(db, scoped=t1_ctx, assignment_id=created.id)
        hard_a2 = next(r for r in hard_matrix.rows if r.username == "stu_a2")
        assert hard_a2.cells[0].status == AssignmentCellStatus.ATTEMPTED
        assert hard_a2.completed_late == 0
        assert hard_a2.completion_rate == 0.0

        monkeypatch.setattr(
            governance_seams,
            "get_hidden_active_contest_ids",
            lambda _db, _org_id, now=None: {777},
        )
        drill = get_assignment_cell_submissions(
            db,
            scoped=t1_ctx,
            assignment_id=created.id,
            student_id=student_a1.id,
            problem_id=p_pub.id,
            now_utc=t0 + dt.timedelta(hours=1),
        )
        assert [item.id for item in drill.items] == [sub_practice.id]
        assert drill.items[0].source_code == "// practice ac"

        _, csv_stream = build_assignment_matrix_csv_stream(
            db, scoped=t1_ctx, assignment_id=created.id
        )
        csv_text = "".join(csv_stream)
        assert csv_text.startswith("\ufeff")
        assert "'=Student A1" in csv_text

        asgn_no_due = create_assignment(
            db,
            scoped=t1_ctx,
            payload=AssignmentCreateRequest(
                title="No Due Date",
                due_at=None,
                problem_ids=[p_pub.id],
                class_ids=[cls_a1.id],
            ),
            now_utc=t0,
        )
        publish_assignment(db, scoped=t1_ctx, assignment_id=asgn_no_due.id, now_utc=t0)

        stu_a2_ctx = _make_auth_ctx(student_a2, org_a)
        stu_list = list_student_assignments(db, ctx=stu_a2_ctx, now_utc=due + dt.timedelta(minutes=1))
        assert [item.id for item in stu_list.items] == [created.id, asgn_no_due.id]
        assert stu_list.items[0].is_overdue is True
        assert stu_list.items[1].is_overdue is False

        stu_detail = get_student_assignment_detail(
            db, ctx=stu_a2_ctx, assignment_id=created.id, now_utc=due
        )
        assert [p.problem_code for p in stu_detail.problems] == ["P1002", "P1001"]

        p_org.visibility = "private"
        db.commit()
        stu_detail_after_priv = get_student_assignment_detail(
            db, ctx=stu_a2_ctx, assignment_id=created.id, now_utc=due
        )
        assert [p.problem_code for p in stu_detail_after_priv.problems] == ["P1001"]
        assert stu_detail_after_priv.progress.total_problems == 1
        stu_list_after_priv = list_student_assignments(db, ctx=stu_a2_ctx, now_utc=due)
        created_summary = next(item for item in stu_list_after_priv.items if item.id == created.id)
        assert created_summary.progress.total_problems == 1
        p_org.visibility = "org_only"
        db.commit()

        db.query(ClassTeacher).filter(
            ClassTeacher.class_id == cls_a1.id,
            ClassTeacher.teacher_id == teacher_a1.id,
        ).delete()
        db.commit()
        with pytest.raises(ApiError) as exc_removed_matrix:
            get_assignment_matrix(db, scoped=t1_ctx, assignment_id=created.id)
        assert exc_removed_matrix.value.status_code == 403
        with pytest.raises(ApiError) as exc_removed_drill:
            get_assignment_cell_submissions(
                db,
                scoped=t1_ctx,
                assignment_id=created.id,
                student_id=student_a1.id,
                problem_id=p_pub.id,
                now_utc=t0 + dt.timedelta(hours=1),
            )
        assert exc_removed_drill.value.status_code == 403
        assert list_teach_assignments(db, scoped=t1_ctx).items == []
        db.add(ClassTeacher(class_id=cls_a1.id, teacher_id=teacher_a1.id, org_id=org_a.id, is_lead=True))
        db.commit()

        multi_class_asgn = create_assignment(
            db,
            scoped=admin_a_ctx,
            payload=AssignmentCreateRequest(
                title="Multi Class",
                problem_ids=[p_pub.id],
                class_ids=[cls_a1.id, cls_a2.id],
                student_ids=[student_a3.id],
            ),
            now_utc=t0,
        )
        t1_partial_detail = get_teach_assignment_detail(
            db, scoped=t1_ctx, assignment_id=multi_class_asgn.id
        )
        assert [c.class_id for c in t1_partial_detail.targets.classes] == [cls_a1.id]
        assert t1_partial_detail.targets.students == []
        t1_partial_matrix = get_assignment_matrix(
            db, scoped=t1_ctx, assignment_id=multi_class_asgn.id
        )
        assert [r.username for r in t1_partial_matrix.rows] == ["stu_a1", "stu_a2"]

        untargeted_draft = create_assignment(
            db,
            scoped=t1_ctx,
            payload=AssignmentCreateRequest(title="Untargeted Draft"),
            now_utc=t0,
        )
        archived_draft = archive_assignment(
            db, scoped=t1_ctx, assignment_id=untargeted_draft.id, now_utc=due
        )
        assert archived_draft.status == AssignmentStatus.ARCHIVED
        reopened_draft = get_teach_assignment_detail(
            db, scoped=t1_ctx, assignment_id=untargeted_draft.id
        )
        assert reopened_draft.id == untargeted_draft.id
        assert any(
            item.id == untargeted_draft.id
            for item in list_teach_assignments(db, scoped=t1_ctx).items
        )

        assert governance_seams.has_cross_org_phase2_references(db, p_pub.id, org_a.id) is False
        assert governance_seams.has_cross_org_phase2_references(db, p_pub.id, None) is True

        org_b_asgn = create_assignment(
            db,
            scoped=tb_ctx,
            payload=AssignmentCreateRequest(title="Org B Homework", problem_ids=[p_pub.id]),
            now_utc=t0,
        )
        assert org_b_asgn.org_id == org_b.id
        assert governance_seams.has_cross_org_phase2_references(db, p_pub.id, org_a.id) is True

        archived = archive_assignment(db, scoped=t1_ctx, assignment_id=created.id, now_utc=due)
        assert archived.status == AssignmentStatus.ARCHIVED
        with pytest.raises(ApiError) as exc_stu_archived:
            get_student_assignment_detail(db, ctx=stu_a2_ctx, assignment_id=created.id, now_utc=due)
        assert exc_stu_archived.value.status_code == 404

        assert len(list_teach_assignments(db, scoped=t1_ctx).items) == 4

        with pytest.raises(IntegrityError):
            db.add(
                AssignmentTarget(
                    assignment_id=org_b_asgn.id,
                    org_id=org_b.id,
                    target_type="class",
                    class_id=None,
                    student_id=None,
                )
            )
            db.commit()
        db.rollback()
