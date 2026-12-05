from __future__ import annotations

import datetime as dt
import io
import json
import zipfile
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import (
    Assignment,
    AssignmentProblem,
    AssignmentTarget,
    Base,
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestParticipant,
    ContestProblem,
    ContestTargetClass,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    TestBundle,
    User,
    UserProblemStatus,
)
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgScopedAuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.contests.schemas import ContestUpdateRequest
from app.modules.contests.service import update_contest
from app.modules.homepages.service import (
    build_dashboard_home,
    build_org_home,
    build_teach_home,
)
from app.modules.importer.service import parse_import_zip_bytes
from app.modules.org_exports.builder import build_org_export_zip_atomic
from app.modules.profiles.domain import (
    RawContestParticipationData,
    RawExamProctorAlertData,
    compute_contest_percentile,
    project_contest_history_and_trend,
    project_exam_proctor_alerts,
)
from app.modules.profiles.service import get_profile_analytics


class _FakeVersionedRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = value
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                removed += 1
        return removed

    def eval(self, script: str, numkeys: int, *args: object) -> object:
        keys = [str(a) for a in args[:numkeys]]
        argv = [str(a) for a in args[numkeys:]]
        if "init_ver" in script:
            ver_key, data_key = keys[0], keys[1]
            ver = self.store.get(ver_key)
            if not ver:
                ver = argv[0]
                self.store[ver_key] = ver
            return [ver, self.store.get(data_key)]
        if "expected_ver" in script:
            ver_key, data_key = keys[0], keys[1]
            if self.store.get(ver_key) != argv[0]:
                return 0
            self.store[data_key] = argv[1]
            return 1
        new_ver = argv[0]
        deleted = 0
        for idx in range(0, len(keys), 2):
            self.store[keys[idx]] = new_ver
            if keys[idx + 1] in self.store:
                del self.store[keys[idx + 1]]
                deleted += 1
        return deleted


def _make_ctx(user: User, org: Organization | None = None) -> AuthContext:
    actor = ActorUser(
        id=int(user.id),
        org_id=user.org_id,
        org_name=org.name if org is not None else None,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=False,
        avatar_url=user.avatar_url,
        preferred_language=user.preferred_language,
        bio=user.bio,
    )
    return AuthContext(
        actor_user=actor,
        effective_org_id=actor.org_id,
        is_acting_org=False,
        session_id="unit-session",
        acting_org=None,
    )


def _make_scoped(user: User, org: Organization) -> OrgScopedAuthContext:
    ctx = _make_ctx(user, org)
    return OrgScopedAuthContext(
        auth=ctx,
        org=ActingOrg(
            id=int(org.id),
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        ),
    )


def test_percentile_and_exam_mode_desensitization_domain_projection() -> None:
    assert compute_contest_percentile(1, 4) == 25.0
    assert compute_contest_percentile(1, 3) == 33.3
    assert compute_contest_percentile(2, 2) == 100.0
    assert compute_contest_percentile(None, 5) is None
    assert compute_contest_percentile(1, 0) is None

    entries = [
        RawContestParticipationData(
            contest_id=10,
            title="Weekly CF #1",
            scoring_mode="cf",
            start_at="2026-12-01T10:00:00",
            final_score=850,
            solved_count=2,
            penalty=0,
            final_rank=1,
            total_participants=4,
            is_exam_mode=False,
            disclose_exam_rank_to_students=False,
            proctor_alert_count=0,
        ),
        RawContestParticipationData(
            contest_id=20,
            title="Midterm OI Exam",
            scoring_mode="oi",
            start_at="2026-12-03T10:00:00",
            final_score=200,
            solved_count=2,
            penalty=0,
            final_rank=2,
            total_participants=10,
            is_exam_mode=True,
            disclose_exam_rank_to_students=False,
            proctor_alert_count=2,
        ),
        RawContestParticipationData(
            contest_id=30,
            title="Disclosed Final Exam",
            scoring_mode="ioi",
            start_at="2026-12-04T10:00:00",
            final_score=300,
            solved_count=3,
            penalty=0,
            final_rank=1,
            total_participants=3,
            is_exam_mode=True,
            disclose_exam_rank_to_students=True,
            proctor_alert_count=1,
        ),
    ]
    alerts = [
        RawExamProctorAlertData(
            contest_id=20,
            contest_title="Midterm OI Exam",
            switched_at="2026-12-03T10:15:00Z",
            old_ip="10.0.0.1",
            new_ip="10.0.0.2",
            acknowledged_by=None,
            acknowledged_at=None,
        ),
        RawExamProctorAlertData(
            contest_id=30,
            contest_title="Disclosed Final Exam",
            switched_at="2026-12-04T10:25:00Z",
            old_ip="10.0.0.3",
            new_ip="10.0.0.4",
            acknowledged_by=7,
            acknowledged_at="2026-12-04T10:30:00Z",
        ),
    ]

    stu_hist, stu_trend = project_contest_history_and_trend(entries, viewer_is_student=True)
    assert [c.contest_id for c in stu_hist] == [30, 20, 10]
    by_id_stu = {c.contest_id: c for c in stu_hist}
    assert by_id_stu[20].rank_hidden is True
    assert by_id_stu[20].final_rank is None
    assert by_id_stu[20].percentile is None
    assert by_id_stu[20].final_score == 200
    assert by_id_stu[20].solved_count == 2
    assert by_id_stu[20].proctor_alert_count is None
    assert by_id_stu[30].rank_hidden is False
    assert by_id_stu[30].final_rank == 1
    assert by_id_stu[30].percentile == 33.3
    assert by_id_stu[30].proctor_alert_count is None
    assert [pt.contest_id for pt in stu_trend] == [10, 30]
    assert project_exam_proctor_alerts(alerts, viewer_is_student=True) is None

    tea_hist, tea_trend = project_contest_history_and_trend(entries, viewer_is_student=False)
    by_id_tea = {c.contest_id: c for c in tea_hist}
    assert by_id_tea[20].rank_hidden is False
    assert by_id_tea[20].final_rank == 2
    assert by_id_tea[20].percentile == 20.0
    assert by_id_tea[20].proctor_alert_count == 2
    assert [pt.contest_id for pt in tea_trend] == [10, 20, 30]
    tea_alerts = project_exam_proctor_alerts(alerts, viewer_is_student=False)
    assert tea_alerts is not None
    assert [a.contest_id for a in tea_alerts] == [30, 20]


def test_profile_cache_viewer_isolation_disclosure_invalidation_and_homepages() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    fake_redis = _FakeVersionedRedis()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with Session(engine) as db:
        org_a = Organization(name="Org A", slug="org-a", timezone="Asia/Shanghai", status="active")
        org_b = Organization(name="Org B", slug="org-b", timezone="Asia/Shanghai", status="active")
        db.add_all([org_a, org_b])
        db.flush()

        oa_a = User(org_id=org_a.id, username="oa_a", display_name="OA A", password_hash="x", role="org_admin", status="active")
        t_a1 = User(org_id=org_a.id, username="t_a1", display_name="T A1", password_hash="x", role="teacher", status="active")
        s_a1 = User(org_id=org_a.id, username="s_a1", display_name="S A1", password_hash="x", role="student", status="active")
        s_a2 = User(org_id=org_a.id, username="s_a2", display_name="S A2", password_hash="x", role="student", status="active")
        s_a3 = User(org_id=org_a.id, username="s_a3", display_name="S A3", password_hash="x", role="student", status="active")
        t_b1 = User(org_id=org_b.id, username="t_b1", display_name="T B1", password_hash="x", role="teacher", status="active")
        db.add_all([oa_a, t_a1, s_a1, s_a2, s_a3, t_b1])
        db.flush()

        cls_a1 = Classroom(org_id=org_a.id, name="Class A1", status="active")
        cls_a2 = Classroom(org_id=org_a.id, name="Class A2", status="active")
        cls_b1 = Classroom(org_id=org_b.id, name="Class B1", status="active")
        db.add_all([cls_a1, cls_a2, cls_b1])
        db.flush()
        db.add_all(
            [
                ClassTeacher(class_id=cls_a1.id, teacher_id=t_a1.id, org_id=org_a.id, is_lead=True),
                ClassStudent(class_id=cls_a1.id, student_id=s_a1.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=s_a2.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a1.id, student_id=s_a3.id, org_id=org_a.id),
                ClassStudent(class_id=cls_a2.id, student_id=s_a1.id, org_id=org_a.id),
            ]
        )

        p_pub = Problem(
            problem_code="P3001",
            visibility="org_only",
            status="published",
            origin_org_id=org_a.id,
            created_by=t_a1.id,
            difficulty="easy",
        )
        p_priv = Problem(
            problem_code="P3002",
            visibility="private",
            status="published",
            origin_org_id=org_a.id,
            created_by=t_a1.id,
            difficulty="medium",
        )
        db.add_all([p_pub, p_priv])
        db.flush()

        exam_c = Contest(
            org_id=org_a.id,
            title="Secret OI Exam",
            created_by=t_a1.id,
            scoring_mode="oi",
            enrollment_mode="classes",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            is_exam_mode=True,
            hide_standings_from_students=True,
            disclose_exam_rank_to_students=False,
            lock_workspace_tree=True,
            single_device_lock=True,
            finalized_at=now - dt.timedelta(minutes=50),
        )
        live_c = Contest(
            org_id=org_a.id,
            title="Live CF Round",
            created_by=t_a1.id,
            scoring_mode="cf",
            enrollment_mode="classes",
            status="running",
            start_at=now - dt.timedelta(minutes=10),
            end_at=now + dt.timedelta(minutes=50),
            is_exam_mode=False,
        )
        org_b_c = Contest(
            org_id=org_b.id,
            title="Org B Contest",
            created_by=t_b1.id,
            scoring_mode="icpc",
            enrollment_mode="org_open",
            status="running",
            start_at=now - dt.timedelta(minutes=10),
            end_at=now + dt.timedelta(minutes=50),
        )
        db.add_all([exam_c, live_c, org_b_c])
        db.flush()
        db.add_all(
            [
                ContestTargetClass(contest_id=exam_c.id, class_id=cls_a1.id, org_id=org_a.id),
                ContestTargetClass(contest_id=live_c.id, class_id=cls_a1.id, org_id=org_a.id),
            ]
        )

        db.add_all(
            [
                ContestParticipant(
                    contest_id=exam_c.id,
                    org_id=org_a.id,
                    user_id=s_a1.id,
                    enrolled_via="class",
                    participation_status="active",
                    submission_count=1,
                    score=100,
                    solved_count=1,
                    penalty=0,
                    final_rank=1,
                    total_participants=2,
                    final_score=100,
                    is_finalized=True,
                    finalized_at=now - dt.timedelta(minutes=50),
                    proctor_alerts_json=[
                        {
                            "switched_at": "2026-12-05T09:30:00Z",
                            "old_ip": "10.1.0.1",
                            "new_ip": "10.1.0.2",
                            "old_session_prefix": "aaaa1111",
                            "new_session_prefix": "bbbb2222",
                            "acknowledged_by": None,
                            "acknowledged_at": None,
                        }
                    ],
                ),
                ContestParticipant(
                    contest_id=exam_c.id,
                    org_id=org_a.id,
                    user_id=s_a3.id,
                    enrolled_via="class",
                    participation_status="absent",
                    submission_count=0,
                    score=0,
                    solved_count=0,
                    penalty=0,
                    final_rank=None,
                    total_participants=2,
                    final_score=0,
                    is_finalized=True,
                    finalized_at=now - dt.timedelta(minutes=50),
                ),
            ]
        )

        asgn_overdue_soft = Assignment(
            org_id=org_a.id,
            title="Overdue Soft HW",
            created_by=t_a1.id,
            status="published",
            published_at=now - dt.timedelta(days=2),
            due_at=now - dt.timedelta(hours=2),
            hard_deadline=False,
        )
        asgn_overdue_hard = Assignment(
            org_id=org_a.id,
            title="Overdue Hard HW",
            created_by=t_a1.id,
            status="published",
            published_at=now - dt.timedelta(days=2),
            due_at=now - dt.timedelta(hours=2),
            hard_deadline=True,
        )
        asgn_other_cls = Assignment(
            org_id=org_a.id,
            title="Class A2 Only HW",
            created_by=oa_a.id,
            status="published",
            published_at=now - dt.timedelta(days=1),
            due_at=now + dt.timedelta(days=1),
            hard_deadline=False,
        )
        db.add_all([asgn_overdue_soft, asgn_overdue_hard, asgn_other_cls])
        db.flush()
        db.add_all(
            [
                AssignmentProblem(assignment_id=asgn_overdue_soft.id, problem_id=p_pub.id, sort_order=0),
                AssignmentProblem(assignment_id=asgn_overdue_soft.id, problem_id=p_priv.id, sort_order=1),
                AssignmentTarget(assignment_id=asgn_overdue_soft.id, org_id=org_a.id, target_type="class", class_id=cls_a1.id),
                AssignmentProblem(assignment_id=asgn_overdue_hard.id, problem_id=p_pub.id, sort_order=0),
                AssignmentTarget(assignment_id=asgn_overdue_hard.id, org_id=org_a.id, target_type="class", class_id=cls_a1.id),
                AssignmentProblem(assignment_id=asgn_other_cls.id, problem_id=p_pub.id, sort_order=0),
                AssignmentTarget(assignment_id=asgn_other_cls.id, org_id=org_a.id, target_type="class", class_id=cls_a2.id),
            ]
        )

        db.add(
            UserProblemStatus(
                user_id=s_a1.id,
                problem_id=p_pub.id,
                org_id=org_a.id,
                status="ac",
                attempt_count=1,
                first_ac_at=now - dt.timedelta(minutes=30),
                updated_at=now - dt.timedelta(minutes=30),
            )
        )
        db.add(
            Submission(
                org_id=org_a.id,
                user_id=s_a1.id,
                problem_id=p_pub.id,
                judge_job_id="sub_" + "1" * 32,
                context_type="practice",
                language="cpp20",
                bundle_id="b-1",
                bundle_version=1,
                status="finished",
                verdict="AC",
                passed_cases=1,
                total_cases=1,
                is_terminal=True,
                created_at=now - dt.timedelta(minutes=30),
                finished_at=now - dt.timedelta(minutes=30),
            )
        )
        db.commit()

        ctx_t1 = _make_ctx(t_a1, org_a)
        ctx_s1 = _make_ctx(s_a1, org_a)
        ctx_s3 = _make_ctx(s_a3, org_a)

        tea_prof, hit_tea = get_profile_analytics(
            db,
            ctx=ctx_t1,
            username=s_a1.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit_tea is False
        assert len(tea_prof.contest_history) == 1
        assert tea_prof.contest_history[0].rank_hidden is False
        assert tea_prof.contest_history[0].final_rank == 1
        assert tea_prof.contest_history[0].percentile == 50.0
        assert tea_prof.contest_history[0].proctor_alert_count == 1
        assert len(tea_prof.percentile_trend) == 1
        assert tea_prof.exam_proctor_alerts is not None
        assert len(tea_prof.exam_proctor_alerts) == 1
        tea_asgn_ids = {a.assignment_id for a in tea_prof.assignment_progress}
        assert asgn_other_cls.id not in tea_asgn_ids
        soft_prog = next(a for a in tea_prof.assignment_progress if a.assignment_id == asgn_overdue_soft.id)
        assert soft_prog.total_problems == 1
        assert soft_prog.completed_late == 1
        assert soft_prog.completion_rate == 1.0

        stu_prof, hit_stu = get_profile_analytics(
            db,
            ctx=ctx_s1,
            username=s_a1.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit_stu is True
        stu_json = json.loads(stu_prof.model_dump_json())
        assert "exam_proctor_alerts" not in stu_json
        assert len(stu_json["contest_history"]) == 1
        row = stu_json["contest_history"][0]
        assert row["rank_hidden"] is True
        assert row["final_rank"] is None
        assert row["percentile"] is None
        assert row["final_score"] == 100
        assert "proctor_alert_count" not in row
        assert stu_json["percentile_trend"] == []
        assert asgn_other_cls.id in {a["assignment_id"] for a in stu_json["assignment_progress"]}

        s3_prof, _ = get_profile_analytics(
            db,
            ctx=ctx_s3,
            username=s_a3.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert s3_prof.contest_history == []
        assert s3_prof.percentile_trend == []

        update_contest(
            db,
            scoped=_make_scoped(t_a1, org_a),
            contest_id=exam_c.id,
            payload=ContestUpdateRequest(disclose_exam_rank_to_students=True),
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        stu_after, hit_after = get_profile_analytics(
            db,
            ctx=ctx_s1,
            username=s_a1.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit_after is False
        stu_after_json = json.loads(stu_after.model_dump_json())
        assert stu_after_json["contest_history"][0]["rank_hidden"] is False
        assert stu_after_json["contest_history"][0]["final_rank"] == 1
        assert stu_after_json["contest_history"][0]["percentile"] == 50.0
        assert len(stu_after_json["percentile_trend"]) == 1
        assert "exam_proctor_alerts" not in stu_after_json
        assert "proctor_alert_count" not in stu_after_json["contest_history"][0]

        dash = build_dashboard_home(db, ctx=ctx_s1, fortune_secret_salt="salt", now_utc=now)
        assert len(dash.upcoming_assignments) == 3
        assert [c.contest_id for c in dash.upcoming_contests] == [live_c.id]

        teach_home = build_teach_home(
            db,
            scoped=_make_scoped(t_a1, org_a),
            class_id=cls_a1.id,
            now_utc=now,
        )
        assert {a.assignment_id for a in teach_home.ongoing_assignments} == {
            asgn_overdue_soft.id,
            asgn_overdue_hard.id,
        }
        assert [c.contest_id for c in teach_home.active_contests] == [live_c.id]
        attn_by_user = {item.username: item for item in teach_home.students_needing_attention}
        assert "overdue_incomplete_assignment" in attn_by_user[s_a1.username].reasons
        assert attn_by_user[s_a1.username].overdue_assignment_count == 1
        assert attn_by_user[s_a1.username].recent_submissions_7d == 1
        assert attn_by_user[s_a2.username].overdue_assignment_count == 2

        org_home = build_org_home(db, scoped=_make_scoped(oa_a, org_a), now_utc=now)
        assert org_home.active_assignments_count == 3
        assert org_home.active_contests_count == 1
        assert org_home.running_contests_count == 1
        assert org_home.finalized_contests_count == 1


def test_org_export_zip_includes_phase2_assignments_contests_and_redacts_secrets(
    tmp_path: Path,
) -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    exports_dir = tmp_path / "exports"
    assets_dir = tmp_path / "assets"
    testcases_dir = tmp_path / "testcases"
    exports_dir.mkdir()
    assets_dir.mkdir()
    testcases_dir.mkdir()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with Session(engine) as db:
        org = Organization(name="Export Org", slug="export-org", timezone="Asia/Shanghai", status="active")
        other_org = Organization(name="Other Org", slug="other-org", timezone="Asia/Shanghai", status="active")
        db.add_all([org, other_org])
        db.flush()

        teacher = User(
            org_id=org.id,
            username="exp_t1",
            display_name="Exp Teacher",
            password_hash="$argon2id$must_not_leak_teacher",
            role="teacher",
            status="active",
        )
        stu = User(
            org_id=org.id,
            username="exp_s1",
            display_name="Exp Student",
            password_hash="$argon2id$must_not_leak_student",
            role="student",
            status="active",
        )
        other_t = User(
            org_id=other_org.id,
            username="other_t",
            display_name="Other T",
            password_hash="x",
            role="teacher",
            status="active",
        )
        db.add_all([teacher, stu, other_t])
        db.flush()

        cls = Classroom(org_id=org.id, name="Export Class", status="active")
        db.add(cls)
        db.flush()

        prob = Problem(
            problem_code="P4001",
            external_id="EXT_P4001",
            visibility="org_only",
            status="published",
            origin_org_id=org.id,
            created_by=teacher.id,
            difficulty="easy",
            time_limit_ms=1500,
            memory_limit_kb=262144,
        )
        db.add(prob)
        db.flush()
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="zh",
                is_original=True,
                title="Export Sum",
                description_md="Sum",
                input_format_md="",
                output_format_md="",
                constraints_and_hints_md="",
                samples_json=[],
            )
        )
        bdir = testcases_dir / "exp-b1" / "1"
        (bdir / "cases").mkdir(parents=True)
        (bdir / "cases" / "1.in").write_bytes(b"1 2\n")
        (bdir / "cases" / "1.out").write_bytes(b"3\n")
        (bdir / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "checker": {"mode": "standard"},
                    "cases": [{"case_id": "1", "input_file": "cases/1.in", "output_file": "cases/1.out"}],
                }
            ),
            encoding="utf-8",
        )
        bundle = TestBundle(
            problem_id=prob.id,
            bundle_id="exp-b1",
            version=2,
            provenance="manual",
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=100,
            manifest_sha256="a" * 64,
            storage_path="exp-b1/1",
            uploaded_by=teacher.id,
        )
        db.add(bundle)
        db.flush()
        prob.active_test_bundle_id = bundle.id

        asgn = Assignment(
            org_id=org.id,
            title="Org A Export HW",
            created_by=teacher.id,
            status="published",
            published_at=now - dt.timedelta(days=1),
            due_at=now + dt.timedelta(days=1),
            hard_deadline=True,
        )
        other_asgn = Assignment(
            org_id=other_org.id,
            title="Org B Secret HW",
            created_by=other_t.id,
            status="published",
        )
        db.add_all([asgn, other_asgn])
        db.flush()
        db.add_all(
            [
                AssignmentProblem(assignment_id=asgn.id, problem_id=prob.id, sort_order=0),
                AssignmentTarget(assignment_id=asgn.id, org_id=org.id, target_type="class", class_id=cls.id),
                AssignmentTarget(assignment_id=asgn.id, org_id=org.id, target_type="student", student_id=stu.id),
            ]
        )

        contest = Contest(
            org_id=org.id,
            title="Org A Finalized Contest",
            created_by=teacher.id,
            scoring_mode="ioi",
            enrollment_mode="org_open",
            access_code="TOP_SECRET_JOIN_CODE_987",
            status="finalized",
            start_at=now - dt.timedelta(hours=2),
            end_at=now - dt.timedelta(hours=1),
            finalized_at=now - dt.timedelta(minutes=50),
        )
        other_contest = Contest(
            org_id=other_org.id,
            title="Org B Contest",
            created_by=other_t.id,
            scoring_mode="cf",
            enrollment_mode="org_open",
            status="finalized",
            start_at=now - dt.timedelta(hours=2),
            end_at=now - dt.timedelta(hours=1),
        )
        db.add_all([contest, other_contest])
        db.flush()
        db.add(
            ContestProblem(
                contest_id=contest.id,
                problem_id=prob.id,
                org_id=org.id,
                label="A",
                sort_order=0,
                max_score=100,
                wrong_penalty=0,
                pinned_bundle_id="exp-b1",
                pinned_bundle_version=2,
                pinned_time_limit_ms=1500,
                pinned_memory_limit_kb=262144,
                pinned_at=contest.start_at,
            )
        )
        db.add(
            ContestParticipant(
                contest_id=contest.id,
                org_id=org.id,
                user_id=stu.id,
                enrolled_via="self",
                participation_status="active",
                submission_count=1,
                score=100,
                solved_count=1,
                penalty=0,
                final_rank=1,
                total_participants=1,
                final_score=100,
                is_finalized=True,
                finalized_at=contest.finalized_at,
                active_exam_session_id="SENSITIVE_SESSION_ID_SHOULD_NOT_EXPORT",
                active_exam_ip="198.51.100.77",
            )
        )
        db.commit()

        built = build_org_export_zip_atomic(
            db,
            org=org,
            public_id="exp-phase2-001",
            exports_dir=exports_dir,
            assets_dir=assets_dir,
            testcases_dir=testcases_dir,
        )
        assert built.counts["assignments"] == 1
        assert built.counts["contests"] == 1

        raw_zip = (exports_dir / built.file_rel_path).read_bytes()
        assert b"password_hash" not in raw_zip
        assert b"must_not_leak" not in raw_zip
        assert b"TOP_SECRET_JOIN_CODE_987" not in raw_zip
        assert b"SENSITIVE_SESSION_ID_SHOULD_NOT_EXPORT" not in raw_zip
        assert b"active_exam_session_id" not in raw_zip
        assert b"198.51.100.77" not in raw_zip
        assert b"Org B Secret HW" not in raw_zip
        assert b"Org B Contest" not in raw_zip

        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            names = set(zf.namelist())
            assert {"assignments.json", "contests.json", "manifest.json"}.issubset(names)
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["assignments_count"] == 1
            assert manifest["contests_count"] == 1
            assert manifest["counts"]["assignments"] == 1
            assert manifest["counts"]["contests"] == 1
            manifest_paths = {entry["path"] for entry in manifest["files"]}
            assert {"assignments.json", "contests.json"}.issubset(manifest_paths)

            asgns_doc = json.loads(zf.read("assignments.json").decode("utf-8"))
            assert len(asgns_doc) == 1
            assert asgns_doc[0]["title"] == "Org A Export HW"
            assert asgns_doc[0]["problems"][0]["problem_code"] == "P4001"
            assert asgns_doc[0]["targets"]["classes"][0]["class_name"] == "Export Class"
            assert asgns_doc[0]["targets"]["students"][0]["username"] == "exp_s1"

            contests_doc = json.loads(zf.read("contests.json").decode("utf-8"))
            assert len(contests_doc) == 1
            c_doc = contests_doc[0]
            assert c_doc["has_access_code"] is True
            assert "access_code" not in c_doc
            assert c_doc["problems"][0]["pinned_bundle_id"] == "exp-b1"
            assert c_doc["problems"][0]["pinned_bundle_version"] == 2
            assert c_doc["problems"][0]["pinned_time_limit_ms"] == 1500
            assert c_doc["problems"][0]["pinned_memory_limit_kb"] == 262144
            assert c_doc["problems"][0]["pinned_at"] is not None
            assert len(c_doc["participants"]) == 1
            assert c_doc["participants"][0]["final_rank"] == 1
            assert c_doc["participants"][0]["final_score"] == 100
            assert "active_exam_session_id" not in c_doc["participants"][0]

        parsed_pkg = parse_import_zip_bytes(raw_zip)
        assert len(parsed_pkg.raw_items) == 1
        assert parsed_pkg.raw_items[0]["external_id"] == "EXT_P4001"


def test_unauthorized_teacher_cannot_view_other_contest_proctor_alerts_or_hidden_exam_rank() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    fake_redis = _FakeVersionedRedis()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with Session(engine) as db:
        org = Organization(name="Org P", slug="org-p", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()

        t_a = User(org_id=org.id, username="t_a", display_name="Teacher A", password_hash="x", role="teacher", status="active")
        t_b = User(org_id=org.id, username="t_b", display_name="Teacher B", password_hash="x", role="teacher", status="active")
        stu = User(org_id=org.id, username="stu_shared", display_name="Shared Student", password_hash="x", role="student", status="active")
        db.add_all([t_a, t_b, stu])
        db.flush()

        cls_a = Classroom(org_id=org.id, name="Class A", status="active")
        cls_b = Classroom(org_id=org.id, name="Class B", status="active")
        db.add_all([cls_a, cls_b])
        db.flush()
        db.add_all(
            [
                ClassTeacher(class_id=cls_a.id, teacher_id=t_a.id, org_id=org.id, is_lead=True),
                ClassTeacher(class_id=cls_b.id, teacher_id=t_b.id, org_id=org.id, is_lead=True),
                ClassStudent(class_id=cls_a.id, student_id=stu.id, org_id=org.id),
                ClassStudent(class_id=cls_b.id, student_id=stu.id, org_id=org.id),
            ]
        )

        exam_b = Contest(
            org_id=org.id,
            title="Class B Secret Exam",
            created_by=t_b.id,
            scoring_mode="oi",
            enrollment_mode="classes",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            is_exam_mode=True,
            hide_standings_from_students=True,
            disclose_exam_rank_to_students=False,
            lock_workspace_tree=True,
            single_device_lock=True,
            finalized_at=now - dt.timedelta(minutes=30),
        )
        db.add(exam_b)
        db.flush()
        db.add(ContestTargetClass(contest_id=exam_b.id, class_id=cls_b.id, org_id=org.id))
        db.add(
            ContestParticipant(
                contest_id=exam_b.id,
                org_id=org.id,
                user_id=stu.id,
                enrolled_via="class",
                participation_status="active",
                submission_count=1,
                score=100,
                solved_count=1,
                penalty=0,
                final_rank=1,
                total_participants=4,
                final_score=100,
                is_finalized=True,
                finalized_at=exam_b.finalized_at,
                proctor_alerts_json=[
                    {
                        "switched_at": "2026-12-05T10:15:00Z",
                        "old_ip": "198.51.100.10",
                        "new_ip": "198.51.100.20",
                        "acknowledged_by": None,
                        "acknowledged_at": None,
                    }
                ],
            )
        )
        db.commit()

        tb_prof, _ = get_profile_analytics(
            db,
            ctx=_make_ctx(t_b, org),
            username=stu.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert tb_prof.exam_proctor_alerts is not None
        assert len(tb_prof.exam_proctor_alerts) == 1
        assert tb_prof.exam_proctor_alerts[0].old_ip == "198.51.100.10"
        assert tb_prof.contest_history[0].proctor_alert_count == 1
        assert tb_prof.contest_history[0].final_rank == 1

        ta_prof, hit_ta = get_profile_analytics(
            db,
            ctx=_make_ctx(t_a, org),
            username=stu.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit_ta is True
        assert ta_prof.exam_proctor_alerts == []
        ta_json = json.loads(ta_prof.model_dump_json())
        assert "198.51.100.10" not in json.dumps(ta_json)
        assert "198.51.100.20" not in json.dumps(ta_json)
        assert ta_prof.contest_history[0].proctor_alert_count is None
        assert ta_prof.contest_history[0].rank_hidden is True
        assert ta_prof.contest_history[0].final_rank is None
        assert ta_prof.contest_history[0].percentile is None
        assert ta_prof.percentile_trend == []


def test_disabling_exam_rank_disclosure_hides_rank_even_when_redis_invalidation_times_out() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    fake_redis = _FakeVersionedRedis()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    class _FailingInvalidationRedis(_FakeVersionedRedis):
        def eval(self, script: str, numkeys: int, *args: object) -> object:
            if "init_ver" not in script and "expected_ver" not in script:
                raise TimeoutError("simulated redis invalidation timeout")
            return super().eval(script, numkeys, *args)

    flaky_redis = _FailingInvalidationRedis()
    flaky_redis.store = fake_redis.store

    with Session(engine) as db:
        org = Organization(name="Org D", slug="org-d", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()

        teacher = User(org_id=org.id, username="t_disc", display_name="T Disc", password_hash="x", role="teacher", status="active")
        stu = User(org_id=org.id, username="s_disc", display_name="S Disc", password_hash="x", role="student", status="active")
        cls = Classroom(org_id=org.id, name="Class D", status="active")
        db.add_all([teacher, stu, cls])
        db.flush()
        db.add_all(
            [
                ClassTeacher(class_id=cls.id, teacher_id=teacher.id, org_id=org.id, is_lead=True),
                ClassStudent(class_id=cls.id, student_id=stu.id, org_id=org.id),
            ]
        )

        exam = Contest(
            org_id=org.id,
            title="Disclosed Then Closed Exam",
            created_by=teacher.id,
            scoring_mode="oi",
            enrollment_mode="classes",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            is_exam_mode=True,
            hide_standings_from_students=True,
            disclose_exam_rank_to_students=True,
            finalized_at=now - dt.timedelta(minutes=30),
        )
        db.add(exam)
        db.flush()
        db.add(ContestTargetClass(contest_id=exam.id, class_id=cls.id, org_id=org.id))
        db.add(
            ContestParticipant(
                contest_id=exam.id,
                org_id=org.id,
                user_id=stu.id,
                enrolled_via="class",
                participation_status="active",
                submission_count=1,
                score=100,
                solved_count=1,
                penalty=0,
                final_rank=1,
                total_participants=5,
                final_score=100,
                is_finalized=True,
                finalized_at=exam.finalized_at,
            )
        )
        db.commit()

        before_prof, before_hit = get_profile_analytics(
            db,
            ctx=_make_ctx(stu, org),
            username=stu.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert before_hit is False
        assert before_prof.contest_history[0].final_rank == 1
        assert before_prof.contest_history[0].percentile == 20.0

        update_contest(
            db,
            scoped=_make_scoped(teacher, org),
            contest_id=exam.id,
            payload=ContestUpdateRequest(disclose_exam_rank_to_students=False),
            redis_cache=flaky_redis,  # type: ignore[arg-type]
            now_utc=now,
        )

        after_prof, after_hit = get_profile_analytics(
            db,
            ctx=_make_ctx(stu, org),
            username=stu.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert after_hit is True
        assert after_prof.contest_history[0].rank_hidden is True
        assert after_prof.contest_history[0].final_rank is None
        assert after_prof.contest_history[0].percentile is None
        assert after_prof.percentile_trend == []


def test_finalized_contest_mid_rejudge_keeps_consistent_snapshot_for_profile_and_export(
    tmp_path: Path,
) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.models.submission import SubmissionDetail
    from app.modules.judge_transport.contract import JobSummaryData, JudgeResultEvent
    from app.modules.submissions.result_handler import apply_submission_result

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, future=True)
    fake_redis = _FakeVersionedRedis()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with SessionLocal() as db:
        org = Organization(name="Org R", slug="org-r", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()

        teacher = User(org_id=org.id, username="t_rj", display_name="T RJ", password_hash="x", role="teacher", status="active")
        stu = User(org_id=org.id, username="s_rj", display_name="S RJ", password_hash="x", role="student", status="active")
        db.add_all([teacher, stu])
        db.flush()

        p1 = Problem(problem_code="PRJ1", visibility="org_only", status="published", origin_org_id=org.id, created_by=teacher.id, difficulty="easy")
        p2 = Problem(problem_code="PRJ2", visibility="org_only", status="published", origin_org_id=org.id, created_by=teacher.id, difficulty="easy")
        db.add_all([p1, p2])
        db.flush()

        contest = Contest(
            org_id=org.id,
            title="Finalized Rejudge Contest",
            created_by=teacher.id,
            scoring_mode="icpc",
            enrollment_mode="org_open",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            finalized_at=now - dt.timedelta(minutes=30),
        )
        db.add(contest)
        db.flush()
        db.add_all(
            [
                ContestProblem(contest_id=contest.id, problem_id=p1.id, org_id=org.id, label="A", sort_order=0, max_score=100, wrong_penalty=20),
                ContestProblem(contest_id=contest.id, problem_id=p2.id, org_id=org.id, label="B", sort_order=1, max_score=100, wrong_penalty=20),
                ContestParticipant(
                    contest_id=contest.id,
                    org_id=org.id,
                    user_id=stu.id,
                    enrolled_via="self",
                    participation_status="active",
                    submission_count=2,
                    score=2,
                    solved_count=2,
                    penalty=30,
                    final_rank=1,
                    total_participants=1,
                    final_score=2,
                    is_finalized=True,
                    finalized_at=contest.finalized_at,
                ),
            ]
        )
        sub1 = Submission(
            org_id=org.id,
            user_id=stu.id,
            problem_id=p1.id,
            judge_job_id="sub_rj_" + "a" * 32,
            context_type="contest",
            context_id=contest.id,
            language="cpp20",
            bundle_id="b-1",
            bundle_version=1,
            status="pending",
            verdict=None,
            is_terminal=False,
            created_at=now - dt.timedelta(hours=2, minutes=50),
        )
        sub2 = Submission(
            org_id=org.id,
            user_id=stu.id,
            problem_id=p2.id,
            judge_job_id="sub_rj_" + "b" * 32,
            context_type="contest",
            context_id=contest.id,
            language="cpp20",
            bundle_id="b-2",
            bundle_version=1,
            status="pending",
            verdict=None,
            is_terminal=False,
            created_at=now - dt.timedelta(hours=2, minutes=40),
        )
        db.add_all([sub1, sub2])
        db.flush()
        db.add_all(
            [
                SubmissionDetail(submission_id=sub1.id, source_code="int main(){}"),
                SubmissionDetail(submission_id=sub2.id, source_code="int main(){}"),
            ]
        )
        db.commit()
        org_id = org.id
        stu_username = stu.username

    apply_submission_result(
        SessionLocal,
        fake_redis,  # type: ignore[arg-type]
        JudgeResultEvent(
            schema_version="1.0",
            job_id="sub_rj_" + "a" * 32,
            seq=1,
            event_type="finished",
            is_final=True,
            verdict="WA",
            error=None,
            compile=None,
            summary=JobSummaryData(raw_score=0, max_score=100, time_ms=10, memory_kb=1024),
            exit_code=0,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
        ),
        clock=lambda: now,
    )

    with SessionLocal() as db:
        org_row = db.get(Organization, org_id)
        stu_row = db.query(User).filter(User.username == stu_username).one()
        assert org_row is not None
        mid_prof, _ = get_profile_analytics(
            db,
            ctx=_make_ctx(stu_row, org_row),
            username=stu_username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert mid_prof.contest_history[0].final_score == 2
        assert mid_prof.contest_history[0].solved_count == 2
        assert mid_prof.contest_history[0].penalty == 30
        assert mid_prof.contest_history[0].final_rank == 1

        built_mid = build_org_export_zip_atomic(
            db,
            org=org_row,
            public_id="exp-mid-rj",
            exports_dir=tmp_path / "exports",
            assets_dir=tmp_path / "assets",
            testcases_dir=tmp_path / "tc",
        )
        with zipfile.ZipFile(tmp_path / "exports" / built_mid.file_rel_path, "r") as zf:
            c_doc = json.loads(zf.read("contests.json").decode("utf-8"))[0]
            assert c_doc["participants"][0]["final_score"] == 2
            assert c_doc["participants"][0]["score"] == 2
            assert c_doc["participants"][0]["solved_count"] == 2
            assert c_doc["participants"][0]["penalty"] == 30

    apply_submission_result(
        SessionLocal,
        fake_redis,  # type: ignore[arg-type]
        JudgeResultEvent(
            schema_version="1.0",
            job_id="sub_rj_" + "b" * 32,
            seq=1,
            event_type="finished",
            is_final=True,
            verdict="AC",
            error=None,
            compile=None,
            summary=JobSummaryData(raw_score=100, max_score=100, time_ms=10, memory_kb=1024),
            exit_code=0,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
        ),
        clock=lambda: now,
    )

    with SessionLocal() as db:
        org_row = db.get(Organization, org_id)
        stu_row = db.query(User).filter(User.username == stu_username).one()
        assert org_row is not None
        final_prof, _ = get_profile_analytics(
            db,
            ctx=_make_ctx(stu_row, org_row),
            username=stu_username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert final_prof.contest_history[0].final_score == 1
        assert final_prof.contest_history[0].solved_count == 1
        assert final_prof.contest_history[0].penalty == 20
        assert final_prof.contest_history[0].final_rank == 1


def test_expired_hard_deadline_assignments_do_not_crowd_out_upcoming_dashboard_assignments() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with Session(engine) as db:
        org = Organization(name="Org H", slug="org-h", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()

        teacher = User(org_id=org.id, username="t_hw", display_name="T HW", password_hash="x", role="teacher", status="active")
        stu = User(org_id=org.id, username="s_hw", display_name="S HW", password_hash="x", role="student", status="active")
        cls = Classroom(org_id=org.id, name="Class H", status="active")
        db.add_all([teacher, stu, cls])
        db.flush()
        prob = Problem(problem_code="PHW1", visibility="org_only", status="published", origin_org_id=org.id, created_by=teacher.id, difficulty="easy")
        db.add(prob)
        db.flush()
        db.add(ClassStudent(class_id=cls.id, student_id=stu.id, org_id=org.id))

        for idx in range(12):
            old_asgn = Assignment(
                org_id=org.id,
                title=f"Expired Hard HW #{idx}",
                created_by=teacher.id,
                status="published",
                published_at=now - dt.timedelta(days=30 - idx),
                due_at=now - dt.timedelta(days=20 - idx),
                hard_deadline=True,
            )
            db.add(old_asgn)
            db.flush()
            db.add_all(
                [
                    AssignmentProblem(assignment_id=old_asgn.id, problem_id=prob.id, sort_order=0),
                    AssignmentTarget(assignment_id=old_asgn.id, org_id=org.id, target_type="class", class_id=cls.id),
                ]
            )

        tomorrow_asgn = Assignment(
            org_id=org.id,
            title="Tomorrow Due HW",
            created_by=teacher.id,
            status="published",
            published_at=now - dt.timedelta(hours=1),
            due_at=now + dt.timedelta(days=1),
            hard_deadline=True,
        )
        db.add(tomorrow_asgn)
        db.flush()
        db.add_all(
            [
                AssignmentProblem(assignment_id=tomorrow_asgn.id, problem_id=prob.id, sort_order=0),
                AssignmentTarget(assignment_id=tomorrow_asgn.id, org_id=org.id, target_type="class", class_id=cls.id),
            ]
        )
        db.commit()

        dash = build_dashboard_home(db, ctx=_make_ctx(stu, org), fortune_secret_salt="salt", now_utc=now)
        assert len(dash.upcoming_assignments) == 10
        assert dash.upcoming_assignments[0].assignment_id == tomorrow_asgn.id
        assert dash.upcoming_assignments[0].title == "Tomorrow Due HW"


def test_partial_class_teacher_cannot_view_other_class_student_proctor_alerts_in_multiclass_exam() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    fake_redis = _FakeVersionedRedis()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with Session(engine) as db:
        org = Organization(name="Org MC", slug="org-mc", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()

        t_a = User(org_id=org.id, username="t_mc_a", display_name="Teacher A", password_hash="x", role="teacher", status="active")
        t_b = User(org_id=org.id, username="t_mc_b", display_name="Teacher B", password_hash="x", role="teacher", status="active")
        stu_ab = User(org_id=org.id, username="stu_mc_ab", display_name="Student AB", password_hash="x", role="student", status="active")
        stu_ac = User(org_id=org.id, username="stu_mc_ac", display_name="Student AC", password_hash="x", role="student", status="active")
        db.add_all([t_a, t_b, stu_ab, stu_ac])
        db.flush()

        cls_a = Classroom(org_id=org.id, name="Class A", status="active")
        cls_b = Classroom(org_id=org.id, name="Class B", status="active")
        cls_c = Classroom(org_id=org.id, name="Class C", status="active")
        db.add_all([cls_a, cls_b, cls_c])
        db.flush()
        db.add_all(
            [
                ClassTeacher(class_id=cls_a.id, teacher_id=t_a.id, org_id=org.id, is_lead=True),
                ClassTeacher(class_id=cls_c.id, teacher_id=t_a.id, org_id=org.id, is_lead=True),
                ClassTeacher(class_id=cls_b.id, teacher_id=t_b.id, org_id=org.id, is_lead=True),
                ClassStudent(class_id=cls_a.id, student_id=stu_ab.id, org_id=org.id),
                ClassStudent(class_id=cls_b.id, student_id=stu_ab.id, org_id=org.id),
                ClassStudent(class_id=cls_a.id, student_id=stu_ac.id, org_id=org.id),
                ClassStudent(class_id=cls_c.id, student_id=stu_ac.id, org_id=org.id),
            ]
        )

        exam_bc = Contest(
            org_id=org.id,
            title="Multi-Class BC Exam",
            created_by=t_b.id,
            scoring_mode="oi",
            enrollment_mode="classes",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            is_exam_mode=True,
            hide_standings_from_students=True,
            disclose_exam_rank_to_students=False,
            lock_workspace_tree=True,
            single_device_lock=True,
            finalized_at=now - dt.timedelta(minutes=30),
        )
        db.add(exam_bc)
        db.flush()
        db.add_all(
            [
                ContestTargetClass(contest_id=exam_bc.id, class_id=cls_b.id, org_id=org.id),
                ContestTargetClass(contest_id=exam_bc.id, class_id=cls_c.id, org_id=org.id),
                ContestParticipant(
                    contest_id=exam_bc.id,
                    org_id=org.id,
                    user_id=stu_ab.id,
                    enrolled_via="class",
                    participation_status="active",
                    submission_count=1,
                    score=100,
                    solved_count=1,
                    penalty=0,
                    final_rank=1,
                    total_participants=2,
                    final_score=100,
                    is_finalized=True,
                    finalized_at=exam_bc.finalized_at,
                    proctor_alerts_json=[
                        {
                            "switched_at": "2026-12-05T10:15:00Z",
                            "old_ip": "203.0.113.11",
                            "new_ip": "203.0.113.22",
                            "acknowledged_by": None,
                            "acknowledged_at": None,
                        }
                    ],
                ),
                ContestParticipant(
                    contest_id=exam_bc.id,
                    org_id=org.id,
                    user_id=stu_ac.id,
                    enrolled_via="class",
                    participation_status="active",
                    submission_count=1,
                    score=80,
                    solved_count=1,
                    penalty=0,
                    final_rank=2,
                    total_participants=2,
                    final_score=80,
                    is_finalized=True,
                    finalized_at=exam_bc.finalized_at,
                    proctor_alerts_json=[
                        {
                            "switched_at": "2026-12-05T10:20:00Z",
                            "old_ip": "203.0.113.33",
                            "new_ip": "203.0.113.44",
                            "acknowledged_by": None,
                            "acknowledged_at": None,
                        }
                    ],
                ),
            ]
        )
        db.commit()

        ta_ab, _ = get_profile_analytics(
            db,
            ctx=_make_ctx(t_a, org),
            username=stu_ab.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert ta_ab.exam_proctor_alerts == []
        assert "203.0.113.11" not in ta_ab.model_dump_json()
        assert "203.0.113.22" not in ta_ab.model_dump_json()
        assert ta_ab.contest_history[0].proctor_alert_count is None
        assert ta_ab.contest_history[0].rank_hidden is True
        assert ta_ab.contest_history[0].final_rank is None
        assert ta_ab.contest_history[0].percentile is None
        assert ta_ab.percentile_trend == []

        ta_ac, _ = get_profile_analytics(
            db,
            ctx=_make_ctx(t_a, org),
            username=stu_ac.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert ta_ac.exam_proctor_alerts is not None
        assert len(ta_ac.exam_proctor_alerts) == 1
        assert ta_ac.exam_proctor_alerts[0].old_ip == "203.0.113.33"
        assert ta_ac.contest_history[0].proctor_alert_count == 1
        assert ta_ac.contest_history[0].rank_hidden is False
        assert ta_ac.contest_history[0].final_rank == 2


def test_org_suspend_during_rejudge_dispatch_preserves_finalized_snapshot_while_inflight(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from sqlalchemy.orm import sessionmaker

    from app.core.config import Settings
    from app.models.submission import SubmissionDetail
    from app.modules.contests.rejudge import (
        REJUDGE_PENDING_ORGS_KEY,
        contest_rejudge_pending_key,
        drain_contest_rejudge_queues_once,
    )

    class _DispatchFakeRedis(_FakeVersionedRedis):
        def __init__(self) -> None:
            super().__init__()
            self.sets: dict[str, set[str]] = {}
            self.lists: dict[str, list[str]] = {}

        def smembers(self, key: str) -> set[str]:
            return set(self.sets.get(key, set()))

        def sadd(self, key: str, *members: str) -> int:
            s = self.sets.setdefault(key, set())
            before = len(s)
            s.update(str(m) for m in members)
            return len(s) - before

        def srem(self, key: str, *members: str) -> int:
            s = self.sets.setdefault(key, set())
            removed = 0
            for m in members:
                if str(m) in s:
                    s.remove(str(m))
                    removed += 1
            return removed

        def rpush(self, key: str, *values: str) -> int:
            lst = self.lists.setdefault(key, [])
            lst.extend(str(v) for v in values)
            return len(lst)

        def lpush(self, key: str, *values: str) -> int:
            lst = self.lists.setdefault(key, [])
            for v in values:
                lst.insert(0, str(v))
            return len(lst)

        def lindex(self, key: str, idx: int) -> str | None:
            lst = self.lists.get(key, [])
            return lst[idx] if -len(lst) <= idx < len(lst) else None

        def lpop(self, key: str) -> str | None:
            lst = self.lists.get(key, [])
            return lst.pop(0) if lst else None

        def lrange(self, key: str, start: int, end: int) -> list[str]:
            lst = self.lists.get(key, [])
            if end == -1:
                return list(lst[start:])
            return list(lst[start : end + 1])

        def llen(self, key: str) -> int:
            return len(self.lists.get(key, []))

        def eval(self, script: str, numkeys: int, *args: object) -> object:
            keys = [str(a) for a in args[:numkeys]]
            argv = [str(a) for a in args[numkeys:]]
            if "ZADD" in script or "ZCARD" in script or "ZREMRANGEBYSCORE" in script:
                return [1, 1]
            if "ZREM" in script:
                return 1
            if "LLEN" in script and "SREM" in script:
                if not self.lists.get(keys[0]):
                    self.srem(keys[1], argv[0])
                    return 1
                return 0
            if "LRANGE" in script and "DEL" in script:
                items = list(self.lists.pop(keys[0], []))
                self.srem(keys[1], argv[0])
                return items
            return super().eval(script, numkeys, *args)

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, future=True)
    fake_redis = _DispatchFakeRedis()
    now = dt.datetime(2026, 12, 5, 12, 0, 0)

    with SessionLocal() as db:
        org = Organization(name="Org Susp", slug="org-susp", timezone="Asia/Shanghai", status="suspended")
        db.add(org)
        db.flush()

        teacher = User(org_id=org.id, username="t_susp", display_name="T Susp", password_hash="x", role="teacher", status="active")
        stu = User(org_id=org.id, username="s_susp", display_name="S Susp", password_hash="x", role="student", status="active")
        db.add_all([teacher, stu])
        db.flush()

        p1 = Problem(problem_code="PS1", visibility="org_only", status="published", origin_org_id=org.id, created_by=teacher.id, difficulty="easy")
        p2 = Problem(problem_code="PS2", visibility="org_only", status="published", origin_org_id=org.id, created_by=teacher.id, difficulty="easy")
        db.add_all([p1, p2])
        db.flush()

        contest = Contest(
            org_id=org.id,
            title="Suspended Rejudge Contest",
            created_by=teacher.id,
            scoring_mode="icpc",
            enrollment_mode="org_open",
            status="finalized",
            start_at=now - dt.timedelta(hours=3),
            end_at=now - dt.timedelta(hours=1),
            finalized_at=now - dt.timedelta(minutes=30),
        )
        db.add(contest)
        db.flush()
        db.add_all(
            [
                ContestProblem(contest_id=contest.id, problem_id=p1.id, org_id=org.id, label="A", sort_order=0, max_score=100, wrong_penalty=20),
                ContestProblem(contest_id=contest.id, problem_id=p2.id, org_id=org.id, label="B", sort_order=1, max_score=100, wrong_penalty=20),
                ContestParticipant(
                    contest_id=contest.id,
                    org_id=org.id,
                    user_id=stu.id,
                    enrolled_via="self",
                    participation_status="active",
                    submission_count=2,
                    score=2,
                    solved_count=2,
                    penalty=30,
                    final_rank=1,
                    total_participants=1,
                    final_score=2,
                    is_finalized=True,
                    finalized_at=contest.finalized_at,
                ),
            ]
        )
        sub_inflight = Submission(
            org_id=org.id,
            user_id=stu.id,
            problem_id=p1.id,
            judge_job_id="sub_rj_" + "c" * 32,
            context_type="contest",
            context_id=contest.id,
            language="cpp20",
            bundle_id="b-1",
            bundle_version=1,
            status="judging",
            verdict=None,
            is_terminal=False,
            created_at=now - dt.timedelta(hours=2, minutes=50),
        )
        sub_queued = Submission(
            org_id=org.id,
            user_id=stu.id,
            problem_id=p2.id,
            judge_job_id="sub_rj_" + "d" * 32,
            context_type="contest",
            context_id=contest.id,
            language="cpp20",
            bundle_id="b-2",
            bundle_version=1,
            status="pending",
            verdict=None,
            is_terminal=False,
            created_at=now - dt.timedelta(hours=2, minutes=40),
        )
        db.add_all([sub_inflight, sub_queued])
        db.flush()
        db.add_all(
            [
                SubmissionDetail(submission_id=sub_inflight.id, source_code="int main(){}"),
                SubmissionDetail(submission_id=sub_queued.id, source_code="int main(){}"),
            ]
        )
        db.commit()

        descriptor = json.dumps(
            {
                "submission_id": sub_queued.id,
                "contest_id": contest.id,
                "org_id": org.id,
                "problem_id": p2.id,
                "judge_job_id": sub_queued.judge_job_id,
                "previous_snapshot": {
                    "judge_job_id": "sub_" + "9" * 32,
                    "bundle_id": "b-2",
                    "bundle_version": 1,
                    "status": "finished",
                    "verdict": "AC",
                    "time_ms": 10,
                    "memory_kb": 1024,
                    "raw_score": 100,
                    "max_score": 100,
                    "passed_cases": 1,
                    "total_cases": 1,
                    "is_terminal": True,
                    "finished_at": (now - dt.timedelta(hours=2, minutes=39)).isoformat(),
                },
            }
        )
        fake_redis.rpush(contest_rejudge_pending_key(org.id), descriptor)
        fake_redis.sadd(REJUDGE_PENDING_ORGS_KEY, str(org.id))
        org_id = org.id
        stu_username = stu.username

    worker_ctx = SimpleNamespace(
        session_factory=SessionLocal,
        redis_clients=SimpleNamespace(cache=fake_redis, mq=fake_redis),
        settings=Settings(
            mysql_password="x",
            redis_cache_password="x",
            redis_mq_password="x",
            session_secret_salt="x" * 32,
            fortune_secret_salt="y" * 32,
        ),
    )
    drain_contest_rejudge_queues_once(worker_ctx)  # type: ignore[arg-type]

    with SessionLocal() as db:
        org_row = db.get(Organization, org_id)
        stu_row = db.query(User).filter(User.username == stu_username).one()
        assert org_row is not None
        prof, _ = get_profile_analytics(
            db,
            ctx=_make_ctx(stu_row, org_row),
            username=stu_username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert prof.contest_history[0].final_score == 2
        assert prof.contest_history[0].solved_count == 2
        assert prof.contest_history[0].penalty == 30
        assert prof.contest_history[0].final_rank == 1

        built = build_org_export_zip_atomic(
            db,
            org=org_row,
            public_id="exp-susp-rj",
            exports_dir=tmp_path / "exports",
            assets_dir=tmp_path / "assets",
            testcases_dir=tmp_path / "tc",
        )
        with zipfile.ZipFile(tmp_path / "exports" / built.file_rel_path, "r") as zf:
            c_doc = json.loads(zf.read("contests.json").decode("utf-8"))[0]
            assert c_doc["participants"][0]["final_score"] == 2
            assert c_doc["participants"][0]["score"] == 2
            assert c_doc["participants"][0]["solved_count"] == 2
            assert c_doc["participants"][0]["penalty"] == 30
