from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest
from redis import Redis
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import Base
from app.models import (
    AuditLog,
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestParticipant,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    TestBundle,
    User,
    UserProblemStatus,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password
from app.modules.auth.sessions import (
    SESSION_KEY_PREFIX,
    create_session,
    get_session,
    refresh_session_ttl,
    user_sessions_key,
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
from app.modules.contests.exam import (
    count_unacknowledged_alerts,
    enforce_workspace_not_exam_locked,
    ensure_student_exam_session_bound,
    get_active_student_exam_lock,
    handle_student_login_exam_handover,
    parse_proctor_alerts,
    rotate_active_exam_session_id,
)
from app.modules.contests.isolation import (
    active_contest_submission_exclusion_clause,
    get_unfinalized_contest_ids,
)
from app.modules.contests.schemas import (
    ContestCreateRequest,
    ContestProblemInput,
    ContestUpdateRequest,
)
from app.modules.contests.scoring import (
    ContestStatus,
    EnrolledVia,
    EnrollmentMode,
    ScoringMode,
)
from app.modules.contests.service import (
    acknowledge_contest_participant_alerts,
    create_contest,
    create_contest_submission,
    enter_contest,
    get_active_exam_lock_status,
    get_contest_standings,
    get_teach_contest_proctor,
    publish_contest,
    update_contest,
)
from app.modules.ops.dr import reconcile_after_restore
from app.modules.submissions.reconcile import reconcile_platform_counters
from app.modules.submissions.schemas import SubmissionCreateRequest

T0 = dt.datetime(2026, 12, 5, 10, 0, 0)
T_RUN = T0 + dt.timedelta(minutes=20)
T_END = T0 + dt.timedelta(hours=2)
T_AFTER = T_END + dt.timedelta(minutes=10)


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.streams: list[tuple[str, dict[str, str]]] = []
        self.published: list[tuple[str, str]] = []
        self._seq = 0

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def mget(self, *keys: str) -> list[str | None]:
        flat = list(keys[0]) if len(keys) == 1 and isinstance(keys[0], (list, tuple)) else list(keys)
        return [self.kv.get(k) for k in flat]

    def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        _ = ex
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        return True

    def setex(self, key: str, ttl: int, value: str) -> bool:
        _ = ttl
        self.kv[key] = str(value)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.kv:
                del self.kv[key]
                removed += 1
            if key in self.sets:
                del self.sets[key]
                removed += 1
        return removed

    def sadd(self, key: str, *values: str) -> int:
        bucket = self.sets.setdefault(key, set())
        before = len(bucket)
        for value in values:
            bucket.add(str(value))
        return len(bucket) - before

    def srem(self, key: str, *values: str) -> int:
        bucket = self.sets.get(key)
        if not bucket:
            return 0
        before = len(bucket)
        for value in values:
            bucket.discard(str(value))
        return before - len(bucket)

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    def sismember(self, key: str, value: str) -> bool:
        return str(value) in self.sets.get(key, set())

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        keys = keys_and_args[:numkeys]
        args = keys_and_args[numkeys:]
        if "SISMEMBER" in script and numkeys == 2 and len(args) >= 2:
            if str(args[0]) in self.sets.get(str(keys[1]), set()) and str(keys[0]) in self.kv:
                self.kv[str(keys[0])] = str(args[1])
                return 1
            return 0
        if "ZREMRANGEBYSCORE" in script:
            return [1, 1]
        return 1

    def expire(self, key: str, ttl: int) -> bool:
        _ = (key, ttl)
        return True

    def xadd(
        self,
        stream: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        _ = (maxlen, approximate)
        self._seq += 1
        entry_id = f"1700000000000-{self._seq}"
        self.streams.append((stream, dict(fields)))
        return entry_id

    def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        return 1

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        _ = transaction
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, client: _FakeRedis) -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def set(self, *args: Any, **kwargs: Any) -> _FakePipeline:
        self._ops.append(("set", args, kwargs))
        return self

    def setex(self, *args: Any, **kwargs: Any) -> _FakePipeline:
        self._ops.append(("setex", args, kwargs))
        return self

    def sadd(self, *args: Any, **kwargs: Any) -> _FakePipeline:
        self._ops.append(("sadd", args, kwargs))
        return self

    def srem(self, *args: Any, **kwargs: Any) -> _FakePipeline:
        self._ops.append(("srem", args, kwargs))
        return self

    def delete(self, *args: Any, **kwargs: Any) -> _FakePipeline:
        self._ops.append(("delete", args, kwargs))
        return self

    def expire(self, *args: Any, **kwargs: Any) -> _FakePipeline:
        self._ops.append(("expire", args, kwargs))
        return self

    def execute(self) -> list[Any]:
        out: list[Any] = []
        for method, args, kwargs in self._ops:
            out.append(getattr(self._client, method)(*args, **kwargs))
        self._ops.clear()
        return out


def _make_engine() -> Engine:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def _write_test_bundle(testcases_dir: Path, bundle_id: str) -> tuple[str, str, int]:
    rel = f"{bundle_id}/1"
    bdir = testcases_dir / rel
    cdir = bdir / "cases"
    cdir.mkdir(parents=True, exist_ok=True)
    in_b = b"2 3\n"
    out_b = b"5\n"
    (cdir / "1.in").write_bytes(in_b)
    (cdir / "1.out").write_bytes(out_b)
    manifest = {
        "schema_version": "1.0",
        "checker": {"mode": "standard"},
        "cases": [
            {
                "case_id": "1",
                "input_file": "cases/1.in",
                "output_file": "cases/1.out",
                "input_sha256": hashlib.sha256(in_b).hexdigest(),
                "output_sha256": hashlib.sha256(out_b).hexdigest(),
            }
        ],
    }
    raw_m = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    (bdir / "manifest.json").write_bytes(raw_m)
    return rel, hashlib.sha256(raw_m).hexdigest(), len(in_b) + len(out_b) + len(raw_m)


def _make_ctx(user: User, org: Organization, *, session_id: str | None = None) -> OrgScopedAuthContext:
    actor = ActorUser(
        id=user.id,
        org_id=user.org_id,
        org_name=org.name if user.org_id == org.id else None,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=bool(user.must_change_password),
        avatar_url=None,
        preferred_language=user.preferred_language,
        bio=None,
    )
    acting = ActingOrg(
        id=org.id,
        name=org.name,
        slug=org.slug,
        timezone=org.timezone,
        status=OrgStatus(org.status),
    )
    return OrgScopedAuthContext(
        auth=AuthContext(
            actor_user=actor,
            effective_org_id=org.id,
            is_acting_org=False,
            session_id=session_id or f"sid-{user.id}",
            acting_org=acting,
        ),
        org=acting,
    )


def _seed_env(engine: Engine, testcases_dir: Path) -> dict[str, Any]:
    pw_hash = hash_password("ExamUnitPass#2026")
    rel, sha, size = _write_test_bundle(testcases_dir, "exam-bundle-1")
    with Session(engine) as db:
        org1 = Organization(name="Exam Org 1", slug="exam-org-1", status="active")
        org2 = Organization(name="Exam Org 2", slug="exam-org-2", status="active")
        db.add_all([org1, org2])
        db.flush()

        def mk_user(org_id: int, username: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=username,
                display_name=username,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(u)
            db.flush()
            return u

        teacher = mk_user(org1.id, "t_lead", "teacher")
        other_teacher = mk_user(org1.id, "t_other", "teacher")
        org2_teacher = mk_user(org2.id, "t_org2", "teacher")
        stu_enrolled = mk_user(org1.id, "stu_enrolled", "student")
        stu_outsider = mk_user(org1.id, "stu_outsider", "student")

        cls = Classroom(org_id=org1.id, name="Exam Class A", status="active")
        db.add(cls)
        db.flush()
        db.add(ClassTeacher(class_id=cls.id, teacher_id=teacher.id, org_id=org1.id, is_lead=True))
        db.add(ClassStudent(class_id=cls.id, student_id=stu_enrolled.id, org_id=org1.id))

        prob = Problem(
            problem_code="P9001",
            visibility="private",
            status="published",
            origin_org_id=org1.id,
            created_by=teacher.id,
            source_platform="local",
            difficulty="easy",
            time_limit_ms=1000,
            memory_limit_kb=262144,
        )
        db.add(prob)
        db.flush()
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="zh",
                is_original=True,
                title="Exam Sum",
                description_md="Sum two numbers",
                input_format_md="a b",
                output_format_md="a+b",
                constraints_and_hints_md="",
                samples_json=[],
            )
        )
        bundle = TestBundle(
            problem_id=prob.id,
            bundle_id="exam-bundle-1",
            version=1,
            provenance="manual",
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=size,
            manifest_sha256=sha,
            storage_path=rel,
            uploaded_by=teacher.id,
        )
        db.add(bundle)
        db.flush()
        prob.active_test_bundle_id = bundle.id
        db.commit()

        return {
            "org1_id": org1.id,
            "org2_id": org2.id,
            "teacher_id": teacher.id,
            "other_teacher_id": other_teacher.id,
            "org2_teacher_id": org2_teacher.id,
            "stu_enrolled_id": stu_enrolled.id,
            "stu_outsider_id": stu_outsider.id,
            "class_id": cls.id,
            "problem_id": prob.id,
            "bundle_id": bundle.bundle_id,
        }


def test_session_record_persists_ip_and_parses_legacy_payload_without_ip() -> None:
    redis_client = _FakeRedis()
    rc = cast(Redis, redis_client)

    rec = create_session(
        rc,
        user_id=11,
        ttl_seconds=3600,
        ip_address="203.0.113.10",
    )
    assert rec.ip_address == "203.0.113.10"
    loaded = get_session(rc, rec.session_id)
    assert loaded is not None
    assert loaded.ip_address == "203.0.113.10"

    refreshed = refresh_session_ttl(rc, loaded, ttl_seconds=7200)
    assert refreshed.ip_address == "203.0.113.10"
    assert rec.session_id in redis_client.smembers(user_sessions_key(11))

    legacy_sid = "legacy-sid-0001"
    redis_client.set(
        f"{SESSION_KEY_PREFIX}{legacy_sid}",
        json.dumps(
            {
                "user_id": 11,
                "created_at": "2026-12-05T09:00:00Z",
                "last_seen_at": "2026-12-05T09:00:00Z",
            }
        ),
    )
    redis_client.sadd(user_sessions_key(11), legacy_sid)
    legacy = get_session(rc, legacy_sid)
    assert legacy is not None
    assert legacy.ip_address is None


def test_exam_mode_preset_defaults_and_org_open_rejection(tmp_path: Path) -> None:
    req_default = ContestCreateRequest(
        title="Midterm Exam",
        scoring_mode=ScoringMode.OI,
        enrollment_mode=EnrollmentMode.CLASSES,
        start_at=T0,
        end_at=T_END,
        is_exam_mode=True,
        hide_standings_from_students=False,
    )
    assert req_default.hide_standings_from_students is True
    assert req_default.lock_workspace_tree is True

    req_explicit_unlock = ContestCreateRequest(
        title="Open Notes Exam",
        scoring_mode=ScoringMode.OI,
        enrollment_mode=EnrollmentMode.WHITELIST,
        start_at=T0,
        end_at=T_END,
        is_exam_mode=True,
        lock_workspace_tree=False,
    )
    assert req_explicit_unlock.hide_standings_from_students is True
    assert req_explicit_unlock.lock_workspace_tree is False

    engine = _make_engine()
    ids = _seed_env(engine, tmp_path)
    with Session(engine) as db:
        org1 = db.get(Organization, ids["org1_id"])
        teacher = db.get(User, ids["teacher_id"])
        assert org1 is not None and teacher is not None
        t_ctx = _make_ctx(teacher, org1)

        with pytest.raises(ApiError) as exc_info:
            create_contest(
                db,
                scoped=t_ctx,
                payload=ContestCreateRequest(
                    title="Invalid Open Exam",
                    scoring_mode=ScoringMode.ICPC,
                    enrollment_mode=EnrollmentMode.ORG_OPEN,
                    start_at=T0,
                    end_at=T_END,
                    is_exam_mode=True,
                ),
                testcases_dir=tmp_path,
                now_utc=T0 - dt.timedelta(hours=1),
            )
        assert exc_info.value.status_code == 422

        created = create_contest(
            db,
            scoped=t_ctx,
            payload=ContestCreateRequest(
                title="Valid Class Exam",
                scoring_mode=ScoringMode.OI,
                enrollment_mode=EnrollmentMode.CLASSES,
                start_at=T0,
                end_at=T_END,
                is_exam_mode=True,
                single_device_lock=True,
                class_ids=[ids["class_id"]],
                problems=[ContestProblemInput(problem_id=ids["problem_id"], label="A")],
            ),
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(hours=1),
        )
        assert created.hide_standings_from_students is True
        assert created.lock_workspace_tree is True
        assert created.single_device_lock is True

        with pytest.raises(ApiError) as patch_exc:
            update_contest(
                db,
                scoped=t_ctx,
                contest_id=created.id,
                payload=ContestUpdateRequest(enrollment_mode=EnrollmentMode.ORG_OPEN),
                now_utc=T0 - dt.timedelta(minutes=30),
            )
        assert patch_exc.value.status_code == 422


def test_workspace_lock_and_standings_disclosure_behavior(tmp_path: Path) -> None:
    engine = _make_engine()
    ids = _seed_env(engine, tmp_path)
    fake_cache = _FakeRedis()
    rc = cast(Redis, fake_cache)
    with Session(engine) as db:
        org1 = db.get(Organization, ids["org1_id"])
        teacher = db.get(User, ids["teacher_id"])
        stu_enrolled = db.get(User, ids["stu_enrolled_id"])
        stu_outsider = db.get(User, ids["stu_outsider_id"])
        assert org1 and teacher and stu_enrolled and stu_outsider

        t_ctx = _make_ctx(teacher, org1)
        s_in = _make_ctx(stu_enrolled, org1)
        s_out = _make_ctx(stu_outsider, org1)

        created = create_contest(
            db,
            scoped=t_ctx,
            payload=ContestCreateRequest(
                title="Locked Workspace Exam",
                scoring_mode=ScoringMode.OI,
                enrollment_mode=EnrollmentMode.CLASSES,
                start_at=T0,
                end_at=T_END,
                is_exam_mode=True,
                class_ids=[ids["class_id"]],
                problems=[ContestProblemInput(problem_id=ids["problem_id"], label="A")],
            ),
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(hours=1),
        )
        publish_contest(
            db,
            scoped=t_ctx,
            contest_id=created.id,
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(minutes=30),
        )

        assert get_active_student_exam_lock(db, s_in.auth, now_utc=T0 - dt.timedelta(minutes=1)) is None

        active_lock = get_active_student_exam_lock(db, s_in.auth, now_utc=T_RUN)
        assert active_lock is not None
        assert active_lock.contest_id == created.id
        assert active_lock.lock_workspace_tree is True

        lock_resp = get_active_exam_lock_status(db, ctx=s_in.auth, now_utc=T_RUN)
        assert lock_resp.is_locked is True
        assert lock_resp.contest_id == created.id

        with pytest.raises(ApiError) as lock_exc:
            enforce_workspace_not_exam_locked(db, s_in.auth, now_utc=T_RUN)
        assert lock_exc.value.status_code == 403
        assert lock_exc.value.code == "EXAM_MODE_WORKSPACE_LOCKED"
        assert lock_exc.value.extra["contest_id"] == created.id

        enforce_workspace_not_exam_locked(db, s_out.auth, now_utc=T_RUN)
        enforce_workspace_not_exam_locked(db, t_ctx.auth, now_utc=T_RUN)
        enforce_workspace_not_exam_locked(db, s_in.auth, now_utc=T_AFTER)

        with pytest.raises(ApiError) as st_exc:
            get_contest_standings(
                db, ctx=s_in.auth, contest_id=created.id, redis_cache=rc, now_utc=T_RUN
            )
        assert st_exc.value.status_code == 403
        assert st_exc.value.code == "EXAM_STANDINGS_HIDDEN"

        with pytest.raises(ApiError) as st_after_exc:
            get_contest_standings(
                db, ctx=s_in.auth, contest_id=created.id, redis_cache=rc, now_utc=T_AFTER
            )
        assert st_after_exc.value.status_code == 403
        assert st_after_exc.value.code == "EXAM_STANDINGS_HIDDEN"

        not_mod, _etag, teacher_payload = get_contest_standings(
            db, ctx=t_ctx.auth, contest_id=created.id, redis_cache=rc, now_utc=T_RUN
        )
        assert not_mod is False
        assert teacher_payload is not None
        assert teacher_payload["contest_id"] == created.id

        update_contest(
            db,
            scoped=t_ctx,
            contest_id=created.id,
            payload=ContestUpdateRequest(disclose_exam_rank_to_students=True),
            redis_cache=rc,
            now_utc=T_AFTER,
        )
        not_mod2, _etag2, disclosed_payload = get_contest_standings(
            db, ctx=s_in.auth, contest_id=created.id, redis_cache=rc, now_utc=T_AFTER
        )
        assert not_mod2 is False
        assert disclosed_payload is not None
        assert disclosed_payload["contest_id"] == created.id


def test_single_device_bind_login_handover_rotation_and_proctor_ack_auth(tmp_path: Path) -> None:
    engine = _make_engine()
    ids = _seed_env(engine, tmp_path)
    fake_redis = _FakeRedis()
    rc = cast(Redis, fake_redis)

    with Session(engine) as db:
        org1 = db.get(Organization, ids["org1_id"])
        org2 = db.get(Organization, ids["org2_id"])
        teacher = db.get(User, ids["teacher_id"])
        other_teacher = db.get(User, ids["other_teacher_id"])
        org2_teacher = db.get(User, ids["org2_teacher_id"])
        stu = db.get(User, ids["stu_enrolled_id"])
        assert org1 and org2 and teacher and other_teacher and org2_teacher and stu

        t_ctx = _make_ctx(teacher, org1)
        other_t_ctx = _make_ctx(other_teacher, org1)
        org2_t_ctx = _make_ctx(org2_teacher, org2)

        created = create_contest(
            db,
            scoped=t_ctx,
            payload=ContestCreateRequest(
                title="Single Device Exam",
                scoring_mode=ScoringMode.OI,
                enrollment_mode=EnrollmentMode.CLASSES,
                start_at=T0,
                end_at=T_END,
                is_exam_mode=True,
                single_device_lock=True,
                class_ids=[ids["class_id"]],
                problems=[ContestProblemInput(problem_id=ids["problem_id"], label="A")],
            ),
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(hours=1),
        )
        publish_contest(
            db,
            scoped=t_ctx,
            contest_id=created.id,
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(minutes=30),
        )

        stray_rec = create_session(
            rc, user_id=stu.id, ttl_seconds=3600, ip_address="198.51.100.9"
        )
        dev_a_rec = create_session(
            rc, user_id=stu.id, ttl_seconds=3600, ip_address="203.0.113.10"
        )
        ctx_a = _make_ctx(stu, org1, session_id=dev_a_rec.session_id)

        enter_res = enter_contest(
            db,
            ctx=ctx_a.auth,
            contest_id=created.id,
            redis_cache=rc,
            client_ip="203.0.113.10",
            now_utc=T_RUN,
        )
        assert enter_res.session_bound is True
        assert enter_res.handover_detected is False
        assert enter_res.revoked_other_sessions == 1
        assert get_session(rc, stray_rec.session_id) is None
        assert get_session(rc, dev_a_rec.session_id) is not None

        reenter = enter_contest(
            db,
            ctx=ctx_a.auth,
            contest_id=created.id,
            redis_cache=rc,
            client_ip="203.0.113.10",
            now_utc=T_RUN + dt.timedelta(seconds=30),
        )
        assert reenter.handover_detected is False

        dev_b_rec = create_session(
            rc, user_id=stu.id, ttl_seconds=3600, ip_address="198.51.100.25"
        )
        handovers = handle_student_login_exam_handover(
            db,
            redis_cache=rc,
            user=stu,
            new_session=dev_b_rec,
            now_utc=T_RUN + dt.timedelta(minutes=2),
        )
        assert handovers == 1
        assert get_session(rc, dev_a_rec.session_id) is None
        assert get_session(rc, dev_b_rec.session_id) is not None

        contest_row = db.get(Contest, created.id)
        assert contest_row is not None
        with pytest.raises(ApiError) as stale_exc:
            ensure_student_exam_session_bound(
                db,
                redis_cache=rc,
                ctx=ctx_a.auth,
                contest=contest_row,
                enrolled_via=EnrolledVia.CLASS,
                client_ip="203.0.113.10",
                now_utc=T_RUN + dt.timedelta(minutes=3),
            )
        assert stale_exc.value.status_code == 401

        rotated_sid = "rotated-sid-9999"
        rotate_active_exam_session_id(
            db,
            user_id=stu.id,
            old_session_id=dev_b_rec.session_id,
            new_session_id=rotated_sid,
            new_ip="198.51.100.25",
            now_utc=T_RUN + dt.timedelta(minutes=4),
        )
        part = db.execute(
            select(ContestParticipant).where(
                ContestParticipant.contest_id == created.id,
                ContestParticipant.user_id == stu.id,
            )
        ).scalar_one()
        assert part.active_exam_session_id == rotated_sid
        assert len(parse_proctor_alerts(part.proctor_alerts_json)) == 1
        assert count_unacknowledged_alerts(part.proctor_alerts_json) == 1

        handover_audits = db.execute(
            select(AuditLog).where(AuditLog.action == "contest.exam_device_handover")
        ).scalars().all()
        assert len(handover_audits) == 1
        assert handover_audits[0].summary_json["old_ip"] == "203.0.113.10"
        assert handover_audits[0].summary_json["new_ip"] == "198.51.100.25"

        with pytest.raises(ApiError) as cross_org_exc:
            get_teach_contest_proctor(
                db, scoped=org2_t_ctx, contest_id=created.id, now_utc=T_RUN + dt.timedelta(minutes=5)
            )
        assert cross_org_exc.value.status_code == 404

        with pytest.raises(ApiError) as non_class_exc:
            get_teach_contest_proctor(
                db, scoped=other_t_ctx, contest_id=created.id, now_utc=T_RUN + dt.timedelta(minutes=5)
            )
        assert non_class_exc.value.status_code == 403

        proctor_view = get_teach_contest_proctor(
            db, scoped=t_ctx, contest_id=created.id, now_utc=T_RUN + dt.timedelta(minutes=5)
        )
        assert proctor_view.unacknowledged_alerts == 1
        stu_row = next(p for p in proctor_view.participants if p.user_id == stu.id)
        assert stu_row.unacknowledged_alert_count == 1
        assert stu_row.proctor_alerts[0].old_ip == "203.0.113.10"
        assert stu_row.proctor_alerts[0].new_ip == "198.51.100.25"

        ack_res = acknowledge_contest_participant_alerts(
            db,
            scoped=t_ctx,
            contest_id=created.id,
            user_id=stu.id,
            now_utc=T_RUN + dt.timedelta(minutes=6),
        )
        assert ack_res.acknowledged_count == 1
        assert ack_res.unacknowledged_alert_count == 0

        ack_again = acknowledge_contest_participant_alerts(
            db,
            scoped=t_ctx,
            contest_id=created.id,
            user_id=stu.id,
            now_utc=T_RUN + dt.timedelta(minutes=7),
        )
        assert ack_again.acknowledged_count == 0
        assert ack_again.unacknowledged_alert_count == 0


def test_exam_submission_logs_code_sha256_and_isolation_and_dr_reconcile(tmp_path: Path) -> None:
    engine = _make_engine()
    ids = _seed_env(engine, tmp_path)
    fake_mq = _FakeRedis()
    fake_cache = _FakeRedis()
    settings = Settings(
        mysql_password="unit-mysql-password",
        redis_cache_password="unit-redis-cache-password",
        redis_mq_password="unit-redis-mq-password",
        session_secret_salt="unit-session-secret-salt-32-chars!!",
        fortune_secret_salt="unit-fortune-secret-salt-32-chars!!",
        testcases_dir=str(tmp_path),
    )

    with Session(engine) as db:
        org1 = db.get(Organization, ids["org1_id"])
        teacher = db.get(User, ids["teacher_id"])
        stu = db.get(User, ids["stu_enrolled_id"])
        assert org1 and teacher and stu

        t_ctx = _make_ctx(teacher, org1)
        s_ctx = _make_ctx(stu, org1)

        created = create_contest(
            db,
            scoped=t_ctx,
            payload=ContestCreateRequest(
                title="Audited Exam",
                scoring_mode=ScoringMode.OI,
                enrollment_mode=EnrollmentMode.CLASSES,
                start_at=T0,
                end_at=T_END,
                is_exam_mode=True,
                single_device_lock=False,
                class_ids=[ids["class_id"]],
                problems=[ContestProblemInput(problem_id=ids["problem_id"], label="A")],
            ),
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(hours=1),
        )
        publish_contest(
            db,
            scoped=t_ctx,
            contest_id=created.id,
            testcases_dir=tmp_path,
            now_utc=T0 - dt.timedelta(minutes=30),
        )

        source = "print(sum(map(int, input().split())))\n"
        sub = create_contest_submission(
            db,
            ctx=s_ctx.auth,
            contest_id=created.id,
            label="A",
            payload=SubmissionCreateRequest(language="python3", source_code=source),
            redis_cache=cast(Redis, fake_cache),
            redis_mq=cast(Redis, fake_mq),
            settings=settings,
            now_utc=T_RUN,
        )
        expected_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
        audit_rows = db.execute(
            select(AuditLog).where(AuditLog.action == "contest.submission_created")
        ).scalars().all()
        assert len(audit_rows) == 1
        meta = audit_rows[0].summary_json
        assert meta["submission_id"] == sub.id
        assert meta["contest_id"] == created.id
        assert meta["problem_id"] == ids["problem_id"]
        assert meta["code_sha256"] == expected_sha

        unfinalized = get_unfinalized_contest_ids(db)
        assert created.id in unfinalized
        clause = active_contest_submission_exclusion_clause(unfinalized)
        assert clause is not None

        practice_sub = Submission(
            org_id=org1.id,
            user_id=stu.id,
            problem_id=ids["problem_id"],
            judge_job_id="sub_practice_null_ctx",
            context_type="practice",
            context_id=None,
            language="python3",
            bundle_id=ids["bundle_id"],
            bundle_version=1,
            status="finished",
            verdict="AC",
            raw_score=100,
            max_score=100,
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
            created_at=T_RUN,
            finished_at=T_RUN,
        )
        db.add(practice_sub)
        db.flush()
        db.add(SubmissionDetail(submission_id=practice_sub.id, source_code="pass"))
        db.commit()

        visible_ids = set(db.execute(select(Submission.id).where(clause)).scalars().all())
        assert practice_sub.id in visible_ids
        assert sub.id not in visible_ids

        reconcile_platform_counters(db)
        db.commit()
        prob = db.get(Problem, ids["problem_id"])
        assert prob is not None
        assert prob.submission_count == 1
        assert prob.accepted_count == 1

    report_running = reconcile_after_restore(
        engine,
        settings,
        redis_mq=cast(Redis, fake_mq),
        redis_cache=cast(Redis, fake_cache),
        mode="mark_se",
        now=T_RUN + dt.timedelta(minutes=10),
    )
    assert report_running.submissions_marked_se == 1

    with Session(engine) as db:
        sub_after = db.get(Submission, sub.id)
        assert sub_after is not None
        assert sub_after.verdict == "SE"
        assert sub_after.is_terminal is True
        prob_after = db.get(Problem, ids["problem_id"])
        assert prob_after is not None
        assert prob_after.submission_count == 1
        contest_after = db.get(Contest, created.id)
        assert contest_after is not None
        assert contest_after.status != ContestStatus.FINALIZED.value

        sub_after.status = "judging"
        sub_after.verdict = None
        sub_after.is_terminal = False
        sub_after.finished_at = None
        db.commit()

    report_ended = reconcile_after_restore(
        engine,
        settings,
        redis_mq=cast(Redis, fake_mq),
        redis_cache=cast(Redis, fake_cache),
        mode="mark_se",
        now=T_AFTER,
    )
    assert report_ended.submissions_marked_se == 1

    with Session(engine) as db:
        contest_final = db.get(Contest, created.id)
        assert contest_final is not None
        assert contest_final.status == ContestStatus.FINALIZED.value
        prob_final = db.get(Problem, ids["problem_id"])
        assert prob_final is not None
        assert prob_final.submission_count == 2
        ups = db.execute(
            select(UserProblemStatus).where(
                UserProblemStatus.user_id == ids["stu_enrolled_id"],
                UserProblemStatus.problem_id == ids["problem_id"],
            )
        ).scalar_one_or_none()
        assert ups is not None
        assert ups.attempt_count == 2
