import datetime as dt
import hashlib
import json
from pathlib import Path
from sqlalchemy.orm import Session

from app.core.clock import normalize_utc_naive
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.contest import Contest, ContestProblem, ContestTargetClass
from app.models.org_user import Organization, User, utc_now
from app.models.problem import Problem, ProblemStatement, TestBundle
from app.modules.auth.passwords import hash_password

settings = Settings()
engine = create_db_engine(settings)
pw_hash = hash_password("E2eInitPass#2026")
now = normalize_utc_naive(utc_now())
tc_root = Path(settings.testcases_dir)

def write_bundle(bundle_id: str) -> tuple[str, str, int]:
    rel = f"{bundle_id}/1"
    bdir = tc_root / rel
    cdir = bdir / "cases"
    cdir.mkdir(parents=True, exist_ok=True)
    in_b = b"17 25\n"
    out_b = b"42\n"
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

with Session(engine) as db:
    org = Organization(
        name="E2E Teaching Board Org",
        slug="e2e-live-board-org",
        timezone="Asia/Shanghai",
        status="active",
    )
    db.add(org)
    db.flush()

    def mk_user(uname: str, dname: str, role: str, org_id: int = org.id) -> User:
        u = User(
            org_id=org_id,
            username=uname,
            display_name=dname,
            password_hash=pw_hash,
            role=role,
            status="active",
            must_change_password=False,
        )
        db.add(u)
        db.flush()
        return u

    teacher1 = mk_user("e2e_live_teacher1", "Coach Alpha", "teacher")
    teacher2 = mk_user("e2e_live_teacher2", "Coach Beta", "teacher")
    stu1 = mk_user("e2e_live_stu1", "Live Student One", "student")
    stu2 = mk_user("e2e_live_stu2", "Live Student Two", "student")
    exam_stu = mk_user("e2e_live_exam_stu", "Exam Locked Student", "student")

    mk_user("e2e_live_org_admin", "Live Org Admin", "org_admin")

    other_org = Organization(name="Other Classroom Org", slug="e2e-other-classroom", timezone="UTC", status="active")
    db.add(other_org)
    db.flush()
    mk_user("e2e_other_org_admin", "Other Org Admin", "org_admin", other_org.id)

    live_cls = Classroom(org_id=org.id, name="OI Live Class A", status="active")
    exam_cls = Classroom(org_id=org.id, name="OI Exam Class B", status="active")
    db.add_all([live_cls, exam_cls])
    db.flush()

    db.add_all([
        ClassTeacher(class_id=live_cls.id, teacher_id=teacher1.id, org_id=org.id, is_lead=True),
        ClassTeacher(class_id=live_cls.id, teacher_id=teacher2.id, org_id=org.id, is_lead=False),
        ClassTeacher(class_id=exam_cls.id, teacher_id=teacher1.id, org_id=org.id, is_lead=True),
        ClassStudent(class_id=live_cls.id, student_id=stu1.id, org_id=org.id),
        ClassStudent(class_id=live_cls.id, student_id=stu2.id, org_id=org.id),
        ClassStudent(class_id=live_cls.id, student_id=exam_stu.id, org_id=org.id),
        ClassStudent(class_id=exam_cls.id, student_id=exam_stu.id, org_id=org.id),
    ])

    practice_prob = Problem(
        problem_code="__tmp_e2e_live_practice",
        visibility="org_only",
        status="published",
        origin_org_id=org.id,
        created_by=teacher1.id,
        source_platform="local",
        difficulty="easy",
        time_limit_ms=1000,
        memory_limit_kb=262144,
    )
    db.add(practice_prob)
    db.flush()
    practice_prob.problem_code = f"P{1000 + practice_prob.id}"
    db.add(
        ProblemStatement(
            problem_id=practice_prob.id,
            lang="zh",
            is_original=True,
            title="Live Class Practice Sum",
            description_md="Read two integers a and b and output a+b.",
            input_format_md="a b",
            output_format_md="a+b",
            constraints_and_hints_md="",
            samples_json=[{"input": "17 25\n", "output": "42\n"}],
        )
    )
    p_rel, p_sha, p_size = write_bundle(f"e2e-live-practice-{practice_prob.id}")
    p_bundle = TestBundle(
        problem_id=practice_prob.id,
        bundle_id=f"e2e-live-practice-{practice_prob.id}",
        version=1,
        provenance="manual",
        checker_type="standard",
        testcase_count=1,
        total_size_bytes=p_size,
        manifest_sha256=p_sha,
        storage_path=p_rel,
        uploaded_by=teacher1.id,
    )
    db.add(p_bundle)
    db.flush()
    practice_prob.active_test_bundle_id = p_bundle.id
    org.storage_used_bytes = int(org.storage_used_bytes) + p_size

    exam_prob = Problem(
        problem_code="__tmp_e2e_live_exam",
        visibility="private",
        status="published",
        origin_org_id=org.id,
        created_by=teacher1.id,
        source_platform="local",
        difficulty="easy",
        time_limit_ms=1000,
        memory_limit_kb=262144,
    )
    db.add(exam_prob)
    db.flush()
    exam_prob.problem_code = f"P{1000 + exam_prob.id}"
    db.add(
        ProblemStatement(
            problem_id=exam_prob.id,
            lang="zh",
            is_original=True,
            title="Exam Guard Problem",
            description_md="Read two integers a and b and output a+b.",
            input_format_md="a b",
            output_format_md="a+b",
            constraints_and_hints_md="",
            samples_json=[{"input": "17 25\n", "output": "42\n"}],
        )
    )
    rel, sha, size = write_bundle(f"e2e-live-exam-{exam_prob.id}")
    bundle = TestBundle(
        problem_id=exam_prob.id,
        bundle_id=f"e2e-live-exam-{exam_prob.id}",
        version=1,
        provenance="manual",
        checker_type="standard",
        testcase_count=1,
        total_size_bytes=size,
        manifest_sha256=sha,
        storage_path=rel,
        uploaded_by=teacher1.id,
    )
    db.add(bundle)
    db.flush()
    exam_prob.active_test_bundle_id = bundle.id
    org.storage_used_bytes = int(org.storage_used_bytes) + size

    exam = Contest(
        org_id=org.id,
        title="Active Exam Mode Guard Contest",
        created_by=teacher1.id,
        scoring_mode="oi",
        enrollment_mode="classes",
        status="running",
        start_at=now - dt.timedelta(minutes=15),
        end_at=now + dt.timedelta(minutes=90),
        freeze_minutes_before_end=0,
        is_exam_mode=True,
        hide_standings_from_students=True,
        disclose_exam_rank_to_students=False,
        lock_workspace_tree=True,
        single_device_lock=False,
        standings_version=1,
    )
    db.add(exam)
    db.flush()
    db.add(ContestTargetClass(contest_id=exam.id, class_id=exam_cls.id, org_id=org.id))
    db.add(
        ContestProblem(
            contest_id=exam.id,
            problem_id=exam_prob.id,
            org_id=org.id,
            label="A",
            sort_order=0,
            max_score=100,
            wrong_penalty=0,
            pinned_bundle_id=bundle.bundle_id,
            pinned_bundle_version=bundle.version,
            pinned_time_limit_ms=exam_prob.time_limit_ms,
            pinned_memory_limit_kb=exam_prob.memory_limit_kb,
            pinned_at=exam.start_at,
        )
    )
    db.commit()
    print(f"{stu1.id} {practice_prob.problem_code}")

engine.dispose()
