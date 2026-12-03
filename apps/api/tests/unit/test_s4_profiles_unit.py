from __future__ import annotations

import csv
import datetime as dt
import io

import pytest
from pydantic import ValidationError

from app.modules.profiles.domain import (
    AttendanceEntryData,
    ClassSeed,
    CsvRecentSubmissionRow,
    TopicMasteryCount,
    TopicTagNode,
    build_heatmap_365d,
    iter_student_summary_report_csv,
    profile_analytics_cache_key,
    roll_up_topic_tag_mastery,
    safe_csv_filename_slug,
    summarize_attendance_entries,
    validate_avatar_url,
    validate_bio,
)
from app.modules.profiles.schemas import SelfProfileUpdateRequest


def test_validate_avatar_url_allows_safe_http_https_and_assets() -> None:
    assert validate_avatar_url(None) is None
    assert validate_avatar_url("   ") is None
    assert (
        validate_avatar_url("https://cdn.example.com/avatars/u1.png")
        == "https://cdn.example.com/avatars/u1.png"
    )
    assert (
        validate_avatar_url("http://assets.internal/img/a.jpg")
        == "http://assets.internal/img/a.jpg"
    )
    assert (
        validate_avatar_url("/api/v1/assets/550e8400-e29b-41d4-a716-446655440000")
        == "/api/v1/assets/550e8400-e29b-41d4-a716-446655440000"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:image/png;base64,AAAA",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "//evil.example.com/x.png",
        "/api/v1/assets/../secrets",
        "/other/path.png",
        "https://user:pass@example.com/a.png",
        "https://example.com/has space.png",
        "https://example.com/" + ("a" * 510),
    ],
)
def test_validate_avatar_url_rejects_unsafe_inputs(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_avatar_url(bad_url)


def test_validate_bio_enforces_200_char_limit_and_sanitizes_blanks() -> None:
    assert validate_bio(None) is None
    assert validate_bio("   ") is None
    assert validate_bio("  OI learner & DP fan  ") == "OI learner & DP fan"
    assert validate_bio("a" * 200) == "a" * 200
    with pytest.raises(ValueError, match="200"):
        validate_bio("a" * 201)
    with pytest.raises(ValueError, match="control"):
        validate_bio("bad\x00bio")


@pytest.mark.parametrize(
    "locked_payload",
    [
        {"username": "hijacked"},
        {"display_name": "Hacked Name"},
        {"role": "super_admin"},
        {"org_id": 99},
        {"status": "disabled"},
        {"class_ids": [1, 2]},
        {"classes": [{"id": 1}]},
        {"bio": "valid", "username": "sneaky"},
    ],
)
def test_self_profile_request_rejects_locked_fields(locked_payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SelfProfileUpdateRequest.model_validate(locked_payload)


def test_build_heatmap_365d_respects_org_timezone_and_window() -> None:
    today_shanghai = dt.date(2026, 12, 3)
    timestamps = [
        dt.datetime(2026, 12, 2, 16, 30, 0),
        dt.datetime(2026, 12, 2, 15, 30, 0),
        dt.datetime(2026, 12, 3, 2, 0, 0),
        dt.datetime(2025, 12, 3, 0, 0, 0),
    ]
    counts, start_date, end_date, total = build_heatmap_365d(
        timestamps,
        timezone_name="Asia/Shanghai",
        today_local=today_shanghai,
    )
    assert start_date == dt.date(2025, 12, 4)
    assert end_date == dt.date(2026, 12, 3)
    assert counts == {"2026-12-02": 1, "2026-12-03": 2}
    assert total == 3

    counts_ny, _, _, total_ny = build_heatmap_365d(
        [dt.datetime(2026, 12, 3, 2, 0, 0)],
        timezone_name="America/New_York",
        today_local=dt.date(2026, 12, 3),
    )
    assert counts_ny == {"2026-12-02": 1}
    assert total_ny == 1


def test_roll_up_topic_tag_mastery_deduplicates_child_tags_per_category() -> None:
    tags = [
        TopicTagNode(id=1, parent_id=None, slug="dp", name="Dynamic Programming", sort_order=1),
        TopicTagNode(id=2, parent_id=1, slug="knapsack", name="Knapsack DP", sort_order=1),
        TopicTagNode(id=3, parent_id=1, slug="tree-dp", name="Tree DP", sort_order=2),
        TopicTagNode(id=4, parent_id=None, slug="graph", name="Graph Theory", sort_order=2),
        TopicTagNode(id=5, parent_id=4, slug="shortest-path", name="Shortest Path", sort_order=1),
    ]
    pairs = [
        (100, 2),
        (100, 3),
        (101, 1),
        (102, 5),
    ]
    mastery = roll_up_topic_tag_mastery(tags, pairs)
    assert mastery == [
        TopicMasteryCount(category_id=1, slug="dp", name="Dynamic Programming", solved_count=2),
        TopicMasteryCount(category_id=4, slug="graph", name="Graph Theory", solved_count=1),
    ]


def test_summarize_attendance_entries_rate_and_class_scoping() -> None:
    classes = [
        ClassSeed(id=10, name="Class A", status="active"),
        ClassSeed(id=20, name="Class B", status="active"),
    ]
    entries = [
        AttendanceEntryData(
            session_id=1,
            class_id=10,
            class_name="Class A",
            session_title="S1",
            local_date="2026-12-01",
            opens_at="2026-12-01T01:00:00",
            status="present",
            checked_in_at="2026-12-01T01:01:00",
            note=None,
        ),
        AttendanceEntryData(
            session_id=2,
            class_id=10,
            class_name="Class A",
            session_title="S2",
            local_date="2026-12-02",
            opens_at="2026-12-02T01:00:00",
            status="excused",
            checked_in_at=None,
            note="Sick leave",
        ),
        AttendanceEntryData(
            session_id=3,
            class_id=10,
            class_name="Class A",
            session_title="S3",
            local_date="2026-12-03",
            opens_at="2026-12-03T01:00:00",
            status="absent",
            checked_in_at=None,
            note=None,
        ),
        AttendanceEntryData(
            session_id=4,
            class_id=20,
            class_name="Class B",
            session_title="B1",
            local_date="2026-12-03",
            opens_at="2026-12-03T03:00:00",
            status="excused",
            checked_in_at=None,
            note="Excused",
        ),
    ]

    overall, by_class, calendar = summarize_attendance_entries(
        entries,
        classes,
        allowed_class_ids={10},
        selected_class_id=None,
    )
    assert len(by_class) == 1
    assert by_class[0].class_id == 10
    assert overall.present == 1
    assert overall.excused == 1
    assert overall.absent == 1
    assert overall.total_sessions == 3
    assert overall.attendance_rate == pytest.approx(0.5)
    assert len(calendar) == 3

    only_excused, _, cal_b = summarize_attendance_entries(
        entries,
        classes,
        allowed_class_ids=None,
        selected_class_id=20,
    )
    assert only_excused.excused == 1
    assert only_excused.total_sessions == 1
    assert only_excused.attendance_rate is None
    assert len(cal_b) == 1


def test_student_summary_report_csv_neutralizes_formula_injection() -> None:
    overall, by_class, _ = summarize_attendance_entries(
        [],
        [ClassSeed(id=1, name="=CMD('calc')", status="active")],
        allowed_class_ids=None,
        selected_class_id=None,
    )
    raw_csv = "".join(
        iter_student_summary_report_csv(
            username="alice",
            display_name="+SUM(A1:A2)",
            org_name="@OrgEvil",
            org_timezone="Asia/Shanghai",
            preferred_language="cpp20",
            enrolled_class_names=["=CMD('calc')"],
            attendance_summary=overall,
            by_class=by_class,
            distinct_ac_count=2,
            attempted_count=1,
            easy_ac=1,
            medium_ac=1,
            hard_ac=0,
            total_submissions_365d=4,
            daily_checkin_total=3,
            daily_checkin_streak=2,
            topic_mastery=[TopicMasteryCount(1, "dp", "-DP", 2)],
            recent_submissions=[
                CsvRecentSubmissionRow(
                    submission_id=10,
                    problem_code="P1001",
                    problem_title="=HYPERLINK(\"http://evil\")",
                    language="cpp20",
                    verdict="AC",
                    raw_score=100,
                    max_score=100,
                    time_ms=10,
                    memory_kb=512,
                    created_at="2026-12-03T01:00:00",
                )
            ],
        )
    )
    rows = list(csv.reader(io.StringIO(raw_csv)))
    flat_values = [cell for row in rows for cell in row]
    assert "'+SUM(A1:A2)" in flat_values
    assert "'@OrgEvil" in flat_values
    assert "'=CMD('calc')" in flat_values
    assert "'-DP" in flat_values
    assert "'=HYPERLINK(\"http://evil\")" in flat_values
    assert "—" in flat_values
    assert profile_analytics_cache_key(7) == "profile:analytics:7"
    assert safe_csv_filename_slug("../evil/user!") == "evil_user"


class _FakeVersionedRedis:
    """In-memory stand-in matching the Redis MGET + Lua CAS/invalidation semantics."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.write_attempts: list[bool] = []
        self.fail_reads = False

    def mget(self, *keys: str) -> list[str | None]:
        if self.fail_reads:
            raise RuntimeError("simulated redis read failure")
        return [self.store.get(k) for k in keys]

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def eval(self, script: str, numkeys: int, *args: object) -> object:
        keys = [str(a) for a in args[:numkeys]]
        argv = [str(a) for a in args[numkeys:]]
        if "init_ver" in script:
            if self.fail_reads:
                raise RuntimeError("redis down")
            ver_key, data_key = keys[0], keys[1]
            init_ver = argv[0]
            data = self.store.get(data_key)
            ver = self.store.get(ver_key)
            if not ver:
                ver = init_ver
                self.store[ver_key] = ver
            return [ver, data]
        if "expected_ver" in script:
            ver_key, data_key = keys[0], keys[1]
            expected_ver, payload = argv[0], argv[1]
            current_ver = self.store.get(ver_key)
            if not current_ver or current_ver != expected_ver:
                self.write_attempts.append(False)
                return 0
            self.store[data_key] = payload
            self.write_attempts.append(True)
            return 1

        new_ver = argv[0]
        total_deleted = 0
        for idx in range(0, len(keys), 2):
            ver_key, data_key = keys[idx], keys[idx + 1]
            self.store[ver_key] = new_ver
            if data_key in self.store:
                del self.store[data_key]
                total_deleted += 1
        return total_deleted


def _make_auth_ctx(
    user: object,
    *,
    org_name: str | None = None,
    acting_org: object | None = None,
) -> object:
    from app.modules.auth.types import ActingOrg, ActorUser, AuthContext, OrgStatus, Role, UserStatus

    actor = ActorUser(
        id=int(getattr(user, "id")),
        org_id=getattr(user, "org_id"),
        org_name=org_name,
        username=str(getattr(user, "username")),
        display_name=str(getattr(user, "display_name")),
        role=Role(str(getattr(user, "role"))),
        status=UserStatus(str(getattr(user, "status"))),
        must_change_password=False,
        avatar_url=getattr(user, "avatar_url", None),
        preferred_language=str(getattr(user, "preferred_language", "cpp20")),
        bio=getattr(user, "bio", None),
    )
    resolved_acting = None
    effective_org_id = actor.org_id
    if acting_org is not None:
        resolved_acting = ActingOrg(
            id=int(getattr(acting_org, "id")),
            name=str(getattr(acting_org, "name")),
            slug=str(getattr(acting_org, "slug")),
            timezone=str(getattr(acting_org, "timezone")),
            status=OrgStatus(str(getattr(acting_org, "status"))),
        )
        effective_org_id = resolved_acting.id
    return AuthContext(
        actor_user=actor,
        effective_org_id=effective_org_id,
        is_acting_org=resolved_acting is not None,
        session_id="unit-sess",
        acting_org=resolved_acting,
    )


def test_cross_org_org_only_title_masked_in_profile_dashboard_and_csv() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.models import Base
    from app.models.classroom import Classroom, ClassStudent, ClassTeacher
    from app.models.org_user import Organization, User
    from app.models.problem import Problem, ProblemStatement
    from app.models.submission import Submission, SubmissionDetail, UserProblemStatus
    from app.modules.homepages.service import build_dashboard_home
    from app.modules.problems.service import (
        REDACTED_PROBLEM_TITLE,
        can_view_problem,
        resolve_submission_problem_title,
    )
    from app.modules.profiles.service import (
        build_student_report_csv_stream,
        get_profile_analytics,
    )

    assert resolve_submission_problem_title("Real Title", can_view_statement=True) == "Real Title"
    assert (
        resolve_submission_problem_title("Real Title", can_view_statement=False)
        == REDACTED_PROBLEM_TITLE
    )

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    fake_redis = _FakeVersionedRedis()
    secret_title = "Confidential Org A Olympiad Final Title"

    with Session(engine) as db:
        org_a = Organization(name="Org A", slug="org-a", timezone="Asia/Shanghai", status="active")
        org_b = Organization(name="Org B", slug="org-b", timezone="Asia/Shanghai", status="active")
        db.add_all([org_a, org_b])
        db.flush()

        sa = User(org_id=None, username="sa", display_name="SA", password_hash="x", role="super_admin", status="active")
        ta = User(org_id=org_a.id, username="ta", display_name="TA", password_hash="x", role="teacher", status="active")
        oa_b = User(org_id=org_b.id, username="oab", display_name="OAB", password_hash="x", role="org_admin", status="active")
        tb = User(org_id=org_b.id, username="tb", display_name="TB", password_hash="x", role="teacher", status="active")
        sb = User(org_id=org_b.id, username="sb", display_name="SB", password_hash="x", role="student", status="active")
        db.add_all([sa, ta, oa_b, tb, sb])
        db.flush()

        cls_b = Classroom(org_id=org_b.id, name="Class B", status="active")
        db.add(cls_b)
        db.flush()
        db.add_all(
            [
                ClassTeacher(class_id=cls_b.id, teacher_id=tb.id, org_id=org_b.id, is_lead=True),
                ClassStudent(class_id=cls_b.id, student_id=sb.id, org_id=org_b.id),
            ]
        )

        prob = Problem(
            problem_code="P2001",
            visibility="platform_public",
            status="published",
            origin_org_id=None,
            created_by=sa.id,
            difficulty="medium",
        )
        db.add(prob)
        db.flush()
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="en",
                title=secret_title,
                description_md="secret",
                input_format_md="",
                output_format_md="",
                constraints_and_hints_md="",
                samples_json=[],
            )
        )
        now = dt.datetime(2026, 12, 3, 10, 0, 0)
        sub = Submission(
            org_id=org_b.id,
            user_id=sb.id,
            problem_id=prob.id,
            judge_job_id="sub_" + "c" * 32,
            context_type="practice",
            language="cpp20",
            bundle_id=f"prob-{prob.id}",
            bundle_version=1,
            status="finished",
            verdict="AC",
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
            created_at=now,
            finished_at=now,
        )
        db.add(sub)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub.id, source_code="int main(){}"))
        db.add(
            UserProblemStatus(
                user_id=sb.id,
                problem_id=prob.id,
                org_id=org_b.id,
                status="ac",
                attempt_count=1,
                first_ac_at=now,
                updated_at=now,
            )
        )
        db.commit()

        ctx_sb = _make_auth_ctx(sb, org_name=org_b.name)
        ctx_tb = _make_auth_ctx(tb, org_name=org_b.name)
        ctx_oab = _make_auth_ctx(oa_b, org_name=org_b.name)
        ctx_ta = _make_auth_ctx(ta, org_name=org_a.name)
        ctx_sa_acting_b = _make_auth_ctx(sa, acting_org=org_b)

        # Warm the Redis cache while the problem is still platform_public.
        before_prof, hit_before = get_profile_analytics(
            db,
            ctx=ctx_sb,  # type: ignore[arg-type]
            username=sb.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit_before is False
        assert before_prof.recent_submissions[0].can_view_problem_statement is True
        assert before_prof.recent_submissions[0].problem_title == secret_title

        # Change visibility from platform_public -> org_only owned by Org A.
        prob.visibility = "org_only"
        prob.origin_org_id = org_a.id
        db.commit()

        assert can_view_problem(ctx_ta, prob) is True  # type: ignore[arg-type]
        assert can_view_problem(ctx_sb, prob) is False  # type: ignore[arg-type]
        assert can_view_problem(ctx_tb, prob) is False  # type: ignore[arg-type]
        assert can_view_problem(ctx_oab, prob) is False  # type: ignore[arg-type]
        assert can_view_problem(ctx_sa_acting_b, prob) is False  # type: ignore[arg-type]

        # Even on a warm profile cache HIT, Org B viewers and Super Admin acting as Org B
        # must see can_view_problem_statement=False and the redacted title.
        for viewer_ctx in (ctx_sb, ctx_tb, ctx_oab, ctx_sa_acting_b):
            prof, cache_hit = get_profile_analytics(
                db,
                ctx=viewer_ctx,  # type: ignore[arg-type]
                username=sb.username,
                redis_cache=fake_redis,  # type: ignore[arg-type]
                now_utc=now,
            )
            assert cache_hit is True
            row = prof.recent_submissions[0]
            assert row.can_view_problem_statement is False
            assert row.problem_title == REDACTED_PROBLEM_TITLE
            assert secret_title not in prof.model_dump_json()

        # Single-student CSV export inherits redacted title for teacher & org admin in Org B.
        for manager_ctx in (ctx_tb, ctx_oab):
            _slug, stream = build_student_report_csv_stream(
                db,
                ctx=manager_ctx,  # type: ignore[arg-type]
                username=sb.username,
                redis_cache=fake_redis,  # type: ignore[arg-type]
                now_utc=now,
            )
            csv_text = "".join(stream)
            assert REDACTED_PROBLEM_TITLE in csv_text
            assert secret_title not in csv_text

        # Dashboard recent submissions must also redact the title.
        dash = build_dashboard_home(
            db,
            ctx=ctx_sb,  # type: ignore[arg-type]
            fortune_secret_salt="unit-salt",
            now_utc=now,
        )
        assert dash.recent_submissions[0].can_view_problem_statement is False
        assert dash.recent_submissions[0].problem_title == REDACTED_PROBLEM_TITLE
        assert secret_title not in dash.model_dump_json()


def test_profile_cache_versioned_cas_prevents_stale_repopulation_and_fails_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    import app.modules.profiles.service as prof_svc
    from app.models import Base
    from app.models.org_user import Organization, User
    from app.modules.profiles.cache import (
        invalidate_profile_analytics_cache,
        profile_analytics_cache_version_key,
    )

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    fake_redis = _FakeVersionedRedis()
    now = dt.datetime(2026, 12, 3, 12, 0, 0)

    with Session(engine) as db:
        org = Organization(name="Race Org", slug="race-org", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()
        user = User(
            org_id=org.id,
            username="race_stu",
            display_name="Before Mutation",
            password_hash="x",
            role="student",
            status="active",
        )
        db.add(user)
        db.commit()

        ctx = _make_auth_ctx(user, org_name=org.name)
        real_compute = prof_svc._compute_base_profile_snapshot
        injected_once = False

        def _slow_compute(session: Session, target: User, *, now_utc: dt.datetime) -> dict[str, object]:
            nonlocal injected_once
            stale_snapshot = real_compute(session, target, now_utc=now_utc)
            if not injected_once:
                injected_once = True
                # Simulate a concurrent committed mutation + cache invalidation while the
                # cache-miss reader is still computing its pre-mutation DB snapshot.
                target.display_name = "After Mutation"
                session.commit()
                invalidate_profile_analytics_cache(fake_redis, target.id)  # type: ignore[arg-type]
            return stale_snapshot

        monkeypatch.setattr(prof_svc, "_compute_base_profile_snapshot", _slow_compute)

        r1, hit1 = prof_svc.get_profile_analytics(
            db,
            ctx=ctx,  # type: ignore[arg-type]
            username=user.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit1 is False
        assert r1.display_name == "Before Mutation"
        # CAS write must have been rejected because the epoch advanced mid-read.
        assert fake_redis.write_attempts == [False]
        assert fake_redis.get(profile_analytics_cache_key(user.id)) is None
        ver_after_inv = fake_redis.get(profile_analytics_cache_version_key(user.id))
        assert ver_after_inv is not None and len(ver_after_inv) == 32

        # The very next request must miss, read the fresh DB value, and populate v1.
        r2, hit2 = prof_svc.get_profile_analytics(
            db,
            ctx=ctx,  # type: ignore[arg-type]
            username=user.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit2 is False
        assert r2.display_name == "After Mutation"
        assert fake_redis.write_attempts == [False, True]
        assert fake_redis.get(profile_analytics_cache_key(user.id)) is not None

        # Third request hits the fresh v1 cache.
        r3, hit3 = prof_svc.get_profile_analytics(
            db,
            ctx=ctx,  # type: ignore[arg-type]
            username=user.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit3 is True
        assert r3.display_name == "After Mutation"

        # Fail-open when Redis read fails: still serves DB without populating cache.
        fake_redis.fail_reads = True
        r4, hit4 = prof_svc.get_profile_analytics(
            db,
            ctx=ctx,  # type: ignore[arg-type]
            username=user.username,
            redis_cache=fake_redis,  # type: ignore[arg-type]
            now_utc=now,
        )
        assert hit4 is False
        assert r4.display_name == "After Mutation"
        assert len(fake_redis.write_attempts) == 2


def test_profile_cache_rejects_stale_write_after_version_eviction_or_expiry() -> None:
    from app.modules.profiles.cache import (
        invalidate_profile_analytics_cache,
        profile_analytics_cache_key,
        profile_analytics_cache_version_key,
        read_profile_analytics_cache,
        write_profile_analytics_cache_if_version_matches,
    )

    fake_redis = _FakeVersionedRedis()
    uid = 42
    ver_key = profile_analytics_cache_version_key(uid)
    data_key = profile_analytics_cache_key(uid)

    # Case 1: allkeys-lru evicts version key while a slow reader holds an older token.
    ver1, raw1 = read_profile_analytics_cache(fake_redis, uid)  # type: ignore[arg-type]
    assert ver1 is not None and raw1 is None
    fake_redis.store.pop(ver_key, None)
    assert (
        write_profile_analytics_cache_if_version_matches(
            fake_redis,  # type: ignore[arg-type]
            uid,
            expected_version=ver1,
            payload='{"stale":"evicted"}',
        )
        is False
    )
    assert fake_redis.get(data_key) is None

    # Case 2: version key expires, then invalidation mints a fresh non-repeating token.
    ver2, _ = read_profile_analytics_cache(fake_redis, uid)  # type: ignore[arg-type]
    assert ver2 is not None and ver2 != ver1
    fake_redis.store.pop(ver_key, None)
    invalidate_profile_analytics_cache(fake_redis, uid)  # type: ignore[arg-type]
    ver3 = fake_redis.get(ver_key)
    assert ver3 is not None and ver3 != ver2
    assert (
        write_profile_analytics_cache_if_version_matches(
            fake_redis,  # type: ignore[arg-type]
            uid,
            expected_version=ver2,
            payload='{"stale":"expired"}',
        )
        is False
    )
    assert fake_redis.get(data_key) is None


def test_class_member_user_ids_includes_former_students_with_attendance_records() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.models import Base
    from app.models.attendance import AttendanceRecord, AttendanceSession
    from app.models.classroom import Classroom, ClassStudent
    from app.models.org_user import Organization, User
    from app.modules.orgs.org_router import _class_member_user_ids

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    now = dt.datetime(2026, 12, 3, 12, 0, 0)

    with Session(engine) as db:
        org = Organization(name="Org", slug="org", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()
        teacher = User(org_id=org.id, username="t1", display_name="T1", password_hash="x", role="teacher", status="active")
        current_stu = User(org_id=org.id, username="s1", display_name="S1", password_hash="x", role="student", status="active")
        former_stu = User(org_id=org.id, username="s2", display_name="S2", password_hash="x", role="student", status="active")
        db.add_all([teacher, current_stu, former_stu])
        db.flush()

        cls = Classroom(org_id=org.id, name="Old Name", status="active")
        db.add(cls)
        db.flush()
        db.add(ClassStudent(class_id=cls.id, student_id=current_stu.id, org_id=org.id))
        sess = AttendanceSession(
            org_id=org.id,
            class_id=cls.id,
            created_by=teacher.id,
            title="Lesson 1",
            checkin_code="123456",
            status="closed",
            opens_at=now,
            closes_at=now,
            late_until=now,
        )
        db.add(sess)
        db.flush()
        db.add(
            AttendanceRecord(
                org_id=org.id,
                session_id=sess.id,
                student_id=former_stu.id,
                status="present",
            )
        )
        db.commit()

        affected = _class_member_user_ids(db, cls.id, org.id)
        assert current_stu.id in affected
        assert former_stu.id in affected
