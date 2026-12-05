from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.db import Base
from app.models import (
    DataIssueReport,
    Organization,
    Problem,
    ProblemEditProposal,
    ProblemStatement,
    PromotionRequest,
    Submission,
    SubmissionDetail,
    TestBundle,
    TopicTag,
    User,
    UserProblemStatus,
)
from app.models.org_user import utc_now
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
from app.modules.governance import seams
from app.modules.governance.domain import (
    GovernanceValidationError,
    should_auto_downgrade_problem,
    validate_edit_proposal_patch,
)
from app.modules.governance.schemas import (
    DataIssueReportCreateRequest,
    DataIssueResolutionRequest,
    EditProposalCreateRequest,
    PracticeRejudgeRequest,
    ProblemDemoteRequest,
    PromotionRequestCreateRequest,
    ReviewActionRequest,
    WithdrawActionRequest,
)
from app.modules.governance.service import (
    apply_edit_proposal,
    approve_promotion_request,
    create_data_issue_report,
    create_edit_proposal,
    create_promotion_request,
    demote_problem,
    list_data_issue_reports,
    rejudge_practice_submissions,
    reject_edit_proposal,
    reject_promotion_request,
    triage_data_issue_report,
    withdraw_edit_proposal,
    withdraw_promotion_request,
)
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
)
from app.modules.judge_transport import (
    STREAM_JOBS_LOW,
    CaseResultData,
    JobSummaryData,
    JudgeResultEvent,
    build_submission_job_envelope,
    generate_rejudge_job_id,
    infer_job_type,
    is_rejudge_job_id,
)
from app.modules.problems.schemas import ProblemUpdateRequest
from app.modules.problems.service import (
    archive_problem,
    create_or_update_problem,
    get_editable_problem_or_404,
    restore_problem,
)
from app.modules.submissions.reconcile import reconcile_platform_counters
from app.modules.submissions.result_handler import apply_submission_result


class FakeRedis:
    def __init__(self) -> None:
        self.streams: list[tuple[str, dict[str, Any]]] = []
        self.deleted_keys: list[str] = []
        self.published: list[tuple[str, str]] = []
        self.fail_on_xadd_index: int | None = None

    def xadd(
        self,
        stream: str,
        fields: dict[str, Any],
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        idx = len(self.streams)
        if self.fail_on_xadd_index is not None and idx == self.fail_on_xadd_index:
            raise RuntimeError("simulated redis xadd error")
        self.streams.append((stream, dict(fields)))
        return f"1700000000-{idx}"

    def delete(self, *keys: str) -> int:
        self.deleted_keys.extend(keys)
        return len(keys)

    def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        return 1

    def get(self, _key: str) -> None:
        return None


@pytest.fixture()
def sqlite_sf() -> sessionmaker[Session]:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _make_auth_ctx(user: User, org: Organization | None = None) -> AuthContext:
    actor = ActorUser(
        id=user.id,
        org_id=user.org_id,
        org_name=org.name if org else None,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=False,
        avatar_url=None,
        preferred_language=user.preferred_language,
        bio=None,
    )
    return AuthContext(
        actor_user=actor,
        effective_org_id=user.org_id,
        is_acting_org=False,
        session_id="unit-session",
        acting_org=None,
    )


def _make_scoped(user: User, org: Organization) -> OrgScopedAuthContext:
    acting = ActingOrg(
        id=org.id,
        name=org.name,
        slug=org.slug,
        timezone=org.timezone,
        status=OrgStatus(org.status),
    )
    return OrgScopedAuthContext(auth=_make_auth_ctx(user, org), org=acting)


def _create_valid_bundle_on_disk(
    testcases_dir: Path,
    *,
    bundle_id: str,
    version: int = 1,
) -> tuple[str, str, int]:
    rel_dir = f"{bundle_id}/v{version}"
    bundle_dir = testcases_dir / rel_dir
    cases_dir = bundle_dir / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    in_bytes = b"1 2\n"
    out_bytes = b"3\n"
    (cases_dir / "01.in").write_bytes(in_bytes)
    (cases_dir / "01.out").write_bytes(out_bytes)
    manifest = {
        "schema_version": "1.0",
        "bundle_id": bundle_id,
        "version": str(version),
        "checker": {"mode": "standard"},
        "cases": [
            {
                "case_id": "01",
                "input_file": "cases/01.in",
                "output_file": "cases/01.out",
                "input_sha256": hashlib.sha256(in_bytes).hexdigest(),
                "output_sha256": hashlib.sha256(out_bytes).hexdigest(),
            }
        ],
    }
    raw_manifest = json.dumps(manifest).encode("utf-8")
    (bundle_dir / "manifest.json").write_bytes(raw_manifest)
    total_size = len(in_bytes) + len(out_bytes) + len(raw_manifest)
    return rel_dir, hashlib.sha256(raw_manifest).hexdigest(), total_size


def _seed_two_orgs(db: Session) -> dict[str, Any]:
    org_a = Organization(
        name="Alpha OI",
        slug="alpha-oi",
        timezone="Asia/Shanghai",
        status="active",
        storage_used_bytes=0,
    )
    org_b = Organization(
        name="Beta Algo",
        slug="beta-algo",
        timezone="Asia/Shanghai",
        status="active",
        storage_used_bytes=0,
    )
    db.add_all([org_a, org_b])
    db.flush()

    def _u(org_id: int | None, username: str, role: str) -> User:
        u = User(
            org_id=org_id,
            username=username,
            display_name=username,
            password_hash="argon2id$unit",
            role=role,
            status="active",
            must_change_password=False,
        )
        db.add(u)
        db.flush()
        return u

    users = {
        "super_admin": _u(None, "sa", "super_admin"),
        "org_admin_a": _u(org_a.id, "oa_a", "org_admin"),
        "teacher_a": _u(org_a.id, "t_a", "teacher"),
        "student_a1": _u(org_a.id, "s_a1", "student"),
        "student_a2": _u(org_a.id, "s_a2", "student"),
        "student_a3": _u(org_a.id, "s_a3", "student"),
        "org_admin_b": _u(org_b.id, "oa_b", "org_admin"),
        "teacher_b": _u(org_b.id, "t_b", "teacher"),
        "student_b1": _u(org_b.id, "s_b1", "student"),
    }
    db.commit()
    return {"org_a": org_a, "org_b": org_b, **users}


def _create_problem_with_bundle(
    db: Session,
    testcases_dir: Path,
    *,
    code: str,
    org: Organization | None,
    creator: User,
    visibility: str = "org_only",
    status: str = "published",
    provenance: str = "manual",
    verified_by: int | None = None,
    source_platform: str | None = "local",
    external_id: str | None = None,
    charge_org_storage: bool = True,
) -> tuple[Problem, TestBundle]:
    prob = Problem(
        problem_code=code,
        visibility=visibility,
        status=status,
        origin_org_id=org.id if org is not None else None,
        created_by=creator.id,
        source_platform=source_platform,
        external_id=external_id,
        difficulty="medium",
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
            title=f"Title {code}",
            description_md="Desc",
            input_format_md="In",
            output_format_md="Out",
            constraints_and_hints_md="1 <= n <= 10",
            samples_json=[{"input": "1 2\n", "output": "3\n"}],
        )
    )
    rel_dir, manifest_sha, total_size = _create_valid_bundle_on_disk(
        testcases_dir, bundle_id=f"bundle-{code.lower()}", version=1
    )
    bundle = TestBundle(
        problem_id=prob.id,
        bundle_id=f"bundle-{code.lower()}",
        version=1,
        provenance=provenance,
        checker_type="standard",
        testcase_count=1,
        total_size_bytes=total_size,
        manifest_sha256=manifest_sha,
        storage_path=rel_dir,
        uploaded_by=creator.id,
        verified_by=verified_by,
        verified_at=utc_now() if verified_by is not None else None,
    )
    db.add(bundle)
    db.flush()
    prob.active_test_bundle_id = bundle.id
    if charge_org_storage and org is not None and visibility != "platform_public":
        org.storage_used_bytes = int(org.storage_used_bytes) + total_size
    db.commit()
    db.refresh(prob)
    db.refresh(bundle)
    return prob, bundle


def _create_submission(
    db: Session,
    *,
    user: User,
    problem: Problem,
    bundle: TestBundle,
    verdict: str = "WA",
    context_type: str = "practice",
    job_id: str | None = None,
) -> Submission:
    now = utc_now()
    sub = Submission(
        org_id=user.org_id,
        user_id=user.id,
        problem_id=problem.id,
        judge_job_id=job_id or f"sub_{hashlib.md5(f'{user.id}-{problem.id}-{now.timestamp()}'.encode()).hexdigest()}",
        context_type=context_type,
        language="cpp20",
        bundle_id=bundle.bundle_id,
        bundle_version=bundle.version,
        status="finished",
        verdict=verdict,
        passed_cases=1 if verdict == "AC" else 0,
        total_cases=bundle.testcase_count,
        is_terminal=True,
        created_at=now,
        finished_at=now,
    )
    db.add(sub)
    db.flush()
    db.add(
        SubmissionDetail(
            submission_id=sub.id,
            source_code="int main() { return 0; }",
        )
    )
    problem.submission_count = int(problem.submission_count) + 1
    if verdict == "AC":
        problem.accepted_count = int(problem.accepted_count) + 1
    ups = db.get(UserProblemStatus, (user.id, problem.id))
    if ups is None:
        db.add(
            UserProblemStatus(
                user_id=user.id,
                problem_id=problem.id,
                org_id=user.org_id,
                status="ac" if verdict == "AC" else "attempted",
                first_ac_at=now if verdict == "AC" else None,
                attempt_count=1,
                updated_at=now,
            )
        )
    else:
        ups.attempt_count = int(ups.attempt_count) + 1
        if verdict == "AC":
            ups.status = "ac"
            ups.first_ac_at = ups.first_ac_at or now
    db.commit()
    db.refresh(sub)
    return sub


def test_domain_auto_downgrade_predicate_and_rejudge_job_id_contract() -> None:
    assert should_auto_downgrade_problem(
        problem_status="published",
        bundle_provenance="ai_generated",
        bundle_verified_by=None,
        in_active_contest=False,
        distinct_open_student_reporters=3,
    )
    assert not should_auto_downgrade_problem(
        problem_status="published",
        bundle_provenance="ai_generated",
        bundle_verified_by=None,
        in_active_contest=False,
        distinct_open_student_reporters=2,
    )
    assert not should_auto_downgrade_problem(
        problem_status="published",
        bundle_provenance="ai_generated",
        bundle_verified_by=7,
        in_active_contest=False,
        distinct_open_student_reporters=5,
    )
    assert not should_auto_downgrade_problem(
        problem_status="published",
        bundle_provenance="imported",
        bundle_verified_by=None,
        in_active_contest=False,
        distinct_open_student_reporters=5,
    )
    assert not should_auto_downgrade_problem(
        problem_status="published",
        bundle_provenance="ai_generated",
        bundle_verified_by=None,
        in_active_contest=True,
        distinct_open_student_reporters=5,
    )
    assert not should_auto_downgrade_problem(
        problem_status="draft",
        bundle_provenance="ai_generated",
        bundle_verified_by=None,
        in_active_contest=False,
        distinct_open_student_reporters=5,
    )

    rj_id = generate_rejudge_job_id()
    assert len(rj_id) == 36
    assert is_rejudge_job_id(rj_id)
    assert infer_job_type(rj_id) == "submission"
    env = build_submission_job_envelope(
        job_id=rj_id,
        language="cpp20",
        source_code="int main(){}",
        time_limit_ms=1000,
        memory_limit_kb=262144,
        bundle_id="b1",
        bundle_version=2,
        priority="low",
    )
    assert env["priority"] == "low"
    assert env["job_type"] == "submission"


def test_domain_edit_proposal_patch_validation() -> None:
    stmt_patch = validate_edit_proposal_patch(
        "statement", {"lang": "zh", "title": "  Fixed Title  ", "description_md": "Updated $n \\le 10$"}
    )
    assert stmt_patch["title"] == "Fixed Title"

    lim_patch = validate_edit_proposal_patch("limits", {"time_limit_ms": 2000, "strict_limits": True})
    assert lim_patch == {"time_limit_ms": 2000, "strict_limits": True}

    tag_patch = validate_edit_proposal_patch("tags", {"tag_ids": [1, 2, 1]})
    assert tag_patch == {"tag_ids": [1, 2]}

    with pytest.raises(GovernanceValidationError):
        validate_edit_proposal_patch("statement", {"lang": "zh"})
    with pytest.raises(GovernanceValidationError):
        validate_edit_proposal_patch("limits", {"time_limit_ms": 50})
    with pytest.raises(GovernanceValidationError):
        validate_edit_proposal_patch("general", {"source_url": "javascript:alert(1)"})


def test_promotion_workflow_pending_uniqueness_storage_and_duplicate_guard(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a, org_b = fx["org_a"], fx["org_b"]
        prob, bundle = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2001",
            org=org_a,
            creator=fx["teacher_a"],
            source_platform="codeforces",
            external_id="1999A",
        )
        assert org_a.storage_used_bytes == bundle.total_size_bytes

        scoped_t_a = _make_scoped(fx["teacher_a"], org_a)
        scoped_oa_a = _make_scoped(fx["org_admin_a"], org_a)
        scoped_oa_b = _make_scoped(fx["org_admin_b"], org_b)
        sa_ctx = _make_auth_ctx(fx["super_admin"])

        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
        with pytest.raises(ApiError) as contest_exc:
            create_promotion_request(
                db,
                scoped=scoped_t_a,
                id_or_code=prob.problem_code,
                payload=PromotionRequestCreateRequest(request_note="promote"),
                testcases_dir=tmp_path,
            )
        assert contest_exc.value.status_code == 409
        assert contest_exc.value.code == "PROBLEM_IN_ACTIVE_CONTEST"
        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: False)

        req1 = create_promotion_request(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=PromotionRequestCreateRequest(request_note="Great problem"),
            testcases_dir=tmp_path,
        )
        assert req1.status == "pending"

        with pytest.raises(ApiError) as dup_exc:
            create_promotion_request(
                db,
                scoped=scoped_t_a,
                id_or_code=prob.problem_code,
                payload=PromotionRequestCreateRequest(request_note="Second"),
                testcases_dir=tmp_path,
            )
        assert dup_exc.value.status_code == 409
        assert dup_exc.value.code == "PROMOTION_ALREADY_PENDING"

        with pytest.raises(ApiError) as cross_wd:
            withdraw_promotion_request(
                db,
                scoped=scoped_oa_b,
                request_id=req1.id,
                payload=WithdrawActionRequest(),
            )
        assert cross_wd.value.status_code == 404

        withdrawn = withdraw_promotion_request(
            db,
            scoped=scoped_oa_a,
            request_id=req1.id,
            payload=WithdrawActionRequest(note="Need typo fix first"),
        )
        assert withdrawn.status == "withdrawn"

        req2 = create_promotion_request(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=PromotionRequestCreateRequest(request_note="Ready now"),
            testcases_dir=tmp_path,
        )
        assert req2.status == "pending"

        approved, released_bytes = approve_promotion_request(
            db,
            ctx=sa_ctx,
            request_id=req2.id,
            payload=ReviewActionRequest(review_note="LGTM"),
            testcases_dir=tmp_path,
        )
        assert approved.status == "approved"
        assert released_bytes == bundle.total_size_bytes

        db.refresh(prob)
        db.refresh(org_a)
        assert prob.visibility == "platform_public"
        assert prob.origin_org_id == org_a.id
        assert prob.created_by == fx["teacher_a"].id
        assert org_a.storage_used_bytes == 0

        report = reconcile_platform_counters(db)
        assert report.organizations_updated == 0

        prob_b, _ = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2002",
            org=org_b,
            creator=fx["teacher_b"],
            source_platform="codeforces",
            external_id="1999A",
        )
        req_b = create_promotion_request(
            db,
            scoped=_make_scoped(fx["teacher_b"], org_b),
            id_or_code=prob_b.problem_code,
            payload=PromotionRequestCreateRequest(),
            testcases_dir=tmp_path,
        )
        with pytest.raises(ApiError) as collide_exc:
            approve_promotion_request(
                db,
                ctx=sa_ctx,
                request_id=req_b.id,
                payload=ReviewActionRequest(),
                testcases_dir=tmp_path,
            )
        assert collide_exc.value.status_code == 409
        assert collide_exc.value.code == "PLATFORM_PUBLIC_DUPLICATE"

        rejected = reject_promotion_request(
            db,
            ctx=sa_ctx,
            request_id=req_b.id,
            payload=ReviewActionRequest(review_note="Already exists"),
        )
        assert rejected.status == "rejected"


def test_edit_proposals_and_post_promotion_stewardship(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a, org_b = fx["org_a"], fx["org_b"]
        tag = TopicTag(slug="dp", name="DP", aliases_json=["dynamic programming"], sort_order=1)
        db.add(tag)
        db.commit()

        prob, _ = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2100",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="en",
                is_original=False,
                title="English Original",
                description_md="Keep me intact",
                input_format_md="In",
                output_format_md="Out",
                constraints_and_hints_md="n <= 10",
                samples_json=[],
            )
        )
        db.commit()

        with pytest.raises(ApiError) as direct_edit_exc:
            get_editable_problem_or_404(
                db,
                _make_auth_ctx(fx["teacher_a"], org_a),
                prob.problem_code,
                require_org_id=org_a.id,
            )
        assert direct_edit_exc.value.status_code == 403

        with pytest.raises(ApiError) as cross_prop_exc:
            create_edit_proposal(
                db,
                scoped=_make_scoped(fx["teacher_b"], org_b),
                id_or_code=prob.problem_code,
                payload=EditProposalCreateRequest(
                    proposal_type="limits",
                    summary="Cross org attempt",
                    patch_json={"time_limit_ms": 2000},
                ),
            )
        assert cross_prop_exc.value.status_code == 404

        scoped_t_a = _make_scoped(fx["teacher_a"], org_a)
        sa_ctx = _make_auth_ctx(fx["super_admin"])

        prop_stmt = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="statement",
                summary="Fix typo in Chinese title",
                patch_json={"lang": "zh", "title": "P2100 Fixed Title"},
            ),
        )
        applied_stmt = apply_edit_proposal(
            db,
            ctx=sa_ctx,
            proposal_id=prop_stmt.id,
            payload=ReviewActionRequest(review_note="Applied"),
        )
        assert applied_stmt.status == "applied"
        stmts = db.execute(
            select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
        ).scalars().all()
        by_lang = {s.lang: s for s in stmts}
        assert by_lang["zh"].title == "P2100 Fixed Title"
        assert by_lang["en"].title == "English Original"

        prop_limits = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="limits",
                summary="Increase time limit",
                patch_json={"time_limit_ms": 2500, "strict_limits": True},
            ),
        )
        apply_edit_proposal(db, ctx=sa_ctx, proposal_id=prop_limits.id, payload=ReviewActionRequest())
        db.refresh(prob)
        assert prob.time_limit_ms == 2500
        assert prob.strict_limits is True

        prop_tags = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="tags",
                summary="Add DP tag",
                patch_json={"tag_ids": [tag.id]},
            ),
        )
        apply_edit_proposal(db, ctx=sa_ctx, proposal_id=prop_tags.id, payload=ReviewActionRequest())

        prop_wd = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="testdata_note",
                summary="Check case 3",
                patch_json={"note": "Possible trailing space"},
            ),
        )
        wd_res = withdraw_edit_proposal(
            db,
            scoped=_make_scoped(fx["org_admin_a"], org_a),
            proposal_id=prop_wd.id,
            payload=WithdrawActionRequest(note="No longer needed"),
        )
        assert wd_res.status == "withdrawn"

        prop_rej = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="general",
                summary="Wrong difficulty",
                patch_json={"difficulty": "hard"},
            ),
        )
        rej_res = reject_edit_proposal(
            db,
            ctx=sa_ctx,
            proposal_id=prop_rej.id,
            payload=ReviewActionRequest(review_note="Keep medium"),
        )
        assert rej_res.status == "rejected"


def test_demotion_and_archive_guards_with_storage_and_seams(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a = fx["org_a"]
        sa_ctx = _make_auth_ctx(fx["super_admin"])

        prob_clean, bundle_clean = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2201",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        _create_submission(db, user=fx["student_a1"], problem=prob_clean, bundle=bundle_clean)

        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
        with pytest.raises(ApiError) as arch_exc:
            archive_problem(db, prob_clean)
        assert arch_exc.value.status_code == 409
        assert arch_exc.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as patch_draft_exc:
            create_or_update_problem(
                db,
                ctx=sa_ctx,
                problem=prob_clean,
                payload=ProblemUpdateRequest(status="draft"),
                testcases_dir=tmp_path,
            )
        assert patch_draft_exc.value.status_code == 409
        assert patch_draft_exc.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as demote_contest_exc:
            demote_problem(db, id_or_code=prob_clean.problem_code, payload=ProblemDemoteRequest())
        assert demote_contest_exc.value.status_code == 409
        assert demote_contest_exc.value.code == "PROBLEM_IN_ACTIVE_CONTEST"
        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: False)

        demoted, restored_bytes = demote_problem(
            db,
            id_or_code=prob_clean.problem_code,
            payload=ProblemDemoteRequest(reason="Return to org"),
        )
        assert demoted.visibility == "org_only"
        assert restored_bytes == bundle_clean.total_size_bytes
        db.refresh(org_a)
        assert org_a.storage_used_bytes == bundle_clean.total_size_bytes
        assert reconcile_platform_counters(db).organizations_updated == 0

        prob_shared, bundle_shared = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2202",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        _create_submission(db, user=fx["student_b1"], problem=prob_shared, bundle=bundle_shared)

        with pytest.raises(ApiError) as cross_demote_exc:
            demote_problem(db, id_or_code=prob_shared.problem_code, payload=ProblemDemoteRequest())
        assert cross_demote_exc.value.status_code == 409
        assert cross_demote_exc.value.code == "CROSS_ORG_REFERENCES_EXIST"

        with pytest.raises(ApiError) as cross_patch_exc:
            create_or_update_problem(
                db,
                ctx=sa_ctx,
                problem=prob_shared,
                payload=ProblemUpdateRequest(visibility="org_only"),
                testcases_dir=tmp_path,
            )
        assert cross_patch_exc.value.status_code == 409
        assert cross_patch_exc.value.code == "CROSS_ORG_REFERENCES_EXIST"

        archived = archive_problem(db, prob_shared)
        assert archived.status == "archived"

        prob_phase2, _ = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2203",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        monkeypatch.setattr(
            seams, "has_cross_org_phase2_references", lambda _db, _pid, _oid: True
        )
        with pytest.raises(ApiError) as p2_exc:
            demote_problem(db, id_or_code=prob_phase2.problem_code, payload=ProblemDemoteRequest())
        assert p2_exc.value.code == "CROSS_ORG_REFERENCES_EXIST"


def test_practice_rejudge_low_lane_and_accurate_recomputation(
    sqlite_sf: sessionmaker[Session],
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    settings = sample_settings.model_copy(update={"testcases_dir": str(tmp_path)})
    fake_cache = FakeRedis()
    fake_mq = FakeRedis()

    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        prob, bundle_v1 = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2300",
            org=fx["org_a"],
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        sub_wa = _create_submission(
            db,
            user=fx["student_a1"],
            problem=prob,
            bundle=bundle_v1,
            verdict="WA",
            context_type="practice",
        )
        sub_ac = _create_submission(
            db,
            user=fx["student_a2"],
            problem=prob,
            bundle=bundle_v1,
            verdict="AC",
            context_type="practice",
        )
        sub_contest = _create_submission(
            db,
            user=fx["student_a3"],
            problem=prob,
            bundle=bundle_v1,
            verdict="AC",
            context_type="contest",
        )
        assert prob.submission_count == 3
        assert prob.accepted_count == 2

        rel_v2, sha_v2, size_v2 = _create_valid_bundle_on_disk(
            tmp_path, bundle_id=bundle_v1.bundle_id, version=2
        )
        bundle_v2 = TestBundle(
            problem_id=prob.id,
            bundle_id=bundle_v1.bundle_id,
            version=2,
            provenance="manual",
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=size_v2,
            manifest_sha256=sha_v2,
            storage_path=rel_v2,
            uploaded_by=fx["super_admin"].id,
        )
        db.add(bundle_v2)
        db.flush()
        prob.active_test_bundle_id = bundle_v2.id
        db.commit()

        resp = rejudge_practice_submissions(
            db,
            id_or_code=prob.problem_code,
            payload=PracticeRejudgeRequest(),
            redis_cache=fake_cache,  # type: ignore[arg-type]
            redis_mq=fake_mq,  # type: ignore[arg-type]
            settings=settings,
        )
        assert resp.queued_count == 2
        assert resp.bundle_version == 2
        assert set(resp.submission_ids) == {sub_wa.id, sub_ac.id}
        assert len(fake_mq.streams) == 2
        for stream_name, fields in fake_mq.streams:
            assert stream_name == STREAM_JOBS_LOW
            env = json.loads(fields["payload"])
            assert env["priority"] == "low"
            assert env["job_type"] == "submission"
            assert is_rejudge_job_id(env["job_id"])
            assert env["payload"]["test_bundle"]["version"] == "2"

        db.refresh(sub_wa)
        db.refresh(sub_ac)
        db.refresh(sub_contest)
        assert sub_wa.bundle_version == 2 and not sub_wa.is_terminal
        assert sub_ac.bundle_version == 2 and not sub_ac.is_terminal
        assert sub_contest.bundle_version == 1 and sub_contest.is_terminal

        job_wa = sub_wa.judge_job_id
        job_ac = sub_ac.judge_job_id
        prob_id = prob.id
        s1_id = fx["student_a1"].id
        s2_id = fx["student_a2"].id

    def _finish_event(job_id: str, verdict: str) -> JudgeResultEvent:
        return JudgeResultEvent(
            schema_version="1.0",
            job_id=job_id,
            seq=2,
            event_type="finished",
            is_final=True,
            verdict=verdict,
            error=None,
            compile=None,
            summary=JobSummaryData(time_ms=10, memory_kb=1024, raw_score=100 if verdict == "AC" else 0, max_score=100),
            exit_code=0,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
            cases=(CaseResultData(case_id="01", verdict=verdict, time_ms=10, memory_kb=1024),),
        )

    apply_submission_result(sqlite_sf, fake_cache, _finish_event(job_wa, "AC"))  # type: ignore[arg-type]
    apply_submission_result(sqlite_sf, fake_cache, _finish_event(job_ac, "WA"))  # type: ignore[arg-type]
    apply_submission_result(sqlite_sf, fake_cache, _finish_event(job_wa, "WA"))  # type: ignore[arg-type]

    with sqlite_sf() as db:
        refreshed_prob = db.get(Problem, prob_id)
        assert refreshed_prob is not None
        assert refreshed_prob.submission_count == 3
        assert refreshed_prob.accepted_count == 2

        ups1 = db.get(UserProblemStatus, (s1_id, prob_id))
        ups2 = db.get(UserProblemStatus, (s2_id, prob_id))
        assert ups1 is not None and ups1.status == "ac" and ups1.attempt_count == 1
        assert ups2 is not None and ups2.status == "attempted" and ups2.first_ac_at is None and ups2.attempt_count == 1
        assert reconcile_platform_counters(db).problems_updated == 0


def test_data_issue_report_anti_griefing_guards_and_maintainer_queues(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a, org_b = fx["org_a"], fx["org_b"]
        s1_ctx = _make_auth_ctx(fx["student_a1"], org_a)
        s2_ctx = _make_auth_ctx(fx["student_a2"], org_a)
        s3_ctx = _make_auth_ctx(fx["student_a3"], org_a)
        sb1_ctx = _make_auth_ctx(fx["student_b1"], org_b)

        prob_unverified_ai, bundle_ai = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2401",
            org=org_a,
            creator=fx["teacher_a"],
            provenance="ai_generated",
            verified_by=None,
        )
        sub1 = _create_submission(db, user=fx["student_a1"], problem=prob_unverified_ai, bundle=bundle_ai)
        sub2 = _create_submission(db, user=fx["student_a2"], problem=prob_unverified_ai, bundle=bundle_ai)
        sub3 = _create_submission(db, user=fx["student_a3"], problem=prob_unverified_ai, bundle=bundle_ai)

        with pytest.raises(ApiError) as cross_sub_exc:
            create_data_issue_report(
                db,
                ctx=s2_ctx,
                id_or_code=prob_unverified_ai.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=sub1.id,
                    reason_category="wrong_output",
                    description="Trying someone else's submission",
                ),
            )
        assert cross_sub_exc.value.status_code == 404

        with pytest.raises(ApiError) as cross_org_exc:
            create_data_issue_report(
                db,
                ctx=sb1_ctx,
                id_or_code=prob_unverified_ai.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=sub1.id,
                    reason_category="wrong_output",
                    description="Cross org",
                ),
            )
        assert cross_org_exc.value.status_code == 404

        for idx in range(3):
            _, auto_dg, distinct = create_data_issue_report(
                db,
                ctx=s1_ctx,
                id_or_code=prob_unverified_ai.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=sub1.id,
                    reason_category="wrong_output",
                    description=f"Same student spam #{idx + 1}",
                ),
            )
            assert not auto_dg
            assert distinct == 1
        db.refresh(prob_unverified_ai)
        assert prob_unverified_ai.status == "published"

        _, auto_dg2, distinct2 = create_data_issue_report(
            db,
            ctx=s2_ctx,
            id_or_code=prob_unverified_ai.problem_code,
            payload=DataIssueReportCreateRequest(
                submission_id=sub2.id,
                reason_category="wrong_output",
                description="Second distinct student",
            ),
        )
        assert not auto_dg2
        assert distinct2 == 2
        db.refresh(prob_unverified_ai)
        assert prob_unverified_ai.status == "published"

        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
        _, auto_dg_contest, distinct_contest = create_data_issue_report(
            db,
            ctx=s3_ctx,
            id_or_code=prob_unverified_ai.problem_code,
            payload=DataIssueReportCreateRequest(
                submission_id=sub3.id,
                reason_category="wrong_output",
                description="Third student while in active contest",
            ),
        )
        assert not auto_dg_contest
        assert distinct_contest == 3
        db.refresh(prob_unverified_ai)
        assert prob_unverified_ai.status == "published"
        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: False)

        rep_trigger, auto_dg_real, distinct_real = create_data_issue_report(
            db,
            ctx=s3_ctx,
            id_or_code=prob_unverified_ai.problem_code,
            payload=DataIssueReportCreateRequest(
                submission_id=sub3.id,
                reason_category="wrong_output",
                description="Third student outside contest triggers downgrade",
            ),
        )
        assert auto_dg_real is True
        assert distinct_real == 3
        assert rep_trigger.status == "downgraded"
        db.refresh(prob_unverified_ai)
        assert prob_unverified_ai.status == "draft"
        open_left = db.execute(
            select(DataIssueReport).where(
                DataIssueReport.problem_id == prob_unverified_ai.id,
                DataIssueReport.status == "open",
            )
        ).scalars().all()
        assert len(open_left) == 0

        prob_verified_ai, bundle_ver = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2402",
            org=org_a,
            creator=fx["teacher_a"],
            provenance="ai_generated",
            verified_by=fx["teacher_a"].id,
        )
        for student_ctx, student_user in (
            (s1_ctx, fx["student_a1"]),
            (s2_ctx, fx["student_a2"]),
            (s3_ctx, fx["student_a3"]),
        ):
            sub_v = _create_submission(db, user=student_user, problem=prob_verified_ai, bundle=bundle_ver)
            _, dg_v, _ = create_data_issue_report(
                db,
                ctx=student_ctx,
                id_or_code=prob_verified_ai.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=sub_v.id,
                    reason_category="wrong_output",
                    description="Verified AI report",
                ),
            )
            assert dg_v is False
        db.refresh(prob_verified_ai)
        assert prob_verified_ai.status == "published"

        prob_imported, bundle_imp = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2403",
            org=org_a,
            creator=fx["teacher_a"],
            provenance="imported",
            verified_by=None,
        )
        last_imp_report: DataIssueReport | None = None
        for student_ctx, student_user in (
            (s1_ctx, fx["student_a1"]),
            (s2_ctx, fx["student_a2"]),
            (s3_ctx, fx["student_a3"]),
        ):
            sub_i = _create_submission(db, user=student_user, problem=prob_imported, bundle=bundle_imp)
            last_imp_report, dg_i, _ = create_data_issue_report(
                db,
                ctx=student_ctx,
                id_or_code=prob_imported.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=sub_i.id,
                    reason_category="invalid_input",
                    description="Imported bundle report",
                ),
            )
            assert dg_i is False
        db.refresh(prob_imported)
        assert prob_imported.status == "published"
        assert last_imp_report is not None

        org_b_queue = list_data_issue_reports(
            db,
            scope_mode="org",
            ctx=_make_auth_ctx(fx["org_admin_b"], org_b),
            scoped_org_id=org_b.id,
        )
        assert org_b_queue.total == 0

        with pytest.raises(ApiError) as cross_triage:
            triage_data_issue_report(
                db,
                scope_mode="org",
                ctx=_make_auth_ctx(fx["org_admin_b"], org_b),
                scoped_org_id=org_b.id,
                report_id=last_imp_report.id,
                action="dismiss",
                payload=DataIssueResolutionRequest(),
            )
        assert cross_triage.value.status_code == 404

        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
        with pytest.raises(ApiError) as manual_dg_contest:
            triage_data_issue_report(
                db,
                scope_mode="org",
                ctx=_make_auth_ctx(fx["org_admin_a"], org_a),
                scoped_org_id=org_a.id,
                report_id=last_imp_report.id,
                action="downgrade",
                payload=DataIssueResolutionRequest(),
            )
        assert manual_dg_contest.value.code == "PROBLEM_IN_ACTIVE_CONTEST"
        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: False)

        downgraded_rep, prev_st = triage_data_issue_report(
            db,
            scope_mode="org",
            ctx=_make_auth_ctx(fx["org_admin_a"], org_a),
            scoped_org_id=org_a.id,
            report_id=last_imp_report.id,
            action="downgrade",
            payload=DataIssueResolutionRequest(resolution_note="Investigating case 1"),
        )
        assert prev_st == "published"
        assert downgraded_rep.status == "downgraded"
        db.refresh(prob_imported)
        assert prob_imported.status == "draft"


def test_bundle_upload_rechecks_stewardship_and_storage_after_lock(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    spec = build_validated_bundle_from_files(
        [("1.in", b"2 3\n"), ("1.out", b"5\n")],
        checker_mode="standard",
    )

    with sqlite_sf() as db_setup:
        fx = _seed_two_orgs(db_setup)
        org_a = fx["org_a"]
        prob, bundle_v1 = _create_problem_with_bundle(
            db_setup,
            tmp_path,
            code="P2501",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="org_only",
            status="published",
        )
        prob_id = prob.id
        prob_code = prob.problem_code
        bundle_v1_id = bundle_v1.id
        org_a_id = org_a.id
        teacher_ctx = _make_auth_ctx(fx["teacher_a"], org_a)
        sa_ctx = _make_auth_ctx(fx["super_admin"])
        scoped_t_a = _make_scoped(fx["teacher_a"], org_a)
        promo_req = create_promotion_request(
            db_setup,
            scoped=scoped_t_a,
            id_or_code=prob_code,
            payload=PromotionRequestCreateRequest(request_note="Promote before race"),
            testcases_dir=tmp_path,
        )
        promo_req_id = promo_req.id

    with sqlite_sf() as db_teacher, sqlite_sf() as db_admin:
        stale_prob = get_editable_problem_or_404(
            db_teacher,
            teacher_ctx,
            prob_code,
            require_org_id=org_a_id,
        )
        assert stale_prob.visibility == "org_only"

        approve_promotion_request(
            db_admin,
            ctx=sa_ctx,
            request_id=promo_req_id,
            payload=ReviewActionRequest(review_note="Approved"),
            testcases_dir=tmp_path,
        )

        with pytest.raises(ApiError) as lock_exc:
            create_test_bundle_for_problem(
                db_teacher,
                problem=stale_prob,
                uploaded_by=teacher_ctx.actor_user.id,
                provenance="manual",
                spec=spec,
                testcases_dir=tmp_path,
                commit=True,
                auth_ctx=teacher_ctx,
                require_org_id=org_a_id,
            )
        assert lock_exc.value.status_code == 403
        assert lock_exc.value.code == "PROBLEM_STEWARDSHIP_LOCKED"

    with sqlite_sf() as db_check:
        prob_after = db_check.get(Problem, prob_id)
        org_after = db_check.get(Organization, org_a_id)
        bundles = db_check.execute(
            select(TestBundle).where(TestBundle.problem_id == prob_id)
        ).scalars().all()
        assert prob_after is not None and prob_after.visibility == "platform_public"
        assert prob_after.active_test_bundle_id == bundle_v1_id
        assert len(bundles) == 1
        assert org_after is not None and org_after.storage_used_bytes == 0

    with sqlite_sf() as db_sa:
        stale_sa_prob = db_sa.get(Problem, prob_id)
        assert stale_sa_prob is not None
        stale_sa_prob.visibility = "org_only"
        db_sa.expunge(stale_sa_prob)
        db_sa.add(stale_sa_prob)
        db_sa.rollback()
        fresh_sa_prob = db_sa.get(Problem, prob_id)
        assert fresh_sa_prob is not None
        bundle_v2, _ = create_test_bundle_for_problem(
            db_sa,
            problem=fresh_sa_prob,
            uploaded_by=sa_ctx.actor_user.id,
            provenance="manual",
            spec=spec,
            testcases_dir=tmp_path,
            commit=True,
            auth_ctx=sa_ctx,
            require_org_id=None,
        )
        assert bundle_v2.version == 2
        org_final = db_sa.get(Organization, org_a_id)
        assert org_final is not None and org_final.storage_used_bytes == 0


def test_rejudge_xadd_failure_preserves_verdict_bundle_detail_and_allows_retry(
    sqlite_sf: sessionmaker[Session],
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    settings = sample_settings.model_copy(update={"testcases_dir": str(tmp_path)})
    fake_cache = FakeRedis()
    fake_mq = FakeRedis()

    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        prob, bundle_v1 = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2502",
            org=fx["org_a"],
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        sub_ac = _create_submission(
            db,
            user=fx["student_a1"],
            problem=prob,
            bundle=bundle_v1,
            verdict="AC",
            context_type="practice",
        )
        sub_ac.time_ms = 17
        sub_ac.memory_kb = 2048
        sub_ac.raw_score = 100
        sub_ac.max_score = 100
        orig_detail = db.get(SubmissionDetail, sub_ac.id)
        assert orig_detail is not None
        orig_cases = [{"case_id": "01", "verdict": "AC", "time_ms": 17, "memory_kb": 2048}]
        orig_detail.compile_output = "clean compile"
        orig_detail.case_results_json = orig_cases
        orig_detail.error_message = None
        db.commit()

        orig_job_id = sub_ac.judge_job_id
        orig_finished_at = sub_ac.finished_at

        rel_v2, sha_v2, size_v2 = _create_valid_bundle_on_disk(
            tmp_path, bundle_id=bundle_v1.bundle_id, version=2
        )
        bundle_v2 = TestBundle(
            problem_id=prob.id,
            bundle_id=bundle_v1.bundle_id,
            version=2,
            provenance="manual",
            checker_type="standard",
            testcase_count=1,
            total_size_bytes=size_v2,
            manifest_sha256=sha_v2,
            storage_path=rel_v2,
            uploaded_by=fx["super_admin"].id,
        )
        db.add(bundle_v2)
        db.flush()
        prob.active_test_bundle_id = bundle_v2.id
        db.commit()

        fake_mq.fail_on_xadd_index = 0
        failed_resp = rejudge_practice_submissions(
            db,
            id_or_code=prob.problem_code,
            payload=PracticeRejudgeRequest(only_outdated_bundle=True),
            redis_cache=cast(Any, fake_cache),
            redis_mq=cast(Any, fake_mq),
            settings=settings,
        )
        assert failed_resp.queued_count == 0
        assert failed_resp.failed_count == 1
        assert failed_resp.submission_ids == []

        db.expire_all()
        restored_sub = db.get(Submission, sub_ac.id)
        restored_detail = db.get(SubmissionDetail, sub_ac.id)
        refreshed_prob = db.get(Problem, prob.id)
        refreshed_ups = db.get(UserProblemStatus, (fx["student_a1"].id, prob.id))
        assert restored_sub is not None
        assert restored_sub.judge_job_id == orig_job_id
        assert restored_sub.bundle_id == bundle_v1.bundle_id
        assert restored_sub.bundle_version == 1
        assert restored_sub.status == "finished"
        assert restored_sub.verdict == "AC"
        assert restored_sub.is_terminal is True
        assert restored_sub.time_ms == 17
        assert restored_sub.memory_kb == 2048
        assert restored_sub.raw_score == 100
        assert restored_sub.max_score == 100
        assert restored_sub.passed_cases == 1
        assert restored_sub.finished_at == orig_finished_at
        assert restored_detail is not None
        assert restored_detail.compile_output == "clean compile"
        assert restored_detail.case_results_json == orig_cases
        assert restored_detail.error_message is None
        assert refreshed_prob is not None
        assert refreshed_prob.submission_count == 1
        assert refreshed_prob.accepted_count == 1
        assert refreshed_ups is not None and refreshed_ups.status == "ac" and refreshed_ups.attempt_count == 1

        fake_mq.fail_on_xadd_index = None
        retry_resp = rejudge_practice_submissions(
            db,
            id_or_code=prob.problem_code,
            payload=PracticeRejudgeRequest(only_outdated_bundle=True),
            redis_cache=cast(Any, fake_cache),
            redis_mq=cast(Any, fake_mq),
            settings=settings,
        )
        assert retry_resp.queued_count == 1
        assert retry_resp.failed_count == 0
        assert retry_resp.submission_ids == [sub_ac.id]

        db.expire_all()
        queued_sub = db.get(Submission, sub_ac.id)
        assert queued_sub is not None
        rejudge_job_id = queued_sub.judge_job_id

    apply_submission_result(
        sqlite_sf,
        cast(Any, fake_cache),
        JudgeResultEvent(
            schema_version="1.0",
            job_id=rejudge_job_id,
            seq=1,
            event_type="testcase_progress",
            is_final=False,
            verdict=None,
            error=None,
            compile=None,
            summary=None,
            exit_code=None,
            stdout=None,
            stdout_truncated=False,
            stderr=None,
            stderr_truncated=False,
            raw={},
            case=CaseResultData(case_id="02", verdict="WA", time_ms=9, memory_kb=512),
        ),
    )
    with sqlite_sf() as db:
        mid_detail = db.get(SubmissionDetail, sub_ac.id)
        assert mid_detail is not None
        assert mid_detail.compile_output is None
        assert mid_detail.case_results_json is not None
        assert [c["case_id"] for c in mid_detail.case_results_json] == ["02"]


def test_data_issue_report_enforces_submission_ownership(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a, org_b = fx["org_a"], fx["org_b"]
        prob, bundle = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2503",
            org=org_a,
            creator=fx["teacher_a"],
            provenance="ai_generated",
            verified_by=None,
        )
        student_sub = _create_submission(
            db,
            user=fx["student_a1"],
            problem=prob,
            bundle=bundle,
            verdict="WA",
        )
        teacher_sub = _create_submission(
            db,
            user=fx["teacher_a"],
            problem=prob,
            bundle=bundle,
            verdict="WA",
        )

        with pytest.raises(ApiError) as teacher_exc:
            create_data_issue_report(
                db,
                ctx=_make_auth_ctx(fx["teacher_a"], org_a),
                id_or_code=prob.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=student_sub.id,
                    reason_category="wrong_output",
                    description="Teacher referencing student submission",
                ),
            )
        assert teacher_exc.value.status_code == 403
        assert teacher_exc.value.code == "SUBMISSION_OWNERSHIP_REQUIRED"

        with pytest.raises(ApiError) as oa_exc:
            create_data_issue_report(
                db,
                ctx=_make_auth_ctx(fx["org_admin_a"], org_a),
                id_or_code=prob.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=student_sub.id,
                    reason_category="wrong_output",
                    description="Org admin referencing student submission",
                ),
            )
        assert oa_exc.value.status_code == 403
        assert oa_exc.value.code == "SUBMISSION_OWNERSHIP_REQUIRED"

        with pytest.raises(ApiError) as cross_org_exc:
            create_data_issue_report(
                db,
                ctx=_make_auth_ctx(fx["teacher_b"], org_b),
                id_or_code=prob.problem_code,
                payload=DataIssueReportCreateRequest(
                    submission_id=student_sub.id,
                    reason_category="wrong_output",
                    description="Cross org teacher referencing org A submission",
                ),
            )
        assert cross_org_exc.value.status_code == 404

        own_rep, auto_dg, distinct_students = create_data_issue_report(
            db,
            ctx=_make_auth_ctx(fx["teacher_a"], org_a),
            id_or_code=prob.problem_code,
            payload=DataIssueReportCreateRequest(
                submission_id=teacher_sub.id,
                reason_category="wrong_output",
                description="Teacher reporting own submission",
            ),
        )
        assert own_rep.submission_id == teacher_sub.id
        assert auto_dg is False
        assert distinct_students == 0


def test_active_contest_blocks_patch_visibility_and_restore(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a = fx["org_a"]
        sa_ctx = _make_auth_ctx(fx["super_admin"])
        prob, _ = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2504",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="org_only",
            status="published",
        )

        monkeypatch.setattr(seams, "is_problem_in_active_contest", lambda _db, _pid, **_kw: True)
        for target_visibility in ("platform_public", "private"):
            with pytest.raises(ApiError) as vis_exc:
                create_or_update_problem(
                    db,
                    ctx=sa_ctx,
                    problem=prob,
                    payload=ProblemUpdateRequest(visibility=target_visibility),
                    testcases_dir=tmp_path,
                )
            assert vis_exc.value.status_code == 409
            assert vis_exc.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        with pytest.raises(ApiError) as restore_exc:
            restore_problem(db, prob)
        assert restore_exc.value.status_code == 409
        assert restore_exc.value.code == "PROBLEM_IN_ACTIVE_CONTEST"

        db.refresh(prob)
        assert prob.visibility == "org_only"
        assert prob.status == "published"


def test_original_language_statement_edit_proposal_marks_and_preserves_zh_stale(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a = fx["org_a"]
        scoped_t_a = _make_scoped(fx["teacher_a"], org_a)
        sa_ctx = _make_auth_ctx(fx["super_admin"])

        prob, _ = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2505",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="platform_public",
            charge_org_storage=False,
        )
        db.execute(
            update(ProblemStatement)
            .where(ProblemStatement.problem_id == prob.id, ProblemStatement.lang == "zh")
            .values(
                is_original=False,
                is_stale=False,
                translation_source="ai_deepseek",
                title="原始中文标题",
                description_md="原始中文描述",
            )
        )
        db.add(
            ProblemStatement(
                problem_id=prob.id,
                lang="en",
                is_original=True,
                is_stale=False,
                translation_source=None,
                title="Original English Title",
                description_md="Original English Description",
                input_format_md="In",
                output_format_md="Out",
                constraints_and_hints_md="n <= 10",
                samples_json=[{"input": "1 2\n", "output": "3\n"}],
            )
        )
        db.commit()

        prop_en_1 = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="statement",
                summary="Edit English original title",
                patch_json={"lang": "en", "title": "Updated English Title"},
            ),
        )
        apply_edit_proposal(db, ctx=sa_ctx, proposal_id=prop_en_1.id, payload=ReviewActionRequest())

        stmts = {
            s.lang: s
            for s in db.execute(
                select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
            ).scalars().all()
        }
        assert stmts["en"].title == "Updated English Title"
        assert stmts["en"].is_original is True
        assert stmts["en"].is_stale is False
        assert stmts["zh"].title == "原始中文标题"
        assert stmts["zh"].description_md == "原始中文描述"
        assert stmts["zh"].translation_source == "ai_deepseek"
        assert stmts["zh"].is_stale is True

        prop_en_2 = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="statement",
                summary="Second English edit keeps zh stale",
                patch_json={"lang": "en", "title": "Updated English Title v2"},
            ),
        )
        apply_edit_proposal(db, ctx=sa_ctx, proposal_id=prop_en_2.id, payload=ReviewActionRequest())
        db.expire_all()
        stmts_2 = {
            s.lang: s
            for s in db.execute(
                select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
            ).scalars().all()
        }
        assert stmts_2["en"].title == "Updated English Title v2"
        assert stmts_2["zh"].title == "原始中文标题"
        assert stmts_2["zh"].is_stale is True

        prop_zh = create_edit_proposal(
            db,
            scoped=scoped_t_a,
            id_or_code=prob.problem_code,
            payload=EditProposalCreateRequest(
                proposal_type="statement",
                summary="Update Chinese translation",
                patch_json={"lang": "zh", "title": "人工修订中文标题"},
            ),
        )
        apply_edit_proposal(db, ctx=sa_ctx, proposal_id=prop_zh.id, payload=ReviewActionRequest())
        db.expire_all()
        stmts_3 = {
            s.lang: s
            for s in db.execute(
                select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
            ).scalars().all()
        }
        assert stmts_3["zh"].title == "人工修订中文标题"
        assert stmts_3["zh"].is_stale is False
        assert stmts_3["zh"].translation_source == "manual"
        assert stmts_3["zh"].translated_by == fx["super_admin"].id


def test_submission_to_detail_hides_stale_results_while_pending_and_rejudge_clears_after_enqueue(
    sqlite_sf: sessionmaker[Session],
    sample_settings: Settings,
    tmp_path: Path,
) -> None:
    from typing import cast

    from redis import Redis

    from app.modules.submissions.service import submission_to_detail

    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a = fx["org_a"]
        prob, bundle_v1 = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2506",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="org_only",
            charge_org_storage=False,
        )
        spec_v2 = build_validated_bundle_from_files([("1.in", b"10 20\n"), ("1.out", b"30\n")])
        bundle_v2, _ = create_test_bundle_for_problem(
            db,
            problem=prob,
            uploaded_by=fx["teacher_a"].id,
            provenance="imported",
            spec=spec_v2,
            testcases_dir=tmp_path,
            charge_org_storage=False,
        )
        prob.active_test_bundle_id = bundle_v2.id
        sub = Submission(
            problem_id=prob.id,
            user_id=fx["student_a1"].id,
            org_id=org_a.id,
            context_type="practice",
            language="cpp20",
            bundle_id=bundle_v1.bundle_id,
            bundle_version=bundle_v1.version,
            judge_job_id="sub_old_v1",
            status="finished",
            verdict="AC",
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
        )
        db.add(sub)
        db.flush()
        detail = SubmissionDetail(
            submission_id=sub.id,
            source_code="int main(){return 0;}",
            compile_output="ok-v1",
            case_results_json=[{"case_id": "1", "verdict": "AC", "time_ms": 5, "memory_kb": 1024}],
            error_message=None,
        )
        db.add(detail)
        db.commit()

        fake_mq = cast(Redis, FakeRedis())
        fake_cache = cast(Redis, FakeRedis())
        resp = rejudge_practice_submissions(
            db,
            id_or_code=prob.problem_code,
            payload=PracticeRejudgeRequest(only_outdated_bundle=True),
            redis_mq=fake_mq,
            redis_cache=fake_cache,
            settings=sample_settings.model_copy(update={"testcases_dir": str(tmp_path)}),
        )
        assert resp.queued_count == 1

        db.expire_all()
        refreshed_sub = db.get(Submission, sub.id)
        refreshed_detail = db.get(SubmissionDetail, sub.id)
        assert refreshed_sub is not None and refreshed_detail is not None
        assert refreshed_sub.status == "pending"
        assert refreshed_sub.bundle_version == bundle_v2.version
        assert refreshed_detail.case_results_json is None
        assert refreshed_detail.compile_output is None

        refreshed_detail.case_results_json = [{"case_id": "1", "verdict": "AC", "time_ms": 5, "memory_kb": 1024}]
        rendered = submission_to_detail(refreshed_sub, refreshed_detail, problem_code=prob.problem_code)
        assert rendered.status == "pending"
        assert rendered.case_results == []
        assert rendered.compile_output is None


def test_publish_problem_locks_problem_before_bundle_verification(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.problems import service as prob_service

    events: list[str] = []
    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        org_a = fx["org_a"]
        prob, _ = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2507",
            org=org_a,
            creator=fx["teacher_a"],
            visibility="org_only",
            charge_org_storage=False,
        )
        prob.status = "draft"
        db.commit()

        orig_execute = db.execute

        def _spy_execute(statement: Any, *args: Any, **kwargs: Any) -> Any:
            if getattr(statement, "_for_update_arg", None) is not None and "problems" in str(statement):
                events.append("lock_problem")
            return orig_execute(statement, *args, **kwargs)

        orig_verify = prob_service.verify_active_test_bundle_for_publish

        def _spy_verify(session: Any, locked: Any, *, testcases_dir: Any) -> Any:
            events.append("verify_bundle")
            return orig_verify(session, locked, testcases_dir=testcases_dir)

        monkeypatch.setattr(db, "execute", _spy_execute)
        monkeypatch.setattr(prob_service, "verify_active_test_bundle_for_publish", _spy_verify)
        published = prob_service.publish_problem(db, prob, testcases_dir=tmp_path)
        assert published.status == "published"
        assert events[:2] == ["lock_problem", "verify_bundle"]


def test_practice_rejudge_enqueues_to_redis_even_if_post_commit_counter_recompute_raises(
    sqlite_sf: sessionmaker[Session],
    sample_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from redis import Redis

    from app.modules.governance import service as gov_service

    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        prob, bundle_v1 = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2508",
            org=fx["org_a"],
            creator=fx["teacher_a"],
            visibility="org_only",
            charge_org_storage=False,
        )
        spec_v2 = build_validated_bundle_from_files([("1.in", b"10 20\n"), ("1.out", b"30\n")])
        bundle_v2, _ = create_test_bundle_for_problem(
            db,
            problem=prob,
            uploaded_by=fx["teacher_a"].id,
            provenance="imported",
            spec=spec_v2,
            testcases_dir=tmp_path,
            charge_org_storage=False,
        )
        prob.active_test_bundle_id = bundle_v2.id
        sub = Submission(
            org_id=fx["org_a"].id,
            user_id=fx["student_a1"].id,
            problem_id=prob.id,
            context_type="practice",
            language="cpp20",
            bundle_id=bundle_v1.bundle_id,
            bundle_version=bundle_v1.version,
            judge_job_id="sub_p2508_v1",
            status="finished",
            verdict="AC",
            passed_cases=1,
            total_cases=1,
            is_terminal=True,
        )
        db.add(sub)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub.id, source_code="int main(){return 0;}"))
        db.commit()

        def _boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("simulated mysql 1205 lock wait timeout")

        monkeypatch.setattr(gov_service, "recompute_problem_and_user_status", _boom)

        fake_mq = FakeRedis()
        fake_cache = FakeRedis()
        resp = rejudge_practice_submissions(
            db,
            id_or_code=prob.problem_code,
            payload=PracticeRejudgeRequest(only_outdated_bundle=True),
            redis_mq=cast(Redis, fake_mq),
            redis_cache=cast(Redis, fake_cache),
            settings=sample_settings.model_copy(update={"testcases_dir": str(tmp_path)}),
        )
        assert resp.queued_count == 1
        assert resp.failed_count == 0
        assert len([entry for entry in fake_mq.streams if entry[0] == STREAM_JOBS_LOW]) == 1
        db.expire_all()
        refreshed = db.get(Submission, sub.id)
        assert refreshed is not None
        assert refreshed.status == "pending"
        assert refreshed.is_terminal is False


def test_practice_rejudge_terminal_result_retry_repairs_stale_counters_after_post_commit_failure(
    sqlite_sf: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from redis import Redis

    from app.modules.judge_transport.contract import JobSummaryData, JudgeResultEvent
    from app.modules.submissions import result_handler as rh

    with sqlite_sf() as db:
        fx = _seed_two_orgs(db)
        prob, bundle_v1 = _create_problem_with_bundle(
            db,
            tmp_path,
            code="P2509",
            org=fx["org_a"],
            creator=fx["teacher_a"],
            visibility="org_only",
            charge_org_storage=False,
        )
        rj_job_id = generate_rejudge_job_id()
        sub = Submission(
            org_id=fx["org_a"].id,
            user_id=fx["student_a1"].id,
            problem_id=prob.id,
            context_type="practice",
            language="cpp20",
            bundle_id=bundle_v1.bundle_id,
            bundle_version=bundle_v1.version,
            judge_job_id=rj_job_id,
            status="pending",
            verdict=None,
            passed_cases=0,
            total_cases=1,
            is_terminal=False,
        )
        db.add(sub)
        db.flush()
        db.add(SubmissionDetail(submission_id=sub.id, source_code="int main(){return 0;}"))
        db.commit()
        prob_id = int(prob.id)
        stu_id = int(fx["student_a1"].id)

    event = JudgeResultEvent(
        schema_version="1.0",
        job_id=rj_job_id,
        seq=1,
        event_type="finished",
        is_final=True,
        verdict="AC",
        error=None,
        compile=None,
        summary=JobSummaryData(raw_score=100, max_score=100, time_ms=5, memory_kb=1024),
        exit_code=0,
        stdout=None,
        stdout_truncated=False,
        stderr=None,
        stderr_truncated=False,
        raw={},
    )

    orig_recompute = rh.recompute_problem_and_user_status
    calls = {"n": 0}

    def _fail_once(*args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated mysql 1205 lock wait timeout")
        orig_recompute(*args, **kwargs)

    monkeypatch.setattr(rh, "recompute_problem_and_user_status", _fail_once)
    fake_cache = cast(Redis, FakeRedis())

    with pytest.raises(RuntimeError, match="1205"):
        rh.apply_submission_result(sqlite_sf, fake_cache, event)

    with sqlite_sf() as db:
        prob_mid = db.get(Problem, prob_id)
        assert prob_mid is not None
        assert prob_mid.submission_count == 0
        assert prob_mid.accepted_count == 0

    assert rh.apply_submission_result(sqlite_sf, fake_cache, event) is True

    with sqlite_sf() as db:
        prob_after = db.get(Problem, prob_id)
        ups_after = db.get(UserProblemStatus, (stu_id, prob_id))
        assert prob_after is not None
        assert prob_after.submission_count == 1
        assert prob_after.accepted_count == 1
        assert ups_after is not None
        assert ups_after.status == "ac"
        assert ups_after.attempt_count == 1
