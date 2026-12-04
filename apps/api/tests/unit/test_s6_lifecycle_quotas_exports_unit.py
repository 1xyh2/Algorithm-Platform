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
    prepare_org_export_download,
    purge_expired_org_exports,
)
from app.modules.orgs.quotas import (
    acquire_org_judge_slot,
    assert_org_active_for_execution,
    enforce_and_charge_org_storage,
    enforce_entity_quota,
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
    headers_xff = {"x-forwarded-for": "203.0.113.55, 10.0.0.2", "user-agent": "TestAgent/1.0"}
    assert (
        extract_client_ip(
            "172.18.0.5",
            headers_xff,
            forwarded_allow_ips="127.0.0.1,172.16.0.0/12",
        )
        == "203.0.113.55"
    )
    assert (
        extract_client_ip(
            "198.51.100.9",
            headers_xff,
            forwarded_allow_ips="127.0.0.1,172.16.0.0/12",
        )
        == "198.51.100.9"
    )
    assert (
        extract_client_ip("198.51.100.9", headers_xff, forwarded_allow_ips="*")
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


def test_org_judge_slot_acquire_limit_and_idempotent_release() -> None:
    class _MiniRedis:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}

        def get(self, key: str) -> str | None:
            return self.kv.get(key)

        def delete(self, key: str) -> int:
            return 1 if self.kv.pop(key, None) is not None else 0

        def eval(self, script: str, _numkeys: int, *args: Any) -> list[int]:
            counter_key, job_key = str(args[0]), str(args[1])
            if "INCR" in script:
                limit, org_id = int(args[2]), str(args[3])
                if job_key in self.kv:
                    return [1, int(self.kv.get(counter_key, "0"))]
                cur = int(self.kv.get(counter_key, "0"))
                if limit >= 0 and cur >= limit:
                    return [0, cur]
                nxt = cur + 1
                self.kv[counter_key] = str(nxt)
                self.kv[job_key] = org_id
                return [1, nxt]
            if self.kv.pop(job_key, None) is None:
                return [0, int(self.kv.get(counter_key, "0"))]
            nxt = int(self.kv.get(counter_key, "0")) - 1
            if nxt <= 0:
                self.kv.pop(counter_key, None)
                return [1, 0]
            self.kv[counter_key] = str(nxt)
            return [1, nxt]

    rc: Any = _MiniRedis()
    r1 = acquire_org_judge_slot(rc, org_id=10, job_id="j1", max_concurrent=2)
    r2 = acquire_org_judge_slot(rc, org_id=10, job_id="j2", max_concurrent=2)
    r3 = acquire_org_judge_slot(rc, org_id=10, job_id="j3", max_concurrent=2)
    assert (r1.allowed, r1.inflight) == (True, 1)
    assert (r2.allowed, r2.inflight) == (True, 2)
    assert (r3.allowed, r3.inflight) == (False, 2)

    assert release_org_judge_slot(rc, job_id="j1", org_id=None) is True
    assert release_org_judge_slot(rc, job_id="j1", org_id=None) is False
    r3_retry = acquire_org_judge_slot(rc, org_id=10, job_id="j3", max_concurrent=2)
    assert (r3_retry.allowed, r3_retry.inflight) == (True, 2)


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
