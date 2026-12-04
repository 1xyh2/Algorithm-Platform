from __future__ import annotations

import datetime as dt
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.db import Base
from app.models import (
    AuditLog,
    Classroom,
    ClassStudent,
    ClassTeacher,
    Contest,
    ContestParticipant,
    ContestProblem,
    Organization,
    Problem,
    ProblemStatement,
    Submission,
    SubmissionDetail,
    TestBundle,
    TestcaseGenJob,
    User,
    UserProblemStatus,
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
from app.modules.contests.lifecycle import finalize_contest, run_contest_lifecycle_once
from app.modules.contests.rejudge import (
    REJUDGE_PENDING_ORGS_KEY,
    contest_rejudge_pending_key,
    drain_contest_rejudge_queues_once,
    get_contest_rejudge_status,
    trigger_contest_rejudge,
)
from app.modules.contests.schemas import (
    ContestCreateRequest,
    ContestProblemInput,
    ContestRejudgeRequest,
    ContestUpdateRequest,
)
from app.modules.contests.scoring import (
    ContestProblemSpec,
    ContestStatus,
    ContestSubmissionRecord,
    EnrollmentMode,
    ParticipationStatus,
    ScoringMode,
    compute_freeze_at,
    evaluate_participant_dual_view,
    is_scoreboard_frozen,
)
from app.modules.contests.service import (
    create_contest,
    create_upsolve_submission,
    get_contest_standings,
    get_teach_contest_detail,
    publish_contest,
    unfreeze_contest,
    update_contest,
)
from app.modules.contests.standings import (
    StandingsParticipantRecord,
    StandingsProblemColumn,
    build_ranked_standings_rows,
    contest_standings_frozen_key,
    contest_standings_live_key,
    contest_standings_version_key,
    etag_matches_if_none_match,
    format_standings_etag,
)
from app.modules.judge_transport.contract import (
    STREAM_JOBS_LOW,
    STREAM_JOBS_NORMAL,
    CaseResultData,
    JobSummaryData,
    JudgeResultEvent,
)
from app.modules.orgs.quotas import org_low_inflight_key
from app.modules.orgs.service import transition_organization_status
from app.modules.submissions.result_handler import apply_submission_result
from app.modules.submissions.schemas import SubmissionCreateRequest
from app.worker import WorkerContext, build_default_worker_tasks

T0 = dt.datetime(2026, 12, 5, 10, 0, 0)
T_FREEZE = T0 + dt.timedelta(minutes=90)
T_END = T0 + dt.timedelta(hours=2)


class _InMemoryRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.sets: dict[str, set[str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.streams: list[tuple[str, dict[str, str]]] = []
        self.published: list[tuple[str, str]] = []

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def mget(self, *keys: str) -> list[str | None]:
        return [self.kv.get(k) for k in keys]

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = str(value)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.kv:
                del self.kv[key]
                removed += 1
            if key in self.lists:
                del self.lists[key]
                removed += 1
            if key in self.zsets:
                del self.zsets[key]
                removed += 1
        return removed

    def rpush(self, key: str, *values: str) -> int:
        bucket = self.lists.setdefault(key, [])
        bucket.extend(str(v) for v in values)
        return len(bucket)

    def lpush(self, key: str, *values: str) -> int:
        bucket = self.lists.setdefault(key, [])
        for v in values:
            bucket.insert(0, str(v))
        return len(bucket)

    def lpop(self, key: str) -> str | None:
        bucket = self.lists.get(key)
        if not bucket:
            return None
        return bucket.pop(0)

    def lindex(self, key: str, idx: int) -> str | None:
        bucket = self.lists.get(key)
        if not bucket or idx < 0 or idx >= len(bucket):
            return None
        return bucket[idx]

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        bucket = self.lists.get(key, [])
        if end < 0:
            end = len(bucket) + end
        return list(bucket[start : end + 1])

    def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))

    def sadd(self, key: str, *members: str) -> int:
        bucket = self.sets.setdefault(key, set())
        before = len(bucket)
        for m in members:
            bucket.add(str(m))
        return len(bucket) - before

    def srem(self, key: str, *members: str) -> int:
        bucket = self.sets.get(key)
        if not bucket:
            return 0
        before = len(bucket)
        for m in members:
            bucket.discard(str(m))
        return before - len(bucket)

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    def zcount(self, key: str, min_score: str, _max_score: str) -> int:
        bucket = self.zsets.get(key, {})
        exclusive = min_score.startswith("(")
        threshold = float(min_score[1:] if exclusive else min_score)
        if exclusive:
            return sum(1 for sc in bucket.values() if sc > threshold)
        return sum(1 for sc in bucket.values() if sc >= threshold)

    def zrangebyscore(self, key: str, min_score: str, _max_score: str) -> list[str]:
        bucket = self.zsets.get(key, {})
        exclusive = min_score.startswith("(")
        threshold = float(min_score[1:] if exclusive else min_score)
        return [
            member
            for member, sc in bucket.items()
            if (sc > threshold if exclusive else sc >= threshold)
        ]

    def zrem(self, key: str, member: str) -> int:
        bucket = self.zsets.get(key)
        if not bucket or member not in bucket:
            return 0
        del bucket[member]
        return 1

    def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        return 1

    def hincrby(self, *_a: Any, **_k: Any) -> int:
        return 1

    def expire(self, *_a: Any, **_k: Any) -> bool:
        return True

    def xadd(self, stream: str, fields: dict[str, str], **_kwargs: Any) -> str:
        self.streams.append((stream, dict(fields)))
        return f"{len(self.streams)}-0"

    def pipeline(self, transaction: bool = True) -> _InMemoryPipeline:
        return _InMemoryPipeline(self)

    def flushall(self) -> None:
        self.kv.clear()
        self.lists.clear()
        self.sets.clear()
        self.zsets.clear()

    def eval(self, script: str, numkeys: int, *args: Any) -> Any:
        keys = [str(a) for a in args[:numkeys]]
        argv = [str(a) for a in args[numkeys:]]
        if "ZREMRANGEBYSCORE" in script and "ZCARD" in script and "ZADD" in script:
            zset_key = keys[0]
            if len(keys) == 2:
                job_key = keys[1]
                limit = int(argv[0])
                org_id = argv[1]
                now_ms = float(argv[2])
                expire_at_ms = float(argv[3])
                job_id = argv[5]
                bucket = self.zsets.setdefault(zset_key, {})
                for m in [k for k, sc in bucket.items() if sc <= now_ms]:
                    del bucket[m]
                if job_id in bucket:
                    bucket[job_id] = expire_at_ms
                    self.kv[job_key] = org_id
                    return [1, len(bucket)]
                if limit >= 0 and len(bucket) >= limit:
                    if not bucket:
                        self.zsets.pop(zset_key, None)
                    return [0, len(bucket)]
                bucket[job_id] = expire_at_ms
                self.kv[job_key] = org_id
                return [1, len(bucket)]
            return [1, "ok", 0]
        if "ZREM" in script and "ZREMRANGEBYSCORE" in script:
            zset_key, job_key = keys[0], keys[1]
            now_ms = float(argv[0])
            job_id = argv[1]
            bucket = self.zsets.get(zset_key, {})
            for m in [k for k, sc in bucket.items() if sc <= now_ms]:
                del bucket[m]
            removed = 1 if bucket.pop(job_id, None) is not None else 0
            self.kv.pop(job_key, None)
            if not bucket:
                self.zsets.pop(zset_key, None)
                return [removed, 0]
            return [removed, len(bucket)]
        if "LRANGE" in script and "SREM" in script:
            queue_key, orgs_key = keys[0], keys[1]
            org_id = argv[0]
            items = list(self.lists.pop(queue_key, []))
            self.srem(orgs_key, org_id)
            return items
        if "DEL" in script and "SET" in script:
            total_deleted = 0
            new_ver = argv[0]
            for i in range(0, len(keys), 2):
                self.kv[keys[i]] = new_ver
                if keys[i + 1] in self.kv:
                    del self.kv[keys[i + 1]]
                    total_deleted += 1
            return total_deleted
        return [1, "ok", 0]


class _InMemoryPipeline:
    def __init__(self, redis_obj: _InMemoryRedis) -> None:
        self._r = redis_obj
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def set(self, *args: Any, **kwargs: Any) -> _InMemoryPipeline:
        self._ops.append(("set", args, kwargs))
        return self

    def rpush(self, *args: Any, **kwargs: Any) -> _InMemoryPipeline:
        self._ops.append(("rpush", args, kwargs))
        return self

    def sadd(self, *args: Any, **kwargs: Any) -> _InMemoryPipeline:
        self._ops.append(("sadd", args, kwargs))
        return self

    def llen(self, *args: Any, **kwargs: Any) -> _InMemoryPipeline:
        self._ops.append(("llen", args, kwargs))
        return self

    def delete(self, *args: Any, **kwargs: Any) -> _InMemoryPipeline:
        self._ops.append(("delete", args, kwargs))
        return self

    def srem(self, *args: Any, **kwargs: Any) -> _InMemoryPipeline:
        self._ops.append(("srem", args, kwargs))
        return self

    def execute(self) -> list[Any]:
        results = []
        for name, args, kwargs in self._ops:
            results.append(getattr(self._r, name)(*args, **kwargs))
        self._ops.clear()
        return results


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        mysql_password="pw",  # type: ignore[arg-type]
        redis_cache_password="pw",  # type: ignore[arg-type]
        redis_mq_password="pw",  # type: ignore[arg-type]
        session_secret_salt="s" * 32,  # type: ignore[arg-type]
        fortune_secret_salt="f" * 32,  # type: ignore[arg-type]
        testcases_dir=str(tmp_path),
    )


def _write_test_bundle(tmp_path: Path, bundle_id: str, version: int) -> tuple[str, str, int]:
    rel = f"{bundle_id}/{version}"
    bdir = tmp_path / rel
    cdir = bdir / "cases"
    cdir.mkdir(parents=True, exist_ok=True)
    in_b = b"1 2\n"
    out_b = b"3\n"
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
    raw_m = json.dumps(manifest).encode("utf-8")
    (bdir / "manifest.json").write_bytes(raw_m)
    return rel, hashlib.sha256(raw_m).hexdigest(), len(raw_m) + len(in_b) + len(out_b)


def _make_sqlite_session() -> tuple[Any, sessionmaker[Session]]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _make_auth(user: User, org: Organization) -> AuthContext:
    return AuthContext(
        actor_user=ActorUser(
            id=user.id,
            org_id=user.org_id,
            org_name=org.name,
            username=user.username,
            display_name=user.display_name,
            role=Role(user.role),
            status=UserStatus(user.status),
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp17",
            bio=None,
        ),
        effective_org_id=org.id,
        is_acting_org=False,
        session_id=f"sess-{user.id}",
        acting_org=None,
    )


def _make_scoped(user: User, org: Organization) -> OrgScopedAuthContext:
    return OrgScopedAuthContext(
        auth=_make_auth(user, org),
        org=ActingOrg(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        ),
    )


def _terminal_event(
    job_id: str,
    *,
    verdict: str = "AC",
    raw_score: float = 100.0,
    max_score: float = 100.0,
) -> JudgeResultEvent:
    return JudgeResultEvent(
        schema_version="1.0",
        job_id=job_id,
        seq=1,
        event_type="finished",
        is_final=True,
        verdict=verdict,
        error=None,
        compile=None,
        summary=JobSummaryData(
            time_ms=12,
            memory_kb=2048,
            raw_score=raw_score,
            max_score=max_score,
        ),
        exit_code=0,
        stdout=None,
        stdout_truncated=False,
        stderr=None,
        stderr_truncated=False,
        raw={},
        cases=(
            CaseResultData(
                case_id="1",
                subtask_id=None,
                verdict=verdict,
                time_ms=12,
                memory_kb=2048,
                score_ratio=1.0 if verdict == "AC" else 0.0,
                checker_message="ok",
                exit_code=0,
            ),
        ),
    )


def test_dual_view_freeze_math_ranking_ties_and_absent_rows() -> None:
    problems = [
        ContestProblemSpec(problem_id=10, label="A", max_score=100, wrong_penalty=20),
        ContestProblemSpec(problem_id=11, label="B", max_score=100, wrong_penalty=20),
    ]
    freeze_at = compute_freeze_at(end_at=T_END, freeze_minutes_before_end=30)
    assert freeze_at == T_FREEZE

    assert (
        is_scoreboard_frozen(
            status=ContestStatus.RUNNING,
            end_at=T_END,
            freeze_minutes_before_end=30,
            unfrozen_at=None,
            now_utc=T_FREEZE - dt.timedelta(seconds=1),
        )
        is False
    )
    assert (
        is_scoreboard_frozen(
            status=ContestStatus.RUNNING,
            end_at=T_END,
            freeze_minutes_before_end=30,
            unfrozen_at=None,
            now_utc=T_FREEZE,
        )
        is True
    )
    assert (
        is_scoreboard_frozen(
            status=ContestStatus.RUNNING,
            end_at=T_END,
            freeze_minutes_before_end=30,
            unfrozen_at=T_FREEZE + dt.timedelta(minutes=5),
            now_utc=T_FREEZE + dt.timedelta(minutes=10),
        )
        is False
    )
    assert (
        is_scoreboard_frozen(
            status=ContestStatus.RUNNING,
            end_at=T_END,
            freeze_minutes_before_end=30,
            unfrozen_at=None,
            now_utc=T_END,
        )
        is False
    )

    dual_s1 = evaluate_participant_dual_view(
        ScoringMode.ICPC,
        problems,
        [
            ContestSubmissionRecord(1, 10, "WA", 0, 100, T0 + dt.timedelta(minutes=10)),
            ContestSubmissionRecord(2, 10, "AC", 100, 100, T0 + dt.timedelta(minutes=20)),
            ContestSubmissionRecord(3, 11, "AC", 100, 100, T_FREEZE + dt.timedelta(minutes=5)),
        ],
        start_at=T0,
        end_at=T_END,
        freeze_at=freeze_at,
    )
    json_s1 = dual_s1.problem_states_to_json()
    assert json_s1["A"]["solved"] is True
    assert json_s1["B"]["solved"] is True
    assert json_s1["B"]["live"]["solved"] is True
    assert json_s1["B"]["frozen"]["solved"] is False
    assert json_s1["B"]["frozen"]["pending_after_freeze"] == 1

    dual_s2 = evaluate_participant_dual_view(
        ScoringMode.ICPC,
        problems,
        [
            ContestSubmissionRecord(4, 10, "WA", 0, 100, T0 + dt.timedelta(minutes=10)),
            ContestSubmissionRecord(5, 10, "AC", 100, 100, T0 + dt.timedelta(minutes=20)),
        ],
        start_at=T0,
        end_at=T_END,
        freeze_at=freeze_at,
    )
    dual_s3 = evaluate_participant_dual_view(
        ScoringMode.ICPC,
        problems,
        [
            ContestSubmissionRecord(6, 10, "AC", 100, 100, T0 + dt.timedelta(minutes=45)),
        ],
        start_at=T0,
        end_at=T_END,
        freeze_at=freeze_at,
    )

    cols = [
        StandingsProblemColumn(problem_id=10, label="A", max_score=1000, sort_order=0),
        StandingsProblemColumn(problem_id=11, label="B", max_score=1000, sort_order=1),
    ]
    records = [
        StandingsParticipantRecord(
            user_id=1,
            username="alice",
            display_name="Alice",
            participation_status="active",
            submission_count=dual_s1.live.submission_count,
            score=dual_s1.live.score,
            solved_count=dual_s1.live.solved_count,
            penalty=dual_s1.live.penalty,
            last_effective_at=dual_s1.live.last_effective_at,
            problem_states_json=json_s1,
        ),
        StandingsParticipantRecord(
            user_id=2,
            username="bob",
            display_name="Bob",
            participation_status="active",
            submission_count=dual_s2.live.submission_count,
            score=dual_s2.live.score,
            solved_count=dual_s2.live.solved_count,
            penalty=dual_s2.live.penalty,
            last_effective_at=dual_s2.live.last_effective_at,
            problem_states_json=dual_s2.problem_states_to_json(),
        ),
        StandingsParticipantRecord(
            user_id=3,
            username="charlie",
            display_name="Charlie",
            participation_status="active",
            submission_count=dual_s3.live.submission_count,
            score=dual_s3.live.score,
            solved_count=dual_s3.live.solved_count,
            penalty=dual_s3.live.penalty,
            last_effective_at=dual_s3.live.last_effective_at,
            problem_states_json=dual_s3.problem_states_to_json(),
        ),
        StandingsParticipantRecord(
            user_id=4,
            username="dave",
            display_name="Dave",
            participation_status="absent",
            submission_count=0,
            score=0,
            solved_count=0,
            penalty=0,
            last_effective_at=None,
            problem_states_json={},
        ),
    ]

    live_total, live_rows = build_ranked_standings_rows(
        ScoringMode.ICPC, cols, records, view_mode="live"
    )
    assert live_total == 3
    assert [(r["username"], r["rank"], r["solved_count"]) for r in live_rows] == [
        ("alice", 1, 2),
        ("bob", 2, 1),
        ("charlie", 3, 1),
        ("dave", None, 0),
    ]

    frozen_total, frozen_rows = build_ranked_standings_rows(
        ScoringMode.ICPC, cols, records, view_mode="frozen"
    )
    assert frozen_total == 3
    assert [(r["username"], r["rank"], r["solved_count"]) for r in frozen_rows] == [
        ("alice", 1, 1),
        ("bob", 1, 1),
        ("charlie", 3, 1),
        ("dave", None, 0),
    ]
    alice_frozen = next(r for r in frozen_rows if r["username"] == "alice")
    assert alice_frozen["problems"]["B"]["pending_after_freeze"] == 1
    assert alice_frozen["problems"]["B"]["solved"] is False

    etag = format_standings_etag(7, "frozen")
    assert etag == '"v7-frozen"'
    assert etag_matches_if_none_match(etag, '"v7-frozen"') is True
    assert etag_matches_if_none_match(etag, 'W/"v7-frozen"') is True
    assert etag_matches_if_none_match(etag, '"v6-frozen", "v7-frozen"') is True
    assert etag_matches_if_none_match(etag, '"v7-live"') is False


def test_standings_freeze_etag_lifecycle_finalization_upsolving_and_rejudge(tmp_path: Path) -> None:
    engine, session_factory = _make_sqlite_session()
    redis_cache = _InMemoryRedis()
    redis_mq = _InMemoryRedis()
    settings = _make_settings(tmp_path)
    try:
        with session_factory() as db:
            org_a = Organization(
                name="Org A",
                slug="org-a",
                timezone="Asia/Shanghai",
                status="active",
                max_low_inflight=2,
            )
            org_b = Organization(
                name="Org B",
                slug="org-b",
                timezone="Asia/Shanghai",
                status="active",
                max_low_inflight=2,
            )
            db.add_all([org_a, org_b])
            db.flush()

            teacher = User(
                org_id=org_a.id,
                username="teach_a",
                display_name="Teacher A",
                password_hash="x",
                role="teacher",
                status="active",
                must_change_password=False,
            )
            other_teacher = User(
                org_id=org_a.id,
                username="teach_unassigned",
                display_name="Unassigned Teacher",
                password_hash="x",
                role="teacher",
                status="active",
                must_change_password=False,
            )
            stu_1 = User(
                org_id=org_a.id,
                username="stu_1",
                display_name="Student 1",
                password_hash="x",
                role="student",
                status="active",
                must_change_password=False,
            )
            stu_2 = User(
                org_id=org_a.id,
                username="stu_2",
                display_name="Student 2",
                password_hash="x",
                role="student",
                status="active",
                must_change_password=False,
            )
            stu_absent = User(
                org_id=org_a.id,
                username="stu_absent",
                display_name="Absent Student",
                password_hash="x",
                role="student",
                status="active",
                must_change_password=False,
            )
            stu_org_b = User(
                org_id=org_b.id,
                username="stu_b",
                display_name="Student B",
                password_hash="x",
                role="student",
                status="active",
                must_change_password=False,
            )
            db.add_all([teacher, other_teacher, stu_1, stu_2, stu_absent, stu_org_b])
            db.flush()

            cls_a = Classroom(org_id=org_a.id, name="Class A", status="active")
            db.add(cls_a)
            db.flush()
            db.add(ClassTeacher(class_id=cls_a.id, teacher_id=teacher.id, org_id=org_a.id, is_lead=True))
            db.add_all(
                [
                    ClassStudent(class_id=cls_a.id, student_id=stu_1.id, org_id=org_a.id),
                    ClassStudent(class_id=cls_a.id, student_id=stu_2.id, org_id=org_a.id),
                    ClassStudent(class_id=cls_a.id, student_id=stu_absent.id, org_id=org_a.id),
                ]
            )

            prob = Problem(
                problem_code="P3001",
                visibility="private",
                status="published",
                origin_org_id=org_a.id,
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
                    title="Private Contest Sum",
                    description_md="Sum",
                    input_format_md="a b",
                    output_format_md="a+b",
                    constraints_and_hints_md="",
                    samples_json=[],
                )
            )
            rel1, sha1, sz1 = _write_test_bundle(tmp_path, "b-3001", 1)
            bundle_v1 = TestBundle(
                problem_id=prob.id,
                bundle_id="b-3001",
                version=1,
                provenance="manual",
                checker_type="standard",
                testcase_count=1,
                total_size_bytes=sz1,
                manifest_sha256=sha1,
                storage_path=rel1,
                uploaded_by=teacher.id,
            )
            db.add(bundle_v1)
            db.flush()
            prob.active_test_bundle_id = bundle_v1.id
            db.commit()

            scoped_teacher = _make_scoped(teacher, org_a)
            ctx_teacher = scoped_teacher.auth
            ctx_unassigned = _make_auth(other_teacher, org_a)
            ctx_stu1 = _make_auth(stu_1, org_a)
            ctx_stu2 = _make_auth(stu_2, org_a)
            ctx_org_b = _make_auth(stu_org_b, org_b)

            created = create_contest(
                db,
                scoped=scoped_teacher,
                payload=ContestCreateRequest(
                    title="Freeze & Rejudge Round",
                    scoring_mode=ScoringMode.ICPC,
                    enrollment_mode=EnrollmentMode.CLASSES,
                    start_at=T0,
                    end_at=T_END,
                    freeze_minutes_before_end=30,
                    problems=[ContestProblemInput(problem_id=prob.id, label="A")],
                    class_ids=[cls_a.id],
                ),
                testcases_dir=tmp_path,
                now_utc=T0 - dt.timedelta(hours=1),
            )
            publish_contest(
                db,
                scoped=scoped_teacher,
                contest_id=created.id,
                testcases_dir=tmp_path,
                now_utc=T0 - dt.timedelta(minutes=30),
            )
            contest_id = created.id

            other_contest = Contest(
                org_id=org_a.id,
                title="Still Running Contest",
                created_by=teacher.id,
                scoring_mode="icpc",
                enrollment_mode="org_open",
                status="running",
                start_at=T0,
                end_at=T_END + dt.timedelta(hours=5),
            )
            db.add(other_contest)
            db.flush()
            db.add(
                ContestProblem(
                    contest_id=other_contest.id,
                    problem_id=prob.id,
                    org_id=org_a.id,
                    label="A",
                    sort_order=0,
                    max_score=100,
                    wrong_penalty=20,
                )
            )
            db.add(
                Submission(
                    org_id=org_a.id,
                    user_id=stu_absent.id,
                    problem_id=prob.id,
                    judge_job_id="sub_other_active_1",
                    context_type="contest",
                    context_id=other_contest.id,
                    language="cpp17",
                    bundle_id="b-3001",
                    bundle_version=1,
                    status="finished",
                    verdict="AC",
                    passed_cases=1,
                    total_cases=1,
                    is_terminal=True,
                    created_at=T0 + dt.timedelta(minutes=5),
                    finished_at=T0 + dt.timedelta(minutes=5, seconds=2),
                )
            )
            db.commit()

        current_now = T0
        worker_ctx = WorkerContext(
            settings=settings,
            db_engine=engine,
            session_factory=session_factory,
            redis_clients=SimpleNamespace(cache=redis_cache, mq=redis_mq),  # type: ignore[arg-type]
            redactor=SimpleNamespace(),  # type: ignore[arg-type]
            clock=lambda: current_now,
        )
        rep_start = run_contest_lifecycle_once(worker_ctx)
        assert rep_start.started_count == 1
        with session_factory() as db:
            c_row = db.get(Contest, contest_id)
            assert c_row is not None and c_row.status == "running"
            cp_row = db.execute(
                select(ContestProblem).where(ContestProblem.contest_id == contest_id)
            ).scalar_one()
            assert cp_row.pinned_bundle_id == "b-3001"
            assert cp_row.pinned_bundle_version == 1

        with session_factory() as db:
            sub1 = Submission(
                org_id=org_a.id,
                user_id=stu_1.id,
                problem_id=prob.id,
                judge_job_id="sub_cnt_1",
                context_type="contest",
                context_id=contest_id,
                language="cpp17",
                bundle_id="b-3001",
                bundle_version=1,
                status="pending",
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=T0 + dt.timedelta(minutes=15),
            )
            sub2 = Submission(
                org_id=org_a.id,
                user_id=stu_2.id,
                problem_id=prob.id,
                judge_job_id="sub_cnt_2",
                context_type="contest",
                context_id=contest_id,
                language="cpp17",
                bundle_id="b-3001",
                bundle_version=1,
                status="pending",
                passed_cases=0,
                total_cases=1,
                is_terminal=False,
                created_at=T_FREEZE + dt.timedelta(minutes=5),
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
            sub1_id, sub2_id = sub1.id, sub2.id

        sub1_finish_ts = T0 + dt.timedelta(minutes=15, seconds=3)
        sub2_finish_ts = T_FREEZE + dt.timedelta(minutes=5, seconds=3)
        apply_submission_result(
            session_factory,
            redis_cache,  # type: ignore[arg-type]
            _terminal_event("sub_cnt_1", verdict="AC"),
            clock=lambda: sub1_finish_ts,
        )
        apply_submission_result(
            session_factory,
            redis_cache,  # type: ignore[arg-type]
            _terminal_event("sub_cnt_2", verdict="AC"),
            clock=lambda: sub2_finish_ts,
        )

        assert redis_cache.get(contest_standings_live_key(contest_id)) is not None
        assert redis_cache.get(contest_standings_frozen_key(contest_id)) is not None
        assert redis_cache.get(contest_standings_version_key(contest_id)) is not None

        with session_factory() as db:
            with pytest.raises(ApiError) as err_xorg:
                get_contest_standings(
                    db,
                    ctx=ctx_org_b,
                    contest_id=contest_id,
                    redis_cache=redis_cache,  # type: ignore[arg-type]
                    now_utc=T_FREEZE + dt.timedelta(minutes=10),
                )
            assert err_xorg.value.status_code == 404

            with pytest.raises(ApiError) as err_unassigned:
                get_contest_standings(
                    db,
                    ctx=ctx_unassigned,
                    contest_id=contest_id,
                    redis_cache=redis_cache,  # type: ignore[arg-type]
                    now_utc=T_FREEZE + dt.timedelta(minutes=10),
                )
            assert err_unassigned.value.status_code == 403

            nm_s, etag_s, pay_s = get_contest_standings(
                db,
                ctx=ctx_stu1,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T_FREEZE + dt.timedelta(minutes=10),
            )
            assert nm_s is False
            assert pay_s is not None
            assert pay_s["view_scope"] == "frozen"
            assert pay_s["is_frozen"] is True
            stu2_frozen = next(r for r in pay_s["rows"] if r["user_id"] == stu_2.id)
            assert stu2_frozen["solved_count"] == 0
            assert stu2_frozen["problems"]["A"]["pending_after_freeze"] == 1

            nm_304, etag_304, pay_304 = get_contest_standings(
                db,
                ctx=ctx_stu1,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                if_none_match=etag_s,
                now_utc=T_FREEZE + dt.timedelta(minutes=10),
            )
            assert nm_304 is True
            assert etag_304 == etag_s
            assert pay_304 is None

            _nm_t, _etag_t, pay_t = get_contest_standings(
                db,
                ctx=ctx_teacher,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T_FREEZE + dt.timedelta(minutes=10),
            )
            assert pay_t is not None and pay_t["view_scope"] == "live"
            stu2_live = next(r for r in pay_t["rows"] if r["user_id"] == stu_2.id)
            assert stu2_live["solved_count"] == 1

            redis_cache.flushall()
            assert redis_cache.get(contest_standings_live_key(contest_id)) is None
            _nm_reb, _etag_reb, pay_reb = get_contest_standings(
                db,
                ctx=ctx_teacher,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T_FREEZE + dt.timedelta(minutes=10),
            )
            assert pay_reb is not None and len(pay_reb["rows"]) == 2
            assert redis_cache.get(contest_standings_live_key(contest_id)) is not None

            unfreeze_contest(
                db,
                scoped=scoped_teacher,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T_FREEZE + dt.timedelta(minutes=12),
            )
            _nm_u, etag_u, pay_u = get_contest_standings(
                db,
                ctx=ctx_stu1,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T_FREEZE + dt.timedelta(minutes=13),
            )
            assert pay_u is not None and pay_u["view_scope"] == "live"
            assert etag_u != etag_s
            assert db.query(AuditLog).filter(AuditLog.action == "contest.unfrozen").count() == 1

        redis_cache.set(f"profile:analytics:{stu_1.id}", '{"cached":true}')
        current_now = T_END + dt.timedelta(seconds=5)
        rep_end = run_contest_lifecycle_once(worker_ctx)
        assert rep_end.ended_count == 1
        assert rep_end.finalized_count == 1
        assert redis_cache.get(f"profile:analytics:{stu_1.id}") is None

        with session_factory() as db:
            c_fin = db.get(Contest, contest_id)
            assert c_fin is not None and c_fin.status == "finalized"
            parts = db.execute(
                select(ContestParticipant).where(ContestParticipant.contest_id == contest_id)
            ).scalars().all()
            by_uid = {p.user_id: p for p in parts}
            assert len(by_uid) == 3
            assert by_uid[stu_1.id].final_rank == 1
            assert by_uid[stu_1.id].total_participants == 2
            assert by_uid[stu_2.id].final_rank == 2
            assert by_uid[stu_2.id].total_participants == 2
            assert by_uid[stu_absent.id].participation_status == ParticipationStatus.ABSENT.value
            assert by_uid[stu_absent.id].final_rank is None
            assert by_uid[stu_absent.id].total_participants == 2

            ups_1 = db.get(UserProblemStatus, (stu_1.id, prob.id))
            assert ups_1 is not None and ups_1.status == "ac"
            assert ups_1.first_ac_at == sub1_finish_ts
            assert db.get(UserProblemStatus, (stu_absent.id, prob.id)) is None
            prob_after_fin = db.get(Problem, prob.id)
            assert prob_after_fin is not None
            assert prob_after_fin.submission_count == 2
            assert prob_after_fin.accepted_count == 2

            assert (
                finalize_contest(
                    db,
                    redis_cache,  # type: ignore[arg-type]
                    contest_id=contest_id,
                    now=current_now + dt.timedelta(seconds=10),
                    force_recompute=False,
                )
                is False
            )
            assert (
                finalize_contest(
                    db,
                    redis_cache,  # type: ignore[arg-type]
                    contest_id=contest_id,
                    now=current_now + dt.timedelta(seconds=10),
                    force_recompute=True,
                )
                is True
            )
            prob_rechecked = db.get(Problem, prob.id)
            assert prob_rechecked is not None and prob_rechecked.submission_count == 2

            with pytest.raises(ApiError) as err_edit:
                update_contest(
                    db,
                    scoped=scoped_teacher,
                    contest_id=contest_id,
                    payload=ContestUpdateRequest(title="Illegal Edit"),
                    now_utc=current_now,
                )
            assert err_edit.value.status_code == 409

            with pytest.raises(ApiError) as err_ups_disabled:
                create_upsolve_submission(
                    db,
                    ctx=ctx_stu1,
                    contest_id=contest_id,
                    label="A",
                    payload=SubmissionCreateRequest(language="cpp17", source_code="int main(){}"),
                    redis_cache=redis_cache,  # type: ignore[arg-type]
                    redis_mq=redis_mq,  # type: ignore[arg-type]
                    settings=settings,
                    now_utc=current_now,
                )
            assert err_ups_disabled.value.code == "UPSOLVING_DISABLED"

            update_contest(
                db,
                scoped=scoped_teacher,
                contest_id=contest_id,
                payload=ContestUpdateRequest(upsolving_enabled=True),
                now_utc=current_now,
            )
            assert db.get(Problem, prob.id).visibility == "private"  # type: ignore[union-attr]

            ups_sub = create_upsolve_submission(
                db,
                ctx=_make_auth(stu_absent, org_a),
                contest_id=contest_id,
                label="A",
                payload=SubmissionCreateRequest(language="cpp17", source_code="int main(){}"),
                redis_cache=redis_cache,  # type: ignore[arg-type]
                redis_mq=redis_mq,  # type: ignore[arg-type]
                settings=settings,
                now_utc=current_now,
            )
            assert ups_sub.context_type == "upsolving"
            assert ups_sub.context_id == contest_id
            assert redis_mq.streams[-1][0] == STREAM_JOBS_NORMAL
            ups_job_id = ups_sub.judge_job_id

        apply_submission_result(
            session_factory,
            redis_cache,  # type: ignore[arg-type]
            _terminal_event(ups_job_id, verdict="AC"),
            clock=lambda: current_now + dt.timedelta(seconds=2),
        )
        with session_factory() as db:
            ups_absent = db.get(UserProblemStatus, (stu_absent.id, prob.id))
            assert ups_absent is not None and ups_absent.status == "ac"
            part_absent = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest_id,
                    ContestParticipant.user_id == stu_absent.id,
                )
            ).scalar_one()
            assert part_absent.participation_status == "absent"
            assert part_absent.final_rank is None
            assert part_absent.submission_count == 0

            rel2, sha2, sz2 = _write_test_bundle(tmp_path, "b-3001", 2)
            bundle_v2 = TestBundle(
                problem_id=prob.id,
                bundle_id="b-3001",
                version=2,
                provenance="manual",
                checker_type="standard",
                testcase_count=1,
                total_size_bytes=sz2,
                manifest_sha256=sha2,
                storage_path=rel2,
                uploaded_by=teacher.id,
            )
            db.add(bundle_v2)
            db.flush()
            prob_obj = db.get(Problem, prob.id)
            assert prob_obj is not None
            prob_obj.active_test_bundle_id = bundle_v2.id
            tgen = TestcaseGenJob(
                job_uuid="11111111-1111-1111-1111-111111111111",
                problem_id=prob.id,
                org_id=org_a.id,
                triggered_by=teacher.id,
                mode="ai_auto",
                status="analyzing",
            )
            db.add(tgen)
            db.commit()

            teach_detail = get_teach_contest_detail(
                db, scoped=scoped_teacher, contest_id=contest_id, now_utc=current_now
            )
            assert teach_detail.problems[0].update_available is True
            assert teach_detail.problems[0].latest_bundle_version == 2
            assert teach_detail.problems[0].pinned_bundle_version == 1

            rj_resp = trigger_contest_rejudge(
                db,
                scoped=scoped_teacher,
                contest_id=contest_id,
                payload=ContestRejudgeRequest(upgrade_pinned_bundle=True),
                redis_cache=redis_cache,  # type: ignore[arg-type]
                settings=settings,
                now_utc=current_now,
            )
            assert rj_resp.queued_count == 2
            assert rj_resp.upgraded_problem_ids == [prob.id]
            assert db.query(AuditLog).filter(AuditLog.action == "contest.bundle_upgraded").count() == 1
            assert db.query(AuditLog).filter(AuditLog.action == "contest.rejudge_triggered").count() == 1

            status_before = get_contest_rejudge_status(
                db,
                scoped=scoped_teacher,
                contest_id=contest_id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
            )
            assert status_before.pending_count == 2
            assert status_before.queued_count == 2
            assert status_before.in_progress is True

        dispatched_1 = drain_contest_rejudge_queues_once(worker_ctx)
        assert dispatched_1 == 1
        assert redis_mq.streams[-1][0] == STREAM_JOBS_LOW
        rj1_payload = json.loads(redis_mq.streams[-1][1]["payload"])
        assert rj1_payload["priority"] == "low"
        assert rj1_payload["payload"]["test_bundle"]["version"] == "2"
        rj1_job_id = rj1_payload["job_id"]
        assert redis_cache.llen(contest_rejudge_pending_key(org_a.id)) == 1
        assert redis_cache.zcount(org_low_inflight_key(org_a.id), "(0", "+inf") == 2

        assert drain_contest_rejudge_queues_once(worker_ctx) == 0

        apply_submission_result(
            session_factory,
            redis_cache,  # type: ignore[arg-type]
            _terminal_event(rj1_job_id, verdict="WA", raw_score=0.0, max_score=100.0),
            clock=lambda: current_now + dt.timedelta(seconds=5),
        )
        with session_factory() as db:
            ups_1_reverted = db.get(UserProblemStatus, (stu_1.id, prob.id))
            assert ups_1_reverted is not None
            assert ups_1_reverted.status == "attempted"
            assert ups_1_reverted.first_ac_at is None

        dispatched_2 = drain_contest_rejudge_queues_once(worker_ctx)
        assert dispatched_2 == 1
        rj2_job_id = json.loads(redis_mq.streams[-1][1]["payload"])["job_id"]
        apply_submission_result(
            session_factory,
            redis_cache,  # type: ignore[arg-type]
            _terminal_event(rj2_job_id, verdict="AC", raw_score=100.0, max_score=100.0),
            clock=lambda: current_now + dt.timedelta(seconds=6),
        )

        with session_factory() as db:
            p1 = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest_id,
                    ContestParticipant.user_id == stu_1.id,
                )
            ).scalar_one()
            p2 = db.execute(
                select(ContestParticipant).where(
                    ContestParticipant.contest_id == contest_id,
                    ContestParticipant.user_id == stu_2.id,
                )
            ).scalar_one()
            assert p2.final_rank == 1
            assert p2.solved_count == 1
            assert p1.final_rank == 2
            assert p1.solved_count == 0

            org_obj = db.get(Organization, org_a.id)
            assert org_obj is not None
            org_obj.max_low_inflight = 0
            db.commit()

            trigger_contest_rejudge(
                db,
                scoped=scoped_teacher,
                contest_id=contest_id,
                payload=ContestRejudgeRequest(submission_ids=[sub1_id, sub2_id]),
                redis_cache=redis_cache,  # type: ignore[arg-type]
                settings=settings,
                now_utc=current_now + dt.timedelta(seconds=10),
            )
            assert redis_cache.llen(contest_rejudge_pending_key(org_a.id)) == 2
            trans = transition_organization_status(
                db,
                redis_cache,  # type: ignore[arg-type]
                org_id=org_a.id,
                new_status=OrgStatus.SUSPENDED,
                reason="Policy check",
            )
            assert trans.cancelled_rejudge_jobs == 2
            assert redis_cache.llen(contest_rejudge_pending_key(org_a.id)) == 0
            assert str(org_a.id) not in redis_cache.smembers(REJUDGE_PENDING_ORGS_KEY)
            s1_restored = db.get(Submission, sub1_id)
            s2_restored = db.get(Submission, sub2_id)
            assert s1_restored is not None and s1_restored.is_terminal is True and s1_restored.verdict == "WA"
            assert s2_restored is not None and s2_restored.is_terminal is True and s2_restored.verdict == "AC"
    finally:
        engine.dispose()


def test_oi_blind_standings_and_exam_standings_hidden_and_worker_tasks(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    task_names = {t.name for t in build_default_worker_tasks(settings)}
    assert "contest_lifecycle_manager" in task_names
    assert "contest_rejudge_dispatcher" in task_names

    engine, session_factory = _make_sqlite_session()
    redis_cache = _InMemoryRedis()
    try:
        with session_factory() as db:
            org = Organization(name="Org OI", slug="org-oi", timezone="Asia/Shanghai", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id,
                username="oi_teach",
                display_name="OI Teacher",
                password_hash="x",
                role="teacher",
                status="active",
                must_change_password=False,
            )
            student = User(
                org_id=org.id,
                username="oi_stu",
                display_name="OI Student",
                password_hash="x",
                role="student",
                status="active",
                must_change_password=False,
            )
            db.add_all([teacher, student])
            db.flush()

            contest = Contest(
                org_id=org.id,
                title="OI Blind Round",
                created_by=teacher.id,
                scoring_mode="oi",
                enrollment_mode="org_open",
                status="running",
                start_at=T0,
                end_at=T_END,
                standings_version=1,
            )
            db.add(contest)
            db.flush()
            prob = Problem(
                problem_code="P3100",
                visibility="org_only",
                status="published",
                origin_org_id=org.id,
                created_by=teacher.id,
                source_platform="local",
                difficulty="medium",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            db.add(prob)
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
                )
            )
            db.add(
                ContestParticipant(
                    contest_id=contest.id,
                    org_id=org.id,
                    user_id=student.id,
                    enrolled_via="self",
                    participation_status="active",
                    submission_count=1,
                    score=100,
                    solved_count=1,
                    penalty=0,
                    last_effective_at=T0 + dt.timedelta(minutes=20),
                    problem_states_json={
                        "A": {
                            "problem_id": prob.id,
                            "label": "A",
                            "score": 100,
                            "max_score": 100,
                            "solved": True,
                            "total_attempts": 1,
                            "wrong_attempts": 0,
                            "last_verdict": "AC",
                            "live": {
                                "problem_id": prob.id,
                                "label": "A",
                                "attempts": 1,
                                "wrong_before_ac": 0,
                                "solved": True,
                                "score": 100,
                                "max_score": 100,
                                "penalty": 0,
                                "last_verdict": "AC",
                            },
                            "frozen": {
                                "problem_id": prob.id,
                                "label": "A",
                                "attempts": 1,
                                "wrong_before_ac": 0,
                                "solved": True,
                                "score": 100,
                                "max_score": 100,
                                "penalty": 0,
                                "last_verdict": "AC",
                                "pending_after_freeze": 0,
                            },
                        }
                    },
                    joined_at=T0,
                    updated_at=T0,
                )
            )
            db.commit()

            ctx_student = _make_auth(student, org)
            ctx_teacher = _make_auth(teacher, org)

            _nm_s, etag_blind, pay_s = get_contest_standings(
                db,
                ctx=ctx_student,
                contest_id=contest.id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T0 + dt.timedelta(minutes=30),
            )
            assert pay_s is not None
            assert pay_s["view_scope"] == "oi_blind"
            assert pay_s["blind_masked"] is True
            assert pay_s["rows"][0]["score"] is None
            assert pay_s["rows"][0]["rank"] is None
            assert pay_s["rows"][0]["problems"]["A"]["score"] is None
            assert pay_s["rows"][0]["problems"]["A"]["attempts"] == 1

            _nm_t, _etag_t, pay_t = get_contest_standings(
                db,
                ctx=ctx_teacher,
                contest_id=contest.id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                now_utc=T0 + dt.timedelta(minutes=30),
            )
            assert pay_t is not None
            assert pay_t["view_scope"] == "live"
            assert pay_t["rows"][0]["score"] == 100

            _nm_end, etag_live, pay_end = get_contest_standings(
                db,
                ctx=ctx_student,
                contest_id=contest.id,
                redis_cache=redis_cache,  # type: ignore[arg-type]
                if_none_match=etag_blind,
                now_utc=T_END,
            )
            assert _nm_end is False
            assert etag_live != etag_blind
            assert pay_end is not None and pay_end["rows"][0]["score"] == 100

            contest.hide_standings_from_students = True
            db.commit()
            with pytest.raises(ApiError) as err_hidden:
                get_contest_standings(
                    db,
                    ctx=ctx_student,
                    contest_id=contest.id,
                    redis_cache=redis_cache,  # type: ignore[arg-type]
                    now_utc=T_END,
                )
            assert err_hidden.value.status_code == 403
            assert err_hidden.value.code == "EXAM_STANDINGS_HIDDEN"
    finally:
        engine.dispose()


def test_worker_and_main_import_without_circular_dependency() -> None:
    for expr in (
        "import app.worker",
        "import app.main",
        "import app.modules.contests.lifecycle",
        "import app.modules.contests.rejudge",
        "import app.modules.submissions.result_handler",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", expr],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{expr} failed: {proc.stderr}"
