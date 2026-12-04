from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import Base
from app.models import (
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    Classroom,
    ClassStudent,
    MediaAsset,
    Organization,
    OrgExport,
    Problem,
    ProblemStatement,
    TestBundle,
    TestcaseGenJob,
    User,
)
from app.models.org_user import utc_now
from app.modules.audit.context import (
    AuditContextMiddleware,
    AuditRequestContext,
    extract_client_ip,
    extract_user_agent,
    get_audit_request_context,
    set_audit_request_context,
    reset_audit_request_context,
)
from app.modules.audit.recorder import DatabaseAuditRecorder
from app.modules.audit.service import (
    AuditLogFilters,
    query_audit_logs,
    render_audit_logs_csv_chunks,
)
from app.modules.auth.audit import AuditEvent
from app.modules.auth.errors import ApiError
from app.modules.importer.service import parse_import_zip_bytes
from app.modules.org_exports.builder import (
    build_org_export_zip_atomic,
    resolve_export_zip_path,
    serialize_export_user,
)
from app.modules.org_exports.service import (
    OrgExportWorkerPool,
    _expire_export_row,
    prepare_org_export_download,
    purge_expired_org_exports,
)
from app.modules.orgs.quotas import (
    acquire_org_judge_slot,
    assert_org_active_for_execution,
    enforce_and_charge_org_storage,
    enforce_entity_quota,
    get_org_judge_inflight,
    release_org_judge_slot,
)
from app.modules.orgs.service import bulk_import_students_into_class
from app.modules.submissions.reconcile import reconcile_platform_counters
from app.modules.testcase_gen.worker_runner import TestcaseGenWorkerPool


@pytest.fixture()
def sqlite_sf() -> sessionmaker[Session]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _seed_org_and_users(db: Session) -> tuple[Organization, User, User]:
    org = Organization(
        name="Alpha Academy",
        slug="alpha-academy",
        timezone="Asia/Shanghai",
        status="active",
        max_students=5,
        max_teachers=2,
        max_classes=3,
        max_storage_bytes=4096,
        max_concurrent_submissions=2,
        max_low_inflight=1,
    )
    db.add(org)
    db.flush()
    super_admin = User(
        org_id=None,
        username="sa_unit",
        display_name="Super Admin",
        password_hash="argon2id$super_secret_hash_value",
        role="super_admin",
        status="active",
        must_change_password=False,
    )
    org_admin = User(
        org_id=org.id,
        username="oa_unit",
        display_name="Org Admin",
        password_hash="argon2id$org_admin_secret_hash",
        role="org_admin",
        status="active",
        must_change_password=False,
    )
    db.add_all([super_admin, org_admin])
    db.commit()
    return org, super_admin, org_admin


def test_audit_context_extract_ip_and_user_agent_trust_boundaries() -> None:
    headers_xff = {
        "x-forwarded-for": "1.2.3.4, 203.0.113.55, 10.0.0.2",
        "user-agent": "TestAgent/1.0",
    }
    assert (
        extract_client_ip(
            "172.18.0.5",
            headers_xff,
            forwarded_allow_ips="127.0.0.1,10.0.0.0/8,172.16.0.0/12",
        )
        == "203.0.113.55"
    )
    assert (
        extract_client_ip(
            "198.51.100.9",
            headers_xff,
            forwarded_allow_ips="127.0.0.1,10.0.0.0/8,172.16.0.0/12",
        )
        == "198.51.100.9"
    )
    assert (
        extract_client_ip(
            "127.0.0.1",
            {"x-forwarded-for": "1.2.3.4, not-a-valid-ip"},
            forwarded_allow_ips="127.0.0.1",
        )
        == "127.0.0.1"
    )
    assert (
        extract_client_ip(
            "not-an-ip",
            {"x-forwarded-for": "203.0.113.55"},
            forwarded_allow_ips="127.0.0.1",
        )
        is None
    )
    assert (
        extract_client_ip(
            "198.51.100.9",
            {"x-forwarded-for": "1.2.3.4, 203.0.113.55"},
            forwarded_allow_ips="*",
        )
        == "203.0.113.55"
    )

    assert len(extract_user_agent({"user-agent": "A" * 400}) or "") == 255
    assert extract_user_agent({"user-agent": "   "}) is None

    app = FastAPI()
    app.state.settings = SimpleNamespace(forwarded_allow_ips="*")
    app.add_middleware(AuditContextMiddleware)
    captured: dict[str, str | None] = {}

    @app.get("/probe")
    def _probe() -> dict[str, str | None]:
        ctx = get_audit_request_context()
        captured["ip"] = ctx.ip_address
        captured["ua"] = ctx.user_agent
        return captured

    client = TestClient(app)
    resp = client.get(
        "/probe",
        headers={"X-Forwarded-For": "203.0.113.77", "User-Agent": "PlaywrightProbe/9"},
    )
    assert resp.status_code == 200
    assert captured == {"ip": "203.0.113.77", "ua": "PlaywrightProbe/9"}
    assert get_audit_request_context() == AuditRequestContext()


def test_database_audit_recorder_redacts_secrets_and_csv_neutralizes_formulas(
    sqlite_sf: sessionmaker[Session],
) -> None:
    with sqlite_sf() as db:
        org, sa, _oa = _seed_org_and_users(db)

    emitted: list[AuditEvent] = []

    class _FakeStructured:
        def record(self, event: AuditEvent) -> None:
            emitted.append(event)

    recorder = DatabaseAuditRecorder(sqlite_sf, structured_recorder=_FakeStructured())
    token = set_audit_request_context(
        AuditRequestContext(ip_address="203.0.113.42", user_agent="=HYPERLINK(\"http://evil\")")
    )
    try:
        recorder.record(
            AuditEvent(
                event_type="org.quotas_updated",
                actor_user_id=sa.id,
                actor_username=sa.username,
                actor_role="super_admin",
                target_org_id=org.id,
                resource_type="organization",
                resource_id=f"=SUM(1,2):{org.id}",
                metadata={
                    "password": "plain-secret-never-store",
                    "api_token": "alg_imp_should_be_redacted",
                    "note": "+cmd|' /C calc'!A0",
                },
            )
        )
    finally:
        reset_audit_request_context(token)

    assert len(emitted) == 1
    with sqlite_sf() as db:
        listing = query_audit_logs(db, filters=AuditLogFilters(acting_org_id=org.id))
        assert listing.total == 1
        item = listing.items[0]
        assert item.ip_address == "203.0.113.42"
        assert item.summary_json["password"] == "[REDACTED]"
        assert item.summary_json["api_token"] == "[REDACTED]"
        assert item.summary_json["note"] == "+cmd|' /C calc'!A0"

        raw_csv = b"".join(render_audit_logs_csv_chunks(db, filters=AuditLogFilters())).decode("utf-8")
        rows = list(csv.reader(io.StringIO(raw_csv)))
        assert len(rows) == 2
        data_row = rows[1]
        assert data_row[9].startswith("'=SUM(1,2):")
        assert data_row[11].startswith("'=HYPERLINK(")
        assert "plain-secret-never-store" not in raw_csv
        assert "alg_imp_should_be_redacted" not in raw_csv


def test_entity_quota_and_atomic_bulk_import_rejection(
    sqlite_sf: sessionmaker[Session],
) -> None:
    with sqlite_sf() as db:
        org, _sa, _oa = _seed_org_and_users(db)
        org.max_students = 2
        cls = Classroom(org_id=org.id, name="Class A", status="active")
        db.add(cls)
        db.flush()
        existing_student = User(
            org_id=org.id,
            username="stu_existing",
            display_name="Existing Student",
            password_hash="hash",
            role="student",
            status="active",
        )
        db.add(existing_student)
        db.commit()

        enforce_entity_quota(db, org_id=org.id, kind="students", incoming_count=1, lock_org=False)
        with pytest.raises(ApiError) as exc_single:
            enforce_entity_quota(db, org_id=org.id, kind="students", incoming_count=2, lock_org=False)
        assert exc_single.value.status_code == 422
        assert exc_single.value.code == "QUOTA_EXCEEDED"

        csv_payload = b"username,display_name\nstu_bulk_1,Bulk One\nstu_bulk_2,Bulk Two\n"
        with pytest.raises(ApiError) as exc_bulk:
            bulk_import_students_into_class(
                db,
                cls=cls,
                org_slug=org.slug,
                filename="students.csv",
                content=csv_payload,
            )
        assert exc_bulk.value.status_code == 422
        assert exc_bulk.value.code == "QUOTA_EXCEEDED"

        created_students = db.execute(
            select(User.username).where(User.org_id == org.id, User.role == "student")
        ).scalars().all()
        assert created_students == ["stu_existing"]


def test_storage_quota_and_reconcile_includes_org_bundles_excludes_public_bundles(
    sqlite_sf: sessionmaker[Session],
) -> None:
    with sqlite_sf() as db:
        org, sa, oa = _seed_org_and_users(db)
        org.max_storage_bytes = 1000
        db.commit()

        enforce_and_charge_org_storage(db, org_id=org.id, delta_bytes=600, charge=True)
        db.commit()
        db.refresh(org)
        assert org.storage_used_bytes == 600

        with pytest.raises(ApiError) as exc_over:
            enforce_and_charge_org_storage(db, org_id=org.id, delta_bytes=401, charge=False)
        assert exc_over.value.status_code == 422
        assert exc_over.value.code == "STORAGE_QUOTA_EXCEEDED"

        p_org = Problem(
            problem_code="P_ORG_1",
            origin_org_id=org.id,
            visibility="org_only",
            status="published",
            difficulty="easy",
            created_by=oa.id,
        )
        p_pub = Problem(
            problem_code="P_PUB_1",
            origin_org_id=org.id,
            visibility="platform_public",
            status="published",
            difficulty="easy",
            created_by=sa.id,
        )
        db.add_all([p_org, p_pub])
        db.flush()

        db.add(
            MediaAsset(
                public_id="11111111-1111-1111-1111-111111111111",
                org_id=org.id,
                problem_id=p_org.id,
                uploaded_by=oa.id,
                storage_rel_path="a.png",
                mime_type="image/png",
                size_bytes=250,
                sha256="a" * 64,
                status="attached",
            )
        )
        db.add(
            TestBundle(
                problem_id=p_org.id,
                bundle_id="tb_org_1",
                version=1,
                storage_path="1/v1",
                manifest_sha256="b" * 64,
                total_size_bytes=350,
                testcase_count=2,
                checker_type="standard",
                provenance="manual",
                uploaded_by=oa.id,
            )
        )
        db.add(
            TestBundle(
                problem_id=p_pub.id,
                bundle_id="tb_pub_1",
                version=1,
                storage_path="2/v1",
                manifest_sha256="c" * 64,
                total_size_bytes=9999,
                testcase_count=2,
                checker_type="standard",
                provenance="manual",
                uploaded_by=sa.id,
            )
        )
        org.storage_used_bytes = 99999
        db.commit()

        summary = reconcile_platform_counters(db)
        assert summary.organizations_updated == 1
        db.refresh(org)
        assert org.storage_used_bytes == 600


def test_org_judge_slot_acquire_limit_idempotent_release_and_expiry_self_heal() -> None:
    class _MiniRedis:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}
            self.zsets: dict[str, dict[str, float]] = {}

        def get(self, key: str) -> str | None:
            return self.kv.get(key)

        def delete(self, key: str) -> int:
            removed = 1 if self.kv.pop(key, None) is not None else 0
            if self.zsets.pop(key, None) is not None:
                removed = 1
            return removed

        def zcount(self, key: str, min_score: str | float, _max_score: str | float) -> int:
            bucket = self.zsets.get(key, {})
            exclusive = isinstance(min_score, str) and min_score.startswith("(")
            threshold = float(min_score[1:] if exclusive else min_score)
            if exclusive:
                return sum(1 for score in bucket.values() if score > threshold)
            return sum(1 for score in bucket.values() if score >= threshold)

        def eval(self, script: str, _numkeys: int, *args: Any) -> list[int]:
            zset_key, job_key = str(args[0]), str(args[1])
            bucket = self.zsets.setdefault(zset_key, {})
            if "ZADD" in script:
                limit, org_id = int(args[2]), str(args[3])
                now_ms, expire_at_ms = float(args[4]), float(args[5])
                job_id = str(args[7])
                for mid in [k for k, score in bucket.items() if score <= now_ms]:
                    del bucket[mid]
                if job_id in bucket:
                    bucket[job_id] = expire_at_ms
                    self.kv[job_key] = org_id
                    return [1, len(bucket)]
                cur = len(bucket)
                if limit >= 0 and cur >= limit:
                    if cur == 0:
                        self.zsets.pop(zset_key, None)
                    return [0, cur]
                bucket[job_id] = expire_at_ms
                self.kv[job_key] = org_id
                return [1, cur + 1]
            now_ms, job_id = float(args[2]), str(args[3])
            for mid in [k for k, score in bucket.items() if score <= now_ms]:
                del bucket[mid]
            removed = 1 if bucket.pop(job_id, None) is not None else 0
            self.kv.pop(job_key, None)
            if not bucket:
                self.zsets.pop(zset_key, None)
                return [removed, 0]
            return [removed, len(bucket)]

    rc: Any = _MiniRedis()
    t0 = 1_700_000_000_000
    r1 = acquire_org_judge_slot(rc, org_id=10, job_id="j1", max_concurrent=2, ttl_seconds=60, now_ms=t0)
    r2 = acquire_org_judge_slot(rc, org_id=10, job_id="j2", max_concurrent=2, ttl_seconds=60, now_ms=t0 + 10_000)
    r3 = acquire_org_judge_slot(rc, org_id=10, job_id="j3", max_concurrent=2, ttl_seconds=60, now_ms=t0 + 20_000)
    assert (r1.allowed, r1.inflight) == (True, 1)
    assert (r2.allowed, r2.inflight) == (True, 2)
    assert (r3.allowed, r3.inflight) == (False, 2)
    assert get_org_judge_inflight(rc, 10, now_ms=t0 + 20_000) == 2  # type: ignore[arg-type]

    assert release_org_judge_slot(rc, job_id="j1", org_id=None, now_ms=t0 + 25_000) is True
    assert release_org_judge_slot(rc, job_id="j1", org_id=None, now_ms=t0 + 25_000) is False
    r3_retry = acquire_org_judge_slot(rc, org_id=10, job_id="j3", max_concurrent=2, ttl_seconds=60, now_ms=t0 + 30_000)
    assert (r3_retry.allowed, r3_retry.inflight) == (True, 2)

    assert get_org_judge_inflight(rc, 10, now_ms=t0 + 75_000) == 1  # type: ignore[arg-type]
    r4 = acquire_org_judge_slot(rc, org_id=10, job_id="j4", max_concurrent=2, ttl_seconds=60, now_ms=t0 + 75_000)  # type: ignore[arg-type]
    assert (r4.allowed, r4.inflight) == (True, 2)


def test_testcase_gen_pool_respects_per_org_low_inflight_and_cancels_inactive_org_jobs(
    sqlite_sf: sessionmaker[Session],
    sample_settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sqlite_sf() as db:
        org_active, _sa, oa = _seed_org_and_users(db)
        org_active.max_low_inflight = 1
        org_susp = Organization(
            name="Suspended Org",
            slug="suspended-org",
            timezone="UTC",
            status="suspended",
            max_low_inflight=2,
        )
        db.add(org_susp)
        db.flush()
        p1 = Problem(
            problem_code="TG1",
            origin_org_id=org_active.id,
            visibility="org_only",
            status="draft",
            difficulty="easy",
            created_by=oa.id,
        )
        p2 = Problem(
            problem_code="TG2",
            origin_org_id=org_susp.id,
            visibility="org_only",
            status="draft",
            difficulty="easy",
            created_by=oa.id,
        )
        db.add_all([p1, p2])
        db.flush()

        running_job = TestcaseGenJob(
            job_uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1",
            problem_id=p1.id,
            org_id=org_active.id,
            triggered_by=oa.id,
            mode="ai_auto",
            status="analyzing",
        )
        queued_capped = TestcaseGenJob(
            job_uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2",
            problem_id=p1.id,
            org_id=org_active.id,
            triggered_by=oa.id,
            mode="ai_auto",
            status="queued",
        )
        queued_suspended = TestcaseGenJob(
            job_uuid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa3",
            problem_id=p2.id,
            org_id=org_susp.id,
            triggered_by=oa.id,
            mode="ai_auto",
            status="queued",
        )
        db.add_all([running_job, queued_capped, queued_suspended])
        db.commit()

        settings = sample_settings.model_copy(
            update={
                "testgen_max_concurrency": 4,
                "testgen_batch_wait_timeout_seconds": 60,
                "testgen_default_org_max_low_inflight": 2,
            }
        )
        pool = TestcaseGenWorkerPool(settings=settings)
        pool._startup_recovered = True
        pool._inflight_job_ids.add(running_job.id)
        from concurrent.futures import Future

        dispatched: list[int] = []

        def _fake_submit(_fn: Any, job_id: int) -> Future[None]:
            dispatched.append(job_id)
            fut: Future[None] = Future()
            fut.set_result(None)
            return fut

        monkeypatch.setattr(
            pool,
            "_pool",
            SimpleNamespace(
                submit=_fake_submit,
                shutdown=lambda wait=True, cancel_futures=False: None,
            ),
        )
        fake_ctx = cast(
            Any,
            SimpleNamespace(
                session_factory=sqlite_sf,
                settings=settings,
                redis_clients=SimpleNamespace(mq=object(), cache=object()),
            ),
        )

        claimed_count = pool.poll_and_dispatch_once(fake_ctx)
        assert claimed_count == 0

        db.expire_all()
        db.refresh(queued_suspended)
        assert queued_suspended.status == "cancelled"
        assert queued_suspended.error_code == "ORG_INACTIVE"

        db.refresh(queued_capped)
        assert queued_capped.status == "queued"

        org_active.max_low_inflight = None
        db.commit()
        claimed_unlimited = pool.poll_and_dispatch_once(fake_ctx)
        pool.shutdown(wait=True)
        assert claimed_unlimited == 1
        assert dispatched == [queued_capped.id]


def test_org_export_zip_builder_safety_roundtrip_and_24h_gc(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        resolve_export_zip_path(tmp_path, "../escape.zip")
    with pytest.raises(ValueError):
        resolve_export_zip_path(tmp_path, "sub/dir.zip")

    exports_dir = tmp_path / "exports"
    assets_dir = tmp_path / "assets"
    testcases_dir = tmp_path / "testcases"

    with sqlite_sf() as db:
        org, _sa, oa = _seed_org_and_users(db)
        serialized = serialize_export_user(oa)
        assert "password_hash" not in serialized
        assert "argon2id" not in json.dumps(serialized)

        cls = Classroom(org_id=org.id, name="OI Class 1", status="active")
        db.add(cls)
        db.flush()
        student = User(
            org_id=org.id,
            username="stu_exp_1",
            display_name="Export Student",
            password_hash="argon2id$must_never_appear_in_zip",
            role="student",
            status="active",
        )
        db.add(student)
        db.flush()
        db.add(ClassStudent(class_id=cls.id, student_id=student.id, org_id=org.id))
        att_sess = AttendanceSession(
            org_id=org.id,
            class_id=cls.id,
            created_by=oa.id,
            title="Unit Roll Call",
            checkin_code="123456",
            status="open",
            opens_at=utc_now(),
            late_until=utc_now() + dt.timedelta(minutes=5),
            closes_at=utc_now() + dt.timedelta(minutes=30),
        )
        db.add(att_sess)
        db.flush()
        att_rec = AttendanceRecord(
            org_id=org.id,
            session_id=att_sess.id,
            student_id=student.id,
            status="present",
            checked_in_at=utc_now(),
            updated_by=oa.id,
        )
        db.add(att_rec)
        db.flush()
        db.add(
            AttendanceAuditLog(
                org_id=org.id,
                session_id=att_sess.id,
                record_id=att_rec.id,
                student_id=student.id,
                actor_user_id=oa.id,
                from_status="absent",
                to_status="present",
                note="manual override",
            )
        )

        problem = Problem(
            problem_code="EXP001",
            origin_org_id=org.id,
            visibility="org_only",
            status="published",
            difficulty="easy",
            source_platform="local",
            external_id="EXT_EXP_1",
            time_limit_ms=1000,
            memory_limit_kb=262144,
            created_by=oa.id,
        )
        db.add(problem)
        db.flush()

        asset_pid = "22222222-2222-2222-2222-222222222222"
        (assets_dir / "ab").mkdir(parents=True, exist_ok=True)
        png_bytes = b"\x89PNG\r\n\x1a\nfake-png-content"
        (assets_dir / "ab" / "sample.png").write_bytes(png_bytes)
        db.add(
            MediaAsset(
                public_id=asset_pid,
                org_id=org.id,
                problem_id=problem.id,
                uploaded_by=oa.id,
                storage_rel_path="ab/sample.png",
                mime_type="image/png",
                size_bytes=len(png_bytes),
                sha256=hashlib.sha256(png_bytes).hexdigest(),
                status="attached",
            )
        )
        db.add(
            ProblemStatement(
                problem_id=problem.id,
                lang="en",
                title="Sum Two Numbers",
                description_md=f"Add $a+b$. ![fig](/api/v1/assets/{asset_pid})",
                input_format_md="Two integers.",
                output_format_md="One integer.",
                constraints_and_hints_md="1 <= a,b <= 100",
                samples_json=[{"input": "1 2\n", "output": "3\n"}],
                is_original=True,
            )
        )

        bundle_dir = testcases_dir / str(problem.id) / "v1"
        (bundle_dir / "cases").mkdir(parents=True, exist_ok=True)
        (bundle_dir / "cases" / "1.in").write_text("1 2\n", encoding="utf-8")
        (bundle_dir / "cases" / "1.out").write_text("3\n", encoding="utf-8")
        manifest = {
            "schema_version": "1.0",
            "checker": {"mode": "standard"},
            "cases": [{"case_id": "1", "input_file": "cases/1.in", "output_file": "cases/1.out", "score": 100}],
        }
        (bundle_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        bundle = TestBundle(
            problem_id=problem.id,
            bundle_id="tb_exp_1",
            version=1,
            storage_path=f"{problem.id}/v1",
            manifest_sha256="d" * 64,
            total_size_bytes=128,
            testcase_count=1,
            checker_type="standard",
            provenance="manual",
            uploaded_by=oa.id,
        )
        db.add(bundle)
        db.flush()
        problem.active_test_bundle_id = bundle.id
        db.commit()

        public_id = "33333333-3333-3333-3333-333333333333"
        built = build_org_export_zip_atomic(
            db,
            org=org,
            public_id=public_id,
            exports_dir=exports_dir,
            assets_dir=assets_dir,
            testcases_dir=testcases_dir,
        )
        zip_path = exports_dir / built.file_rel_path
        assert zip_path.is_file()
        raw_zip = zip_path.read_bytes()
        assert hashlib.sha256(raw_zip).hexdigest() == built.sha256
        assert b"password_hash" not in raw_zip
        assert b"must_never_appear_in_zip" not in raw_zip

        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
            names = set(zf.namelist())
            assert {
                "manifest.json",
                "organization.json",
                "classes.json",
                "users.json",
                "problems/problems.json",
                f"problems/assets/EXT_EXP_1/{asset_pid}.png",
                "problems/testcases/EXT_EXP_1/cases/1.in",
                "problems/testcases/EXT_EXP_1/cases/1.out",
                "attendance/sessions.json",
                "attendance/records.json",
                "attendance/audit_logs.json",
                "submissions/submissions.json",
            }.issubset(names)
            users_doc = json.loads(zf.read("users.json").decode("utf-8"))
            assert len(users_doc) == 2
            assert all("password_hash" not in u for u in users_doc)
            classes_doc = json.loads(zf.read("classes.json").decode("utf-8"))
            assert len(classes_doc) == 1
            assert classes_doc[0]["name"] == "OI Class 1"
            assert [s["username"] for s in classes_doc[0]["students"]] == ["stu_exp_1"]

        parsed = parse_import_zip_bytes(raw_zip)
        assert len(parsed.raw_items) == 1
        assert parsed.raw_items[0]["external_id"] == "EXT_EXP_1"
        assert parsed.raw_items[0]["checker"] == {"mode": "standard"}
        assert f"EXT_EXP_1/{asset_pid}.png" in parsed.assets_by_rel_path
        assert len(parsed.testcase_entries) == 2

        exp = OrgExport(
            public_id=public_id,
            org_id=org.id,
            requested_by=oa.id,
            status="ready",
            file_rel_path=built.file_rel_path,
            size_bytes=built.size_bytes,
            sha256=built.sha256,
            expires_at=utc_now() - dt.timedelta(minutes=1),
            created_at=utc_now() - dt.timedelta(hours=25),
        )
        db.add(exp)
        db.commit()

        purged = purge_expired_org_exports(db, exports_dir)
        assert purged == 1
        assert not zip_path.exists()
        db.refresh(exp)
        assert exp.status == "expired"
        assert exp.file_rel_path is None

        with pytest.raises(ApiError) as exc_gone:
            prepare_org_export_download(db, org_id=org.id, public_id=public_id, exports_dir=exports_dir)
        assert exc_gone.value.status_code == 410
        assert exc_gone.value.code == "EXPORT_EXPIRED"


def test_assert_org_active_for_execution_blocks_suspended_and_archived(
    sqlite_sf: sessionmaker[Session],
) -> None:
    with sqlite_sf() as db:
        org, _sa, _oa = _seed_org_and_users(db)
        assert assert_org_active_for_execution(db, org.id) is not None
        org.status = "suspended"
        db.commit()
        with pytest.raises(ApiError) as exc_susp:
            assert_org_active_for_execution(db, org.id)
        assert exc_susp.value.status_code == 403
        assert exc_susp.value.code == "ORG_INACTIVE"

        org.status = "archived"
        db.commit()
        with pytest.raises(ApiError) as exc_arch:
            assert_org_active_for_execution(db, org.id)
        assert exc_arch.value.status_code == 403
        assert exc_arch.value.code == "ORG_INACTIVE"


def test_testcase_gen_pool_does_not_starve_other_orgs_when_capped_org_floods_queue(
    sqlite_sf: sessionmaker[Session],
    sample_settings: Any,
) -> None:
    from concurrent.futures import Future

    with sqlite_sf() as db:
        org_zero, _sa, oa = _seed_org_and_users(db)
        org_zero.max_low_inflight = 0
        org_ready = Organization(
            name="Ready Org",
            slug="ready-org",
            timezone="UTC",
            status="active",
            max_low_inflight=2,
        )
        db.add(org_ready)
        db.flush()
        p_zero = Problem(
            problem_code="TGZ1",
            origin_org_id=org_zero.id,
            visibility="org_only",
            status="draft",
            difficulty="easy",
            created_by=oa.id,
        )
        p_ready = Problem(
            problem_code="TGR1",
            origin_org_id=org_ready.id,
            visibility="org_only",
            status="draft",
            difficulty="easy",
            created_by=oa.id,
        )
        db.add_all([p_zero, p_ready])
        db.flush()

        for idx in range(25):
            db.add(
                TestcaseGenJob(
                    job_uuid=f"bbbbbbbb-bbbb-bbbb-bbbb-{idx:012d}",
                    problem_id=p_zero.id,
                    org_id=org_zero.id,
                    triggered_by=oa.id,
                    mode="ai_auto",
                    status="queued",
                )
            )
        ready_job = TestcaseGenJob(
            job_uuid="cccccccc-cccc-cccc-cccc-000000000001",
            problem_id=p_ready.id,
            org_id=org_ready.id,
            triggered_by=oa.id,
            mode="ai_auto",
            status="queued",
        )
        db.add(ready_job)
        db.commit()

        settings = sample_settings.model_copy(
            update={
                "testgen_max_concurrency": 2,
                "testgen_batch_wait_timeout_seconds": 60,
                "testgen_default_org_max_low_inflight": 2,
            }
        )
        pool = TestcaseGenWorkerPool(settings=settings)
        pool._startup_recovered = True
        dispatched: list[int] = []

        def _fake_submit(_fn: Any, job_id: int) -> Future[None]:
            dispatched.append(job_id)
            fut: Future[None] = Future()
            fut.set_result(None)
            return fut

        pool._pool = SimpleNamespace(  # type: ignore[assignment]
            submit=_fake_submit,
            shutdown=lambda wait=True, cancel_futures=False: None,
        )
        fake_ctx = SimpleNamespace(
            session_factory=sqlite_sf,
            settings=settings,
            redis_clients=SimpleNamespace(mq=object(), cache=object()),
        )

        claimed = pool.poll_and_dispatch_once(fake_ctx)  # type: ignore[arg-type]
        pool.shutdown(wait=True)
        assert claimed == 1
        assert dispatched == [ready_job.id]


def test_org_export_splits_problem_volumes_and_importer_ignores_submissions_quota(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    exports_dir = tmp_path / "exports"
    assets_dir = tmp_path / "assets"
    testcases_dir = tmp_path / "testcases"

    with sqlite_sf() as db:
        org, _sa, oa = _seed_org_and_users(db)
        for idx in range(1, 6):
            p = Problem(
                problem_code=f"VOL{idx:03d}",
                origin_org_id=org.id,
                visibility="org_only",
                status="published",
                difficulty="easy",
                source_platform="local",
                external_id=f"VOL_EXT_{idx}",
                time_limit_ms=1000,
                memory_limit_kb=262144,
                created_by=oa.id,
            )
            db.add(p)
            db.flush()
            db.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    title=f"Volume Problem {idx}",
                    description_md=f"Solve volume problem {idx}.",
                    input_format_md="One int.",
                    output_format_md="One int.",
                    constraints_and_hints_md="1 <= n <= 10",
                    samples_json=[{"input": "1\n", "output": "1\n"}],
                    is_original=True,
                )
            )
        db.commit()

        built = build_org_export_zip_atomic(
            db,
            org=org,
            public_id="44444444-4444-4444-4444-444444444444",
            exports_dir=exports_dir,
            assets_dir=assets_dir,
            testcases_dir=testcases_dir,
            max_problems_per_volume=2,
        )
        assert built.counts["problems"] == 5
        assert list(exports_dir.glob(".tmp-*")) == []

        with zipfile.ZipFile(exports_dir / built.file_rel_path, "r") as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            vols = manifest["problem_import_volumes"]
            assert vols == [
                "problems/volumes/problems_part_001.zip",
                "problems/volumes/problems_part_002.zip",
                "problems/volumes/problems_part_003.zip",
            ]
            reimported_ids: list[str] = []
            for vol_path in vols:
                parsed = parse_import_zip_bytes(zf.read(vol_path))
                assert len(parsed.raw_items) <= 2
                reimported_ids.extend(item["external_id"] for item in parsed.raw_items)
            assert reimported_ids == [f"VOL_EXT_{i}" for i in range(1, 6)]

        with pytest.raises(ValueError, match="exceeds Importer v1 limit"):
            build_org_export_zip_atomic(
                db,
                org=org,
                public_id="44444444-4444-4444-4444-444444444445",
                exports_dir=exports_dir,
                assets_dir=assets_dir,
                testcases_dir=testcases_dir,
                max_volume_json_bytes=120,
            )
        assert list(exports_dir.glob(".tmp-*")) == []

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("submissions/submissions.json", b"[" + (b'"' + b"A" * 1024 + b'",') * 18000 + b'""]')
        zf.writestr(
            "problems/problems.json",
            json.dumps(
                {
                    "schema_version": "1.0",
                    "problems": [
                        {
                            "source_platform": "local",
                            "external_id": "PREFIX_FILTER_1",
                            "title": "Prefix Filter Problem",
                            "time_limit_ms": 1000,
                            "memory_limit_kb": 262144,
                            "statement": {
                                "description": "Desc",
                                "input_format": "In",
                                "output_format": "Out",
                                "constraints_and_hints": "None",
                            },
                            "samples": [{"input": "1\n", "output": "1\n"}],
                        }
                    ],
                }
            ),
        )
    parsed_scoped = parse_import_zip_bytes(buf.getvalue())
    assert len(parsed_scoped.raw_items) == 1
    assert parsed_scoped.raw_items[0]["external_id"] == "PREFIX_FILTER_1"


def test_expire_export_row_retains_file_rel_path_on_unlink_error_and_pool_dispatches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_engine = create_engine(
        f"sqlite:///{tmp_path / 'export_pool.db'}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(db_engine)
    file_sf = sessionmaker(bind=db_engine, autoflush=False, autocommit=False, expire_on_commit=False)

    exports_dir = tmp_path / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    pub_id = "55555555-5555-5555-5555-555555555555"
    zip_file = exports_dir / f"{pub_id}.zip"
    zip_file.write_bytes(b"PK\x03\x04dummy")

    with file_sf() as db:
        org, _sa, oa = _seed_org_and_users(db)
        exp = OrgExport(
            public_id=pub_id,
            org_id=org.id,
            requested_by=oa.id,
            status="ready",
            file_rel_path=f"{pub_id}.zip",
            size_bytes=9,
            sha256="e" * 64,
            expires_at=utc_now() - dt.timedelta(minutes=5),
            created_at=utc_now() - dt.timedelta(hours=25),
        )
        db.add(exp)
        db.commit()

        orig_unlink = Path.unlink

        def _failing_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
            if self.name == f"{pub_id}.zip":
                raise OSError("temporary busy file")
            orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", _failing_unlink)
        _expire_export_row(db, exp, exports_dir=exports_dir)
        db.refresh(exp)
        assert exp.status == "expired"
        assert exp.file_rel_path == f"{pub_id}.zip"
        assert zip_file.exists()

        monkeypatch.setattr(Path, "unlink", orig_unlink)
        purged = purge_expired_org_exports(db, exports_dir)
        assert purged == 1
        assert not zip_file.exists()
        db.refresh(exp)
        assert exp.file_rel_path is None

        queued_exp = OrgExport(
            public_id="66666666-6666-6666-6666-666666666666",
            org_id=org.id,
            requested_by=oa.id,
            status="queued",
            created_at=utc_now(),
        )
        db.add(queued_exp)
        db.commit()

    pool = OrgExportWorkerPool(max_workers=1)
    fake_ctx = SimpleNamespace(
        session_factory=file_sf,
        settings=SimpleNamespace(
            exports_dir=str(exports_dir),
            assets_dir=str(tmp_path / "assets"),
            testcases_dir=str(tmp_path / "testcases"),
            org_export_ttl_hours=24,
        ),
    )
    dispatched = pool.poll_and_dispatch_once(fake_ctx)  # type: ignore[arg-type]
    pool.shutdown(wait=True)
    assert dispatched == 1

    with file_sf() as db:
        row = db.execute(
            select(OrgExport).where(OrgExport.public_id == "66666666-6666-6666-6666-666666666666")
        ).scalar_one()
        assert row.status == "ready"
        assert row.file_rel_path == "66666666-6666-6666-6666-666666666666.zip"
        assert (exports_dir / row.file_rel_path).is_file()
    db_engine.dispose()
