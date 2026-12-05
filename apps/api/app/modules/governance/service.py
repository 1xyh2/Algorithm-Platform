from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from redis import Redis
from sqlalchemy import and_, case, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import Settings
from app.models.governance import (
    DataIssueReport,
    ProblemEditProposal,
    PromotionRequest,
)
from app.models.org_user import Organization, User, utc_now
from app.models.problem import (
    Problem,
    ProblemStatement,
    ProblemTopicTag,
    TestBundle,
)
from app.models.submission import Submission, SubmissionDetail
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.governance import seams
from app.modules.governance.domain import (
    GovernanceValidationError,
    should_auto_downgrade_problem,
    validate_edit_proposal_patch,
)
from app.modules.governance.schemas import (
    DataIssueReasonCategory,
    DataIssueReportCreateRequest,
    DataIssueReportCreateResponse,
    DataIssueReportListResponse,
    DataIssueReportResponse,
    DataIssueReportStatus,
    DataIssueResolutionRequest,
    EditProposalCreateRequest,
    EditProposalListResponse,
    EditProposalResponse,
    EditProposalStatus,
    EditProposalType,
    PracticeRejudgeRequest,
    PracticeRejudgeResponse,
    ProblemDemoteRequest,
    PromotionRequestCreateRequest,
    PromotionRequestListResponse,
    PromotionRequestResponse,
    PromotionRequestStatus,
    ReviewActionRequest,
    WithdrawActionRequest,
)
from app.modules.judge_transport import (
    STREAM_JOBS_LOW,
    build_submission_job_envelope,
    enqueue_judge_job,
    generate_rejudge_job_id,
)
from app.modules.orgs.quotas import is_mysql_session, lock_organization
from app.modules.problems.limits import compute_effective_limits
from app.modules.problems.schemas import (
    LanguageLimitOverridePayload,
    ProblemListResponse,
    ProblemSamplePayload,
    ProblemStatementPayload,
    ProblemStatus,
    ProblemVisibility,
)
from app.modules.problems.service import (
    _choose_primary_statement,
    _collect_markdown_texts,
    _reload_problem_fresh,
    _replace_problem_tags,
    _serialize_overrides,
    _serialize_samples,
    _validate_and_resolve_tag_ids,
    attach_problem_assets,
    find_problem_by_id_or_code,
    get_user_problem_statuses,
    get_visible_problem_or_404,
    problem_to_list_item,
    verify_active_test_bundle_for_publish,
)
from app.modules.submissions.result_handler import recompute_problem_and_user_status
from app.modules.submissions.service import get_visible_submission_or_404
from app.modules.submissions.store import invalidate_profile_analytics_cache

logger = logging.getLogger(__name__)

DataIssueScopeMode = Literal["admin", "org", "teach"]
DataIssueTriageAction = Literal["downgrade", "resolve", "dismiss"]

_AUTO_DOWNGRADE_NOTE = (
    "Auto-downgraded to draft after 3 distinct student reports on unverified "
    "AI-generated test bundle"
)


def _build_org_audit_event(
    scoped: OrgScopedAuthContext,
    *,
    native_event_type: str,
    resource_type: str,
    resource_id: str | int,
    action: str,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    if scoped.is_acting_org:
        return AuditEvent(
            event_type="super_admin.org_write",
            actor_user_id=scoped.actor_user.id,
            actor_username=scoped.actor_user.username,
            actor_role=scoped.actor_user.role.value,
            target_org_id=scoped.org_id,
            resource_type=resource_type,
            resource_id=str(resource_id),
            metadata={"action": action, **(metadata or {})},
        )
    return AuditEvent(
        event_type=native_event_type,
        actor_user_id=scoped.actor_user.id,
        actor_username=scoped.actor_user.username,
        actor_role=scoped.actor_user.role.value,
        target_org_id=scoped.org_id,
        resource_type=resource_type,
        resource_id=str(resource_id),
        metadata=dict(metadata or {}),
    )


def _lock_problem_by_id(db: Session, problem_id: int) -> Problem | None:
    stmt = (
        select(Problem)
        .where(Problem.id == problem_id)
        .options(
            selectinload(Problem.statements),
            selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
            selectinload(Problem.active_test_bundle),
        )
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _sum_problem_bundle_bytes(db: Session, problem_id: int) -> int:
    stmt = select(TestBundle.total_size_bytes).where(TestBundle.problem_id == problem_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update(read=True)
    return sum(int(size) for size in db.execute(stmt).scalars().all())


def has_cross_org_problem_references(
    db: Session,
    problem_id: int,
    origin_org_id: int | None,
) -> bool:
    return seams.has_cross_org_problem_references(db, problem_id, origin_org_id)


def _problem_primary_title(problem: Problem) -> str:
    primary = _choose_primary_statement(problem.statements)
    return primary.title if primary is not None else problem.problem_code


def promotion_request_to_response(req: PromotionRequest) -> PromotionRequestResponse:
    problem = req.problem
    return PromotionRequestResponse(
        id=req.id,
        problem_id=req.problem_id,
        problem_code=problem.problem_code,
        problem_title=_problem_primary_title(problem),
        problem_status=cast(ProblemStatus, problem.status),
        problem_visibility=cast(ProblemVisibility, problem.visibility),
        origin_org_id=req.origin_org_id,
        origin_org_name=req.origin_org.name if req.origin_org is not None else None,
        origin_org_slug=req.origin_org.slug if req.origin_org is not None else None,
        requested_by=req.requested_by,
        requested_by_username=req.requester.username if req.requester is not None else None,
        status=cast(PromotionRequestStatus, req.status),
        request_note=req.request_note,
        reviewed_by=req.reviewed_by,
        reviewed_by_username=req.reviewer.username if req.reviewer is not None else None,
        review_note=req.review_note,
        reviewed_at=req.reviewed_at,
        created_at=req.created_at,
        updated_at=req.updated_at,
    )


def edit_proposal_to_response(proposal: ProblemEditProposal) -> EditProposalResponse:
    problem = proposal.problem
    return EditProposalResponse(
        id=proposal.id,
        problem_id=proposal.problem_id,
        problem_code=problem.problem_code,
        problem_title=_problem_primary_title(problem),
        origin_org_id=proposal.origin_org_id,
        origin_org_name=proposal.origin_org.name if proposal.origin_org is not None else None,
        origin_org_slug=proposal.origin_org.slug if proposal.origin_org is not None else None,
        proposed_by=proposal.proposed_by,
        proposed_by_username=proposal.proposer.username if proposal.proposer is not None else None,
        status=cast(EditProposalStatus, proposal.status),
        proposal_type=cast(EditProposalType, proposal.proposal_type),
        summary=proposal.summary,
        patch_json=dict(proposal.patch_json or {}),
        reviewed_by=proposal.reviewed_by,
        reviewed_by_username=proposal.reviewer.username if proposal.reviewer is not None else None,
        review_note=proposal.review_note,
        reviewed_at=proposal.reviewed_at,
        created_at=proposal.created_at,
        updated_at=proposal.updated_at,
    )


def data_issue_report_to_response(report: DataIssueReport) -> DataIssueReportResponse:
    problem = report.problem
    bundle = report.test_bundle
    return DataIssueReportResponse(
        id=report.id,
        problem_id=report.problem_id,
        problem_code=problem.problem_code,
        problem_title=_problem_primary_title(problem),
        problem_status=cast(ProblemStatus, problem.status),
        problem_visibility=cast(ProblemVisibility, problem.visibility),
        problem_origin_org_id=problem.origin_org_id,
        test_bundle_id=report.test_bundle_id,
        bundle_id=bundle.bundle_id if bundle is not None else None,
        bundle_version=bundle.version if bundle is not None else None,
        bundle_provenance=bundle.provenance if bundle is not None else None,
        bundle_verified=bool(bundle.verified_by is not None) if bundle is not None else False,
        submission_id=report.submission_id,
        reporter_user_id=report.reporter_user_id,
        reporter_username=report.reporter.username if report.reporter is not None else None,
        reporter_role=report.reporter.role if report.reporter is not None else None,
        reporter_org_id=report.reporter_org_id,
        reason_category=cast(DataIssueReasonCategory, report.reason_category),
        description=report.description,
        status=cast(DataIssueReportStatus, report.status),
        resolved_by=report.resolved_by,
        resolved_by_username=report.resolver.username if report.resolver is not None else None,
        resolution_note=report.resolution_note,
        resolved_at=report.resolved_at,
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def _reload_promotion_request(db: Session, request_id: int) -> PromotionRequest:
    row = db.execute(
        select(PromotionRequest)
        .where(PromotionRequest.id == request_id)
        .options(
            selectinload(PromotionRequest.problem).selectinload(Problem.statements),
            selectinload(PromotionRequest.origin_org),
            selectinload(PromotionRequest.requester),
            selectinload(PromotionRequest.reviewer),
        )
        .execution_options(populate_existing=True)
    ).scalar_one()
    return row


def _reload_edit_proposal(db: Session, proposal_id: int) -> ProblemEditProposal:
    row = db.execute(
        select(ProblemEditProposal)
        .where(ProblemEditProposal.id == proposal_id)
        .options(
            selectinload(ProblemEditProposal.problem).selectinload(Problem.statements),
            selectinload(ProblemEditProposal.origin_org),
            selectinload(ProblemEditProposal.proposer),
            selectinload(ProblemEditProposal.reviewer),
        )
        .execution_options(populate_existing=True)
    ).scalar_one()
    return row


def _reload_data_issue_report(db: Session, report_id: int) -> DataIssueReport:
    row = db.execute(
        select(DataIssueReport)
        .where(DataIssueReport.id == report_id)
        .options(
            selectinload(DataIssueReport.problem).selectinload(Problem.statements),
            selectinload(DataIssueReport.test_bundle),
            selectinload(DataIssueReport.reporter),
            selectinload(DataIssueReport.resolver),
        )
        .execution_options(populate_existing=True)
    ).scalar_one()
    return row


def create_promotion_request(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    id_or_code: str,
    payload: PromotionRequestCreateRequest,
    testcases_dir: str | Path,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> PromotionRequest:
    found = find_problem_by_id_or_code(db, id_or_code)
    if found is None or found.origin_org_id != scoped.org_id:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    problem = _lock_problem_by_id(db, found.id)
    if problem is None or problem.origin_org_id != scoped.org_id:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    if problem.visibility == "platform_public":
        raise ApiError(
            409,
            "PROBLEM_ALREADY_PUBLIC",
            "Problem is already Platform Public",
        )
    if problem.visibility != "org_only":
        raise ApiError(
            422,
            "PROMOTION_REQUIRES_ORG_ONLY",
            "Only org_only problems can be submitted for promotion",
        )
    if problem.status != "published":
        raise ApiError(
            422,
            "PROMOTION_REQUIRES_PUBLISHED",
            "Only published problems can be submitted for promotion",
        )

    verify_active_test_bundle_for_publish(db, problem, testcases_dir=testcases_dir)

    if seams.is_problem_in_active_contest(
        db,
        problem.id,
        include_scheduled=True,
        now_utc=now_utc,
    ):
        raise ApiError(
            409,
            "PROBLEM_IN_ACTIVE_CONTEST",
            "Cannot request promotion while problem is referenced by an upcoming or active contest",
        )

    existing_pending = db.execute(
        select(PromotionRequest.id).where(
            PromotionRequest.problem_id == problem.id,
            PromotionRequest.status == "pending",
        )
    ).scalar_one_or_none()
    if existing_pending is not None:
        raise ApiError(
            409,
            "PROMOTION_ALREADY_PENDING",
            "A pending promotion request already exists for this problem",
        )

    req = PromotionRequest(
        problem_id=problem.id,
        origin_org_id=scoped.org_id,
        requested_by=scoped.actor_user.id,
        status="pending",
        request_note=payload.request_note,
    )
    db.add(req)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "PROMOTION_ALREADY_PENDING",
            "A pending promotion request already exists for this problem",
        ) from exc

    audit_event = _build_org_audit_event(
        scoped,
        native_event_type="promotion_request.created",
        resource_type="promotion_request",
        resource_id=req.id,
        action="create_promotion_request",
        metadata={
            "problem_id": problem.id,
            "problem_code": problem.problem_code,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)

    return _reload_promotion_request(db, req.id)


def list_promotion_requests(
    db: Session,
    *,
    status: str | None = None,
    org_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PromotionRequestListResponse:
    filters: list[Any] = []
    if status is not None:
        filters.append(PromotionRequest.status == status)
    if org_id is not None:
        filters.append(PromotionRequest.origin_org_id == org_id)

    total = int(
        db.execute(select(func.count(PromotionRequest.id)).where(*filters)).scalar_one()
    )
    order_cols = (
        (PromotionRequest.created_at.asc(), PromotionRequest.id.asc())
        if status == "pending"
        else (PromotionRequest.created_at.desc(), PromotionRequest.id.desc())
    )
    rows = (
        db.execute(
            select(PromotionRequest)
            .where(*filters)
            .options(
                selectinload(PromotionRequest.problem).selectinload(Problem.statements),
                selectinload(PromotionRequest.origin_org),
                selectinload(PromotionRequest.requester),
                selectinload(PromotionRequest.reviewer),
            )
            .order_by(*order_cols)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return PromotionRequestListResponse(
        items=[promotion_request_to_response(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def withdraw_promotion_request(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    request_id: int,
    payload: WithdrawActionRequest,
    audit_recorder: AuditRecorder | None = None,
) -> PromotionRequest:
    stmt = select(PromotionRequest).where(PromotionRequest.id == request_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    req = db.execute(stmt).scalar_one_or_none()
    if req is None or req.origin_org_id != scoped.org_id:
        raise ApiError(404, "PROMOTION_REQUEST_NOT_FOUND", "Promotion request not found")
    if req.status != "pending":
        raise ApiError(
            409,
            "PROMOTION_REQUEST_NOT_PENDING",
            f"Promotion request is already '{req.status}'",
        )

    problem = db.get(Problem, req.problem_id)
    req.status = "withdrawn"
    req.reviewed_by = scoped.actor_user.id
    req.review_note = payload.note
    req.reviewed_at = utc_now()
    audit_event = _build_org_audit_event(
        scoped,
        native_event_type="promotion_request.withdrawn",
        resource_type="promotion_request",
        resource_id=req.id,
        action="withdraw_promotion_request",
        metadata={
            "problem_id": req.problem_id,
            "problem_code": problem.problem_code if problem is not None else None,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_promotion_request(db, req.id)


def approve_promotion_request(
    db: Session,
    *,
    ctx: AuthContext,
    request_id: int,
    payload: ReviewActionRequest,
    testcases_dir: str | Path,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[PromotionRequest, int]:
    req_stmt = select(PromotionRequest).where(PromotionRequest.id == request_id)
    if is_mysql_session(db):
        req_stmt = req_stmt.with_for_update()
    req = db.execute(req_stmt).scalar_one_or_none()
    if req is None:
        raise ApiError(404, "PROMOTION_REQUEST_NOT_FOUND", "Promotion request not found")
    if req.status != "pending":
        raise ApiError(
            409,
            "PROMOTION_REQUEST_NOT_PENDING",
            f"Promotion request is already '{req.status}'",
        )

    problem = _lock_problem_by_id(db, req.problem_id)
    if problem is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    if problem.visibility == "platform_public":
        raise ApiError(409, "PROBLEM_ALREADY_PUBLIC", "Problem is already Platform Public")
    if problem.visibility != "org_only":
        raise ApiError(
            422,
            "PROMOTION_REQUIRES_ORG_ONLY",
            "Only org_only problems can be promoted to Platform Public",
        )
    if problem.status != "published":
        raise ApiError(
            422,
            "PROMOTION_REQUIRES_PUBLISHED",
            "Only published problems can be promoted to Platform Public",
        )

    verify_active_test_bundle_for_publish(db, problem, testcases_dir=testcases_dir)

    if seams.is_problem_in_active_contest(
        db,
        problem.id,
        include_scheduled=True,
        now_utc=now_utc,
    ):
        raise ApiError(
            409,
            "PROBLEM_IN_ACTIVE_CONTEST",
            "Cannot promote problem while referenced by an upcoming or active contest",
        )

    if problem.source_platform is not None and problem.external_id is not None:
        collision_id = db.execute(
            select(Problem.id).where(
                Problem.visibility == "platform_public",
                Problem.source_platform == problem.source_platform,
                Problem.external_id == problem.external_id,
                Problem.id != problem.id,
            )
        ).scalar_one_or_none()
        if collision_id is not None:
            raise ApiError(
                409,
                "PLATFORM_PUBLIC_DUPLICATE",
                "A Platform Public problem with the same source_platform and external_id already exists",
            )

    bundle_bytes = _sum_problem_bundle_bytes(db, problem.id)
    problem.visibility = "platform_public"

    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "PLATFORM_PUBLIC_DUPLICATE",
            "A Platform Public problem with the same source_platform and external_id already exists",
        ) from exc

    if problem.origin_org_id is not None and bundle_bytes > 0:
        lock_organization(db, problem.origin_org_id)
        db.execute(
            update(Organization)
            .where(Organization.id == problem.origin_org_id)
            .values(
                storage_used_bytes=case(
                    (
                        Organization.storage_used_bytes >= bundle_bytes,
                        Organization.storage_used_bytes - bundle_bytes,
                    ),
                    else_=0,
                )
            )
        )

    req.status = "approved"
    req.reviewed_by = ctx.actor_user.id
    req.review_note = payload.review_note
    req.reviewed_at = utc_now()
    audit_event = AuditEvent(
        event_type="promotion_request.approved",
        actor_user_id=ctx.actor_user.id,
        actor_username=ctx.actor_user.username,
        actor_role=ctx.actor_user.role.value,
        target_org_id=req.origin_org_id,
        resource_type="promotion_request",
        resource_id=str(req.id),
        metadata={
            "problem_id": req.problem_id,
            "problem_code": problem.problem_code,
            "bundle_bytes_released": bundle_bytes,
            "review_note": req.review_note,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_promotion_request(db, req.id), bundle_bytes


def reject_promotion_request(
    db: Session,
    *,
    ctx: AuthContext,
    request_id: int,
    payload: ReviewActionRequest,
    audit_recorder: AuditRecorder | None = None,
) -> PromotionRequest:
    stmt = select(PromotionRequest).where(PromotionRequest.id == request_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    req = db.execute(stmt).scalar_one_or_none()
    if req is None:
        raise ApiError(404, "PROMOTION_REQUEST_NOT_FOUND", "Promotion request not found")
    if req.status != "pending":
        raise ApiError(
            409,
            "PROMOTION_REQUEST_NOT_PENDING",
            f"Promotion request is already '{req.status}'",
        )

    problem = db.get(Problem, req.problem_id)
    req.status = "rejected"
    req.reviewed_by = ctx.actor_user.id
    req.review_note = payload.review_note
    req.reviewed_at = utc_now()
    audit_event = AuditEvent(
        event_type="promotion_request.rejected",
        actor_user_id=ctx.actor_user.id,
        actor_username=ctx.actor_user.username,
        actor_role=ctx.actor_user.role.value,
        target_org_id=req.origin_org_id,
        resource_type="promotion_request",
        resource_id=str(req.id),
        metadata={
            "problem_id": req.problem_id,
            "problem_code": problem.problem_code if problem is not None else None,
            "review_note": req.review_note,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_promotion_request(db, req.id)


def create_edit_proposal(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    id_or_code: str,
    payload: EditProposalCreateRequest,
    audit_recorder: AuditRecorder | None = None,
) -> ProblemEditProposal:
    problem = find_problem_by_id_or_code(db, id_or_code)
    if problem is None or problem.origin_org_id != scoped.org_id:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    if problem.visibility != "platform_public":
        raise ApiError(
            422,
            "PROPOSAL_REQUIRES_PLATFORM_PUBLIC",
            "Edit proposals are only used for promoted Platform Public problems",
        )

    try:
        normalized_patch = validate_edit_proposal_patch(
            payload.proposal_type, payload.patch_json
        )
    except GovernanceValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    if payload.proposal_type == "tags":
        _validate_and_resolve_tag_ids(db, normalized_patch["tag_ids"])

    proposal = ProblemEditProposal(
        problem_id=problem.id,
        origin_org_id=scoped.org_id,
        proposed_by=scoped.actor_user.id,
        status="pending",
        proposal_type=payload.proposal_type,
        summary=payload.summary,
        patch_json=normalized_patch,
    )
    db.add(proposal)
    db.flush()
    audit_event = _build_org_audit_event(
        scoped,
        native_event_type="problem_edit_proposal.created",
        resource_type="problem_edit_proposal",
        resource_id=proposal.id,
        action="create_edit_proposal",
        metadata={
            "problem_id": problem.id,
            "problem_code": problem.problem_code,
            "proposal_type": proposal.proposal_type,
            "summary": proposal.summary,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_edit_proposal(db, proposal.id)


def list_edit_proposals(
    db: Session,
    *,
    status: str | None = None,
    problem_id: int | None = None,
    org_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> EditProposalListResponse:
    filters: list[Any] = []
    if status is not None:
        filters.append(ProblemEditProposal.status == status)
    if problem_id is not None:
        filters.append(ProblemEditProposal.problem_id == problem_id)
    if org_id is not None:
        filters.append(ProblemEditProposal.origin_org_id == org_id)

    total = int(
        db.execute(select(func.count(ProblemEditProposal.id)).where(*filters)).scalar_one()
    )
    order_cols = (
        (ProblemEditProposal.created_at.asc(), ProblemEditProposal.id.asc())
        if status == "pending"
        else (ProblemEditProposal.created_at.desc(), ProblemEditProposal.id.desc())
    )
    rows = (
        db.execute(
            select(ProblemEditProposal)
            .where(*filters)
            .options(
                selectinload(ProblemEditProposal.problem).selectinload(Problem.statements),
                selectinload(ProblemEditProposal.origin_org),
                selectinload(ProblemEditProposal.proposer),
                selectinload(ProblemEditProposal.reviewer),
            )
            .order_by(*order_cols)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return EditProposalListResponse(
        items=[edit_proposal_to_response(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def withdraw_edit_proposal(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    proposal_id: int,
    payload: WithdrawActionRequest,
    audit_recorder: AuditRecorder | None = None,
) -> ProblemEditProposal:
    stmt = select(ProblemEditProposal).where(ProblemEditProposal.id == proposal_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    proposal = db.execute(stmt).scalar_one_or_none()
    if proposal is None or proposal.origin_org_id != scoped.org_id:
        raise ApiError(404, "EDIT_PROPOSAL_NOT_FOUND", "Edit proposal not found")
    if proposal.status != "pending":
        raise ApiError(
            409,
            "EDIT_PROPOSAL_NOT_PENDING",
            f"Edit proposal is already '{proposal.status}'",
        )

    problem = db.get(Problem, proposal.problem_id)
    proposal.status = "withdrawn"
    proposal.reviewed_by = scoped.actor_user.id
    proposal.review_note = payload.note
    proposal.reviewed_at = utc_now()
    audit_event = _build_org_audit_event(
        scoped,
        native_event_type="problem_edit_proposal.withdrawn",
        resource_type="problem_edit_proposal",
        resource_id=proposal.id,
        action="withdraw_edit_proposal",
        metadata={
            "problem_id": proposal.problem_id,
            "problem_code": problem.problem_code if problem is not None else None,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_edit_proposal(db, proposal.id)


def _normalize_existing_samples(raw_samples: Any) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for sample in (raw_samples or []):
        if not isinstance(sample, dict):
            continue
        entry: dict[str, Any] = {
            "input": str(sample.get("input", "")),
            "output": str(sample.get("output", "")),
        }
        if sample.get("explanation") is not None:
            entry["explanation"] = str(sample["explanation"])
        samples.append(entry)
    return samples


def _apply_statement_edit_proposal_patch(
    db: Session,
    problem: Problem,
    normalized_patch: dict[str, Any],
    *,
    actor_user_id: int,
) -> list[ProblemStatementPayload]:
    stmt = (
        select(ProblemStatement)
        .where(ProblemStatement.problem_id == problem.id)
        .order_by(ProblemStatement.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    existing_rows = db.execute(stmt).scalars().all()
    existing_by_lang = {row.lang: row for row in existing_rows}

    patched_payloads: list[ProblemStatementPayload] = []
    if "statements" in normalized_patch:
        for raw_stmt in normalized_patch["statements"]:
            parsed = ProblemStatementPayload.model_validate(raw_stmt)
            existing = existing_by_lang.get(parsed.lang)
            if existing is not None and parsed.is_original is None:
                parsed = parsed.model_copy(update={"is_original": bool(existing.is_original)})
            patched_payloads.append(parsed)
    else:
        target_lang = str(normalized_patch["lang"])
        existing = existing_by_lang.get(target_lang)
        if existing is not None:
            samples_raw = (
                [ProblemSamplePayload.model_validate(s) for s in normalized_patch["samples"]]
                if "samples" in normalized_patch
                else _normalize_existing_samples(existing.samples_json)
            )
            patched_payloads.append(
                ProblemStatementPayload.model_validate(
                    {
                        "lang": existing.lang,
                        "title": normalized_patch.get("title", existing.title),
                        "description_md": normalized_patch.get(
                            "description_md", existing.description_md
                        ),
                        "input_format_md": normalized_patch.get(
                            "input_format_md", existing.input_format_md
                        ),
                        "output_format_md": normalized_patch.get(
                            "output_format_md", existing.output_format_md
                        ),
                        "constraints_and_hints_md": normalized_patch.get(
                            "constraints_and_hints_md",
                            existing.constraints_and_hints_md,
                        ),
                        "samples": samples_raw,
                        "is_original": bool(existing.is_original),
                    }
                )
            )
        else:
            if not normalized_patch.get("title"):
                raise ApiError(
                    422,
                    "INVALID_EDIT_PROPOSAL_PATCH",
                    f"Statement patch creating new language '{target_lang}' requires a title",
                )
            patched_payloads.append(
                ProblemStatementPayload.model_validate(
                    {
                        "lang": target_lang,
                        "title": normalized_patch["title"],
                        "description_md": normalized_patch.get("description_md", ""),
                        "input_format_md": normalized_patch.get("input_format_md", ""),
                        "output_format_md": normalized_patch.get("output_format_md", ""),
                        "constraints_and_hints_md": normalized_patch.get(
                            "constraints_and_hints_md", ""
                        ),
                        "samples": normalized_patch.get("samples", []),
                        "is_original": False if existing_rows else True,
                    }
                )
            )

    patched_langs = {item.lang for item in patched_payloads}
    untouched_original_count = sum(
        1 for row in existing_rows if row.lang not in patched_langs and row.is_original
    )
    patched_original_count = sum(1 for item in patched_payloads if item.is_original is True)
    if untouched_original_count + patched_original_count > 1:
        raise ApiError(
            422,
            "INVALID_EDIT_PROPOSAL_PATCH",
            "Merged statements cannot mark multiple languages as is_original",
        )

    had_existing = bool(existing_rows)
    has_any_original = untouched_original_count > 0 or patched_original_count > 0
    original_non_zh_updated = False

    for idx, payload in enumerate(patched_payloads):
        samples_data = _serialize_samples(payload.samples)
        existing = existing_by_lang.get(payload.lang)
        if existing is not None:
            is_orig = (
                bool(payload.is_original)
                if payload.is_original is not None
                else bool(existing.is_original)
            )
            content_changed = (
                existing.title != payload.title
                or existing.description_md != payload.description_md
                or existing.input_format_md != payload.input_format_md
                or existing.output_format_md != payload.output_format_md
                or existing.constraints_and_hints_md != payload.constraints_and_hints_md
                or (existing.samples_json or []) != samples_data
            )
            existing.title = payload.title
            existing.description_md = payload.description_md
            existing.input_format_md = payload.input_format_md
            existing.output_format_md = payload.output_format_md
            existing.constraints_and_hints_md = payload.constraints_and_hints_md
            existing.samples_json = samples_data
            existing.is_original = is_orig
            if is_orig:
                existing.is_stale = False
                if existing.lang.lower() not in ("zh", "zh-cn") and content_changed:
                    original_non_zh_updated = True
            else:
                existing.is_stale = False
                if (
                    content_changed
                    or payload.translation_source is None
                    or payload.translation_source == "manual"
                ):
                    existing.translation_source = "manual"
                    existing.translated_by = actor_user_id
                else:
                    existing.translation_source = payload.translation_source
        else:
            is_orig = (
                bool(payload.is_original)
                if payload.is_original is not None
                else (not has_any_original and idx == 0)
            )
            if is_orig:
                has_any_original = True
                if payload.lang.lower() not in ("zh", "zh-cn"):
                    original_non_zh_updated = True
            translation_source = (
                None
                if is_orig
                else (
                    payload.translation_source
                    if payload.translation_source is not None
                    else ("manual" if had_existing else None)
                )
            )
            translated_by = (
                None
                if is_orig or translation_source is None
                else actor_user_id
            )
            db.add(
                ProblemStatement(
                    problem_id=problem.id,
                    lang=payload.lang,
                    is_original=is_orig,
                    is_stale=False,
                    translation_source=translation_source,
                    translated_by=translated_by,
                    title=payload.title,
                    description_md=payload.description_md,
                    input_format_md=payload.input_format_md,
                    output_format_md=payload.output_format_md,
                    constraints_and_hints_md=payload.constraints_and_hints_md,
                    samples_json=samples_data,
                )
            )

    zh_explicitly_patched = any(
        lang.lower() in ("zh", "zh-cn") for lang in patched_langs
    )
    if original_non_zh_updated and not zh_explicitly_patched:
        for row in existing_rows:
            if not row.is_original and row.lang not in patched_langs:
                row.is_stale = True

    return patched_payloads


def apply_edit_proposal(
    db: Session,
    *,
    ctx: AuthContext,
    proposal_id: int,
    payload: ReviewActionRequest,
    audit_recorder: AuditRecorder | None = None,
) -> ProblemEditProposal:
    stmt = select(ProblemEditProposal).where(ProblemEditProposal.id == proposal_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    proposal = db.execute(stmt).scalar_one_or_none()
    if proposal is None:
        raise ApiError(404, "EDIT_PROPOSAL_NOT_FOUND", "Edit proposal not found")
    if proposal.status != "pending":
        raise ApiError(
            409,
            "EDIT_PROPOSAL_NOT_PENDING",
            f"Edit proposal is already '{proposal.status}'",
        )

    problem = _lock_problem_by_id(db, proposal.problem_id)
    if problem is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    try:
        normalized_patch = validate_edit_proposal_patch(
            cast(EditProposalType, proposal.proposal_type),
            dict(proposal.patch_json or {}),
        )
    except GovernanceValidationError as exc:
        raise ApiError(422, exc.code, exc.detail) from exc

    if proposal.proposal_type == "statement":
        patched_statements = _apply_statement_edit_proposal_patch(
            db,
            problem,
            normalized_patch,
            actor_user_id=ctx.actor_user.id,
        )
        attach_problem_assets(
            db,
            problem=problem,
            actor_user_id=ctx.actor_user.id,
            actor_role=ctx.actor_user.role,
            markdown_texts=_collect_markdown_texts(patched_statements),
        )
    elif proposal.proposal_type == "limits":
        if "time_limit_ms" in normalized_patch and normalized_patch["time_limit_ms"] is not None:
            problem.time_limit_ms = int(normalized_patch["time_limit_ms"])
        if "memory_limit_kb" in normalized_patch and normalized_patch["memory_limit_kb"] is not None:
            problem.memory_limit_kb = int(normalized_patch["memory_limit_kb"])
        if "strict_limits" in normalized_patch and normalized_patch["strict_limits"] is not None:
            problem.strict_limits = bool(normalized_patch["strict_limits"])
        if "difficulty" in normalized_patch and normalized_patch["difficulty"] is not None:
            problem.difficulty = str(normalized_patch["difficulty"])
        if "language_limit_overrides" in normalized_patch:
            raw_overrides = normalized_patch["language_limit_overrides"]
            parsed_overrides = (
                {
                    lang: LanguageLimitOverridePayload.model_validate(cfg)
                    for lang, cfg in raw_overrides.items()
                }
                if isinstance(raw_overrides, dict)
                else None
            )
            problem.language_limit_overrides_json = _serialize_overrides(parsed_overrides)
    elif proposal.proposal_type == "tags":
        resolved_tags = _validate_and_resolve_tag_ids(db, normalized_patch["tag_ids"])
        _replace_problem_tags(db, problem.id, resolved_tags)
    elif proposal.proposal_type == "general":
        if "difficulty" in normalized_patch and normalized_patch["difficulty"] is not None:
            problem.difficulty = str(normalized_patch["difficulty"])
        for field in ("source_url", "source_difficulty", "contest_series", "contest_year"):
            if field in normalized_patch:
                setattr(problem, field, normalized_patch[field])

    proposal.status = "applied"
    proposal.reviewed_by = ctx.actor_user.id
    proposal.review_note = payload.review_note
    proposal.reviewed_at = utc_now()
    audit_event = AuditEvent(
        event_type="problem_edit_proposal.applied",
        actor_user_id=ctx.actor_user.id,
        actor_username=ctx.actor_user.username,
        actor_role=ctx.actor_user.role.value,
        target_org_id=proposal.origin_org_id,
        resource_type="problem_edit_proposal",
        resource_id=str(proposal.id),
        metadata={
            "problem_id": proposal.problem_id,
            "problem_code": problem.problem_code,
            "proposal_type": proposal.proposal_type,
            "summary": proposal.summary,
            "review_note": proposal.review_note,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_edit_proposal(db, proposal.id)


def reject_edit_proposal(
    db: Session,
    *,
    ctx: AuthContext,
    proposal_id: int,
    payload: ReviewActionRequest,
    audit_recorder: AuditRecorder | None = None,
) -> ProblemEditProposal:
    stmt = select(ProblemEditProposal).where(ProblemEditProposal.id == proposal_id)
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    proposal = db.execute(stmt).scalar_one_or_none()
    if proposal is None:
        raise ApiError(404, "EDIT_PROPOSAL_NOT_FOUND", "Edit proposal not found")
    if proposal.status != "pending":
        raise ApiError(
            409,
            "EDIT_PROPOSAL_NOT_PENDING",
            f"Edit proposal is already '{proposal.status}'",
        )

    problem = db.get(Problem, proposal.problem_id)
    proposal.status = "rejected"
    proposal.reviewed_by = ctx.actor_user.id
    proposal.review_note = payload.review_note
    proposal.reviewed_at = utc_now()
    audit_event = AuditEvent(
        event_type="problem_edit_proposal.rejected",
        actor_user_id=ctx.actor_user.id,
        actor_username=ctx.actor_user.username,
        actor_role=ctx.actor_user.role.value,
        target_org_id=proposal.origin_org_id,
        resource_type="problem_edit_proposal",
        resource_id=str(proposal.id),
        metadata={
            "problem_id": proposal.problem_id,
            "problem_code": problem.problem_code if problem is not None else None,
            "proposal_type": proposal.proposal_type,
            "review_note": proposal.review_note,
        },
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_edit_proposal(db, proposal.id)


def list_org_promoted_problems(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    page: int = 1,
    page_size: int = 50,
) -> ProblemListResponse:
    filters = [
        Problem.origin_org_id == scoped.org_id,
        Problem.visibility == "platform_public",
    ]
    total = int(db.execute(select(func.count(Problem.id)).where(*filters)).scalar_one())
    rows = (
        db.execute(
            select(Problem)
            .where(*filters)
            .options(
                selectinload(Problem.statements),
                selectinload(Problem.tag_links).selectinload(ProblemTopicTag.tag),
            )
            .order_by(Problem.updated_at.desc(), Problem.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    statuses_by_problem = get_user_problem_statuses(
        db,
        user_id=scoped.actor_user.id,
        problem_ids=[row.id for row in rows],
    )
    return ProblemListResponse(
        items=[
            problem_to_list_item(
                row,
                user_status=statuses_by_problem.get(row.id, "unattempted"),
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


def demote_problem(
    db: Session,
    *,
    id_or_code: str,
    payload: ProblemDemoteRequest,
    ctx: AuthContext | None = None,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[Problem, int]:
    found = find_problem_by_id_or_code(db, id_or_code)
    if found is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    problem = _lock_problem_by_id(db, found.id)
    if problem is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    if problem.visibility != "platform_public":
        raise ApiError(
            409,
            "PROBLEM_NOT_PLATFORM_PUBLIC",
            "Only Platform Public problems can be demoted to org_only",
        )

    if problem.origin_org_id is not None:
        if payload.target_org_id is not None and payload.target_org_id != problem.origin_org_id:
            raise ApiError(
                422,
                "INVALID_TARGET_ORG",
                "Problem can only be demoted back to its original organization",
            )
        target_org_id = problem.origin_org_id
    elif payload.target_org_id is not None:
        target_org_id = payload.target_org_id
    else:
        raise ApiError(
            422,
            "ORIGIN_ORG_REQUIRED",
            "Platform-authored problem requires target_org_id to demote to org_only",
        )

    target_org = lock_organization(db, target_org_id)
    if target_org is None:
        raise ApiError(404, "NOT_FOUND", "Target organization not found")

    if seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc):
        raise ApiError(
            409,
            "PROBLEM_IN_ACTIVE_CONTEST",
            "Cannot demote problem while referenced by an active contest",
        )

    if has_cross_org_problem_references(db, problem.id, target_org_id):
        raise ApiError(
            409,
            "CROSS_ORG_REFERENCES_EXIST",
            "Cannot demote problem to org_only because other organizations hold historical references; archive it instead",
        )

    if problem.source_platform is not None and problem.external_id is not None:
        collision_id = db.execute(
            select(Problem.id).where(
                Problem.origin_org_id == target_org_id,
                Problem.visibility != "platform_public",
                Problem.source_platform == problem.source_platform,
                Problem.external_id == problem.external_id,
                Problem.id != problem.id,
            )
        ).scalar_one_or_none()
        if collision_id is not None:
            raise ApiError(
                409,
                "PROBLEM_DUPLICATE_EXTERNAL_ID",
                "Target organization already owns a problem with the same source_platform and external_id",
            )

    bundle_bytes = _sum_problem_bundle_bytes(db, problem.id)
    problem.visibility = "org_only"
    problem.origin_org_id = target_org_id

    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "PROBLEM_DUPLICATE_EXTERNAL_ID",
            "Target organization already owns a problem with the same source_platform and external_id",
        ) from exc

    if bundle_bytes > 0:
        db.execute(
            update(Organization)
            .where(Organization.id == target_org_id)
            .values(storage_used_bytes=Organization.storage_used_bytes + bundle_bytes)
        )

    audit_event: AuditEvent | None = None
    if ctx is not None:
        audit_event = AuditEvent(
            event_type="problem.demoted",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=problem.origin_org_id,
            resource_type="problem",
            resource_id=problem.problem_code,
            metadata={
                "previous_visibility": "platform_public",
                "visibility": problem.visibility,
                "bundle_bytes_restored": bundle_bytes,
                "reason": payload.reason,
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)

    db.commit()
    if audit_event is not None and audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_problem_fresh(db, problem), bundle_bytes


@dataclass(frozen=True)
class _RejudgeSubmissionSnapshot:
    submission_id: int
    user_id: int
    org_id: int | None
    new_job_id: str
    judge_job_id: str
    bundle_id: str
    bundle_version: int
    status: str
    verdict: str | None
    time_ms: int | None
    memory_kb: int | None
    raw_score: int | None
    max_score: int | None
    passed_cases: int
    total_cases: int
    is_terminal: bool
    finished_at: dt.datetime | None


def _restore_rejudge_enqueue_failure(
    db: Session,
    *,
    problem_id: int,
    snapshot: _RejudgeSubmissionSnapshot,
) -> None:
    try:
        db.rollback()
        db.expire_all()
        _lock_problem_by_id(db, problem_id)
        stmt = (
            select(Submission)
            .where(Submission.id == snapshot.submission_id)
            .execution_options(populate_existing=True)
        )
        if is_mysql_session(db):
            stmt = stmt.with_for_update()
        sub = db.execute(stmt).scalar_one_or_none()
        if (
            sub is None
            or sub.is_terminal
            or sub.judge_job_id != snapshot.new_job_id
            or sub.status != "pending"
        ):
            db.rollback()
            return
        sub.judge_job_id = snapshot.judge_job_id
        sub.bundle_id = snapshot.bundle_id
        sub.bundle_version = snapshot.bundle_version
        sub.status = snapshot.status
        sub.verdict = snapshot.verdict
        sub.time_ms = snapshot.time_ms
        sub.memory_kb = snapshot.memory_kb
        sub.raw_score = snapshot.raw_score
        sub.max_score = snapshot.max_score
        sub.passed_cases = snapshot.passed_cases
        sub.total_cases = snapshot.total_cases
        sub.is_terminal = snapshot.is_terminal
        sub.finished_at = snapshot.finished_at
        db.commit()
    except Exception:
        db.rollback()
        logger.exception(
            "failed to restore rejudge submission state after enqueue error",
            extra={"submission_id": snapshot.submission_id, "problem_id": problem_id},
        )
        return

    try:
        if is_mysql_session(db):
            db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
        recompute_problem_and_user_status(
            db,
            problem_id=problem_id,
            user_ids=[snapshot.user_id],
            fallback_org_by_user={snapshot.user_id: snapshot.org_id},
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.warning(
            "failed to recompute problem counters after restoring rejudge submission",
            extra={"submission_id": snapshot.submission_id, "problem_id": problem_id},
        )


def rejudge_practice_submissions(
    db: Session,
    *,
    id_or_code: str,
    payload: PracticeRejudgeRequest,
    redis_cache: Redis,
    redis_mq: Redis,
    settings: Settings,
) -> PracticeRejudgeResponse:
    found = find_problem_by_id_or_code(db, id_or_code)
    if found is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    problem = _lock_problem_by_id(db, found.id)
    if problem is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    bundle = verify_active_test_bundle_for_publish(
        db,
        problem,
        testcases_dir=settings.testcases_dir,
    )

    filters: list[Any] = [
        Submission.problem_id == problem.id,
        Submission.context_type == "practice",
        Submission.is_terminal.is_(True),
    ]
    if payload.submission_ids is not None:
        filters.append(Submission.id.in_(payload.submission_ids))
    if payload.only_outdated_bundle:
        filters.append(
            or_(
                Submission.bundle_id != bundle.bundle_id,
                Submission.bundle_version != bundle.version,
            )
        )

    sub_stmt = (
        select(Submission)
        .where(*filters)
        .options(selectinload(Submission.detail))
        .order_by(Submission.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        sub_stmt = sub_stmt.with_for_update()
    submissions = db.execute(sub_stmt).scalars().all()

    jobs_to_enqueue: list[tuple[_RejudgeSubmissionSnapshot, dict[str, Any]]] = []
    affected_user_ids: list[int] = []
    org_by_user: dict[int, int | None] = {}

    for sub in submissions:
        detail = sub.detail
        if detail is None:
            continue
        new_job_id = generate_rejudge_job_id()
        snapshot = _RejudgeSubmissionSnapshot(
            submission_id=sub.id,
            user_id=sub.user_id,
            org_id=sub.org_id,
            new_job_id=new_job_id,
            judge_job_id=sub.judge_job_id,
            bundle_id=sub.bundle_id,
            bundle_version=sub.bundle_version,
            status=sub.status,
            verdict=sub.verdict,
            time_ms=sub.time_ms,
            memory_kb=sub.memory_kb,
            raw_score=sub.raw_score,
            max_score=sub.max_score,
            passed_cases=sub.passed_cases,
            total_cases=sub.total_cases,
            is_terminal=bool(sub.is_terminal),
            finished_at=sub.finished_at,
        )
        limits = compute_effective_limits(
            time_limit_ms=problem.time_limit_ms,
            memory_limit_kb=problem.memory_limit_kb,
            language=sub.language,
            strict_limits=bool(problem.strict_limits),
            language_limit_overrides=problem.language_limit_overrides_json,
        )
        sub.judge_job_id = new_job_id
        sub.bundle_id = bundle.bundle_id
        sub.bundle_version = bundle.version
        sub.status = "pending"
        sub.verdict = None
        sub.time_ms = None
        sub.memory_kb = None
        sub.raw_score = None
        sub.max_score = None
        sub.passed_cases = 0
        sub.total_cases = bundle.testcase_count
        sub.is_terminal = False
        sub.finished_at = None

        envelope = build_submission_job_envelope(
            job_id=new_job_id,
            language=sub.language,
            source_code=detail.source_code,
            time_limit_ms=limits.time_limit_ms,
            memory_limit_kb=limits.memory_limit_kb,
            bundle_id=bundle.bundle_id,
            bundle_version=bundle.version,
            priority="low",
            reply_to=settings.judge_result_stream,
        )
        jobs_to_enqueue.append((snapshot, envelope))
        affected_user_ids.append(sub.user_id)
        org_by_user[sub.user_id] = sub.org_id

    rejudge_problem_id = int(problem.id)
    rejudge_problem_code = str(problem.problem_code)
    bundle_id_str = str(bundle.bundle_id)
    bundle_version_int = int(bundle.version)
    if jobs_to_enqueue:
        db.commit()
    else:
        db.rollback()

    queued_ids: list[int] = []
    failed_count = 0
    for snapshot, envelope in jobs_to_enqueue:
        try:
            enqueue_judge_job(redis_mq, STREAM_JOBS_LOW, envelope)
        except Exception:
            failed_count += 1
            logger.exception(
                "failed to enqueue practice rejudge job",
                extra={"submission_id": snapshot.submission_id, "problem_id": rejudge_problem_id},
            )
            _restore_rejudge_enqueue_failure(
                db,
                problem_id=rejudge_problem_id,
                snapshot=snapshot,
            )
            continue

        queued_ids.append(snapshot.submission_id)
        try:
            queued_sub = db.execute(
                select(Submission)
                .where(
                    Submission.id == snapshot.submission_id,
                    Submission.is_terminal.is_(False),
                    Submission.status == "pending",
                    Submission.judge_job_id == snapshot.new_job_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if queued_sub is not None:
                queued_detail = db.get(SubmissionDetail, queued_sub.id)
                if queued_detail is not None:
                    queued_detail.compile_output = None
                    queued_detail.case_results_json = None
                    queued_detail.error_message = None
            db.commit()
        except Exception:
            db.rollback()
            logger.warning(
                "failed to clear stale rejudge detail fields after enqueue",
                extra={"submission_id": snapshot.submission_id, "problem_id": rejudge_problem_id},
            )

    if queued_ids:
        try:
            if is_mysql_session(db):
                db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            recompute_problem_and_user_status(
                db,
                problem_id=rejudge_problem_id,
                user_ids=affected_user_ids,
                fallback_org_by_user=org_by_user,
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.warning(
                "failed to recompute problem counters after enqueuing practice rejudge",
                extra={"problem_id": rejudge_problem_id, "queued_count": len(queued_ids)},
            )

    for uid in dict.fromkeys(affected_user_ids):
        try:
            invalidate_profile_analytics_cache(redis_cache, uid)
        except Exception:
            logger.warning(
                "failed to invalidate profile analytics cache during practice rejudge",
                extra={"user_id": uid, "problem_id": rejudge_problem_id},
            )

    return PracticeRejudgeResponse(
        problem_id=rejudge_problem_id,
        problem_code=rejudge_problem_code,
        bundle_id=bundle_id_str,
        bundle_version=bundle_version_int,
        queued_count=len(queued_ids),
        failed_count=failed_count,
        submission_ids=queued_ids,
    )


def create_data_issue_report(
    db: Session,
    *,
    ctx: AuthContext,
    id_or_code: str,
    payload: DataIssueReportCreateRequest,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[DataIssueReport, bool, int]:
    visible_problem = get_visible_problem_or_404(db, ctx, id_or_code)
    submission = get_visible_submission_or_404(
        db, ctx, payload.submission_id, include_detail=False
    )
    if submission.user_id != ctx.actor_user.id:
        raise ApiError(
            403,
            "SUBMISSION_OWNERSHIP_REQUIRED",
            "Data issue reports must reference one of your own submissions",
        )
    if submission.problem_id != visible_problem.id:
        raise ApiError(
            422,
            "SUBMISSION_PROBLEM_MISMATCH",
            "Submission does not belong to the specified problem",
        )

    is_mysql = is_mysql_session(db)
    problem = _lock_problem_by_id(db, visible_problem.id)
    if problem is None:
        raise ApiError(404, "PROBLEM_NOT_FOUND", "Problem not found")

    if problem.active_test_bundle_id is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "Problem has no active test bundle to report against",
        )
    active_bundle_stmt = (
        select(TestBundle)
        .where(TestBundle.id == problem.active_test_bundle_id)
        .execution_options(populate_existing=True)
    )
    if is_mysql:
        active_bundle_stmt = active_bundle_stmt.with_for_update(read=True)
    active_bundle = db.execute(active_bundle_stmt).scalar_one_or_none()
    if active_bundle is None:
        raise ApiError(
            422,
            "TEST_BUNDLE_REQUIRED",
            "Problem has no active test bundle to report against",
        )

    matched_sub_bundle_stmt = select(TestBundle.id).where(
        TestBundle.problem_id == problem.id,
        TestBundle.bundle_id == submission.bundle_id,
        TestBundle.version == submission.bundle_version,
    )
    if is_mysql:
        matched_sub_bundle_stmt = matched_sub_bundle_stmt.with_for_update(read=True)
    matched_sub_bundle = db.execute(matched_sub_bundle_stmt).scalar_one_or_none()
    resolved_bundle_id = (
        int(matched_sub_bundle)
        if matched_sub_bundle is not None
        else active_bundle.id
    )

    report = DataIssueReport(
        problem_id=problem.id,
        test_bundle_id=resolved_bundle_id,
        submission_id=submission.id,
        reporter_user_id=ctx.actor_user.id,
        reporter_org_id=ctx.actor_user.org_id,
        reason_category=payload.reason_category,
        description=payload.description,
        status="open",
    )
    db.add(report)
    db.flush()

    open_reports_stmt = (
        select(DataIssueReport.reporter_user_id)
        .join(User, User.id == DataIssueReport.reporter_user_id)
        .where(
            DataIssueReport.problem_id == problem.id,
            DataIssueReport.test_bundle_id == active_bundle.id,
            DataIssueReport.status == "open",
            User.role == Role.STUDENT.value,
        )
    )
    if is_mysql:
        open_reports_stmt = open_reports_stmt.with_for_update(read=True)
    open_student_reporter_ids = db.execute(open_reports_stmt).scalars().all()
    distinct_student_count = len(set(open_student_reporter_ids))

    auto_downgraded = False
    audit_event: AuditEvent | None = None
    if should_auto_downgrade_problem(
        problem_status=problem.status,
        bundle_provenance=active_bundle.provenance,
        bundle_verified_by=active_bundle.verified_by,
        in_active_contest=seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc),
        distinct_open_student_reporters=distinct_student_count,
    ):
        now = utc_now()
        problem.status = "draft"
        db.execute(
            update(DataIssueReport)
            .where(
                DataIssueReport.problem_id == problem.id,
                DataIssueReport.test_bundle_id == active_bundle.id,
                DataIssueReport.status == "open",
            )
            .values(
                status="downgraded",
                resolved_at=now,
                resolution_note=_AUTO_DOWNGRADE_NOTE,
            )
        )
        auto_downgraded = True
        audit_event = AuditEvent(
            event_type="problem.auto_downgraded_data_issue",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=problem.origin_org_id,
            resource_type="problem",
            resource_id=problem.problem_code,
            metadata={
                "problem_id": problem.id,
                "test_bundle_id": report.test_bundle_id,
                "triggering_report_id": report.id,
                "distinct_student_reporters": distinct_student_count,
                "previous_status": "published",
                "status": "draft",
            },
        )
        stage_audit_event(db, audit_event, audit_recorder=audit_recorder)

    db.commit()
    if audit_event is not None and audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_data_issue_report(db, report.id), auto_downgraded, distinct_student_count


def list_data_issue_reports(
    db: Session,
    *,
    scope_mode: DataIssueScopeMode,
    ctx: AuthContext,
    scoped_org_id: int | None = None,
    status: str | None = None,
    problem_id: int | None = None,
    org_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> DataIssueReportListResponse:
    filters: list[Any] = []
    if status is not None:
        filters.append(DataIssueReport.status == status)
    if problem_id is not None:
        filters.append(DataIssueReport.problem_id == problem_id)

    if scope_mode == "admin":
        if org_id is not None:
            filters.append(Problem.origin_org_id == org_id)
    elif scope_mode == "org":
        assert scoped_org_id is not None
        filters.append(Problem.origin_org_id == scoped_org_id)
        filters.append(Problem.visibility != "platform_public")
    elif scope_mode == "teach":
        assert scoped_org_id is not None
        filters.append(Problem.origin_org_id == scoped_org_id)
        filters.append(Problem.visibility != "platform_public")
        if ctx.actor_user.role == Role.TEACHER:
            filters.append(
                or_(
                    Problem.visibility == "org_only",
                    and_(
                        Problem.visibility == "private",
                        Problem.created_by == ctx.actor_user.id,
                    ),
                )
            )
    else:
        raise ValueError(f"Unsupported scope_mode: {scope_mode!r}")

    total = int(
        db.execute(
            select(func.count(DataIssueReport.id))
            .join(Problem, Problem.id == DataIssueReport.problem_id)
            .where(*filters)
        ).scalar_one()
    )
    rows = (
        db.execute(
            select(DataIssueReport)
            .join(Problem, Problem.id == DataIssueReport.problem_id)
            .where(*filters)
            .options(
                selectinload(DataIssueReport.problem).selectinload(Problem.statements),
                selectinload(DataIssueReport.test_bundle),
                selectinload(DataIssueReport.reporter),
                selectinload(DataIssueReport.resolver),
            )
            .order_by(DataIssueReport.created_at.desc(), DataIssueReport.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return DataIssueReportListResponse(
        items=[data_issue_report_to_response(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def triage_data_issue_report(
    db: Session,
    *,
    scope_mode: DataIssueScopeMode,
    ctx: AuthContext,
    scoped_org_id: int | None,
    report_id: int,
    action: DataIssueTriageAction,
    payload: DataIssueResolutionRequest,
    scoped: OrgScopedAuthContext | None = None,
    audit_recorder: AuditRecorder | None = None,
    now_utc: dt.datetime | None = None,
) -> tuple[DataIssueReport, str]:
    target_problem_id = db.execute(
        select(DataIssueReport.problem_id).where(DataIssueReport.id == report_id)
    ).scalar_one_or_none()
    if target_problem_id is None:
        raise ApiError(404, "DATA_ISSUE_REPORT_NOT_FOUND", "Data issue report not found")

    problem = _lock_problem_by_id(db, int(target_problem_id))
    if problem is None:
        raise ApiError(404, "DATA_ISSUE_REPORT_NOT_FOUND", "Data issue report not found")

    rep_stmt = select(DataIssueReport).where(DataIssueReport.id == report_id)
    if is_mysql_session(db):
        rep_stmt = rep_stmt.with_for_update()
    report = db.execute(rep_stmt).scalar_one_or_none()
    if report is None:
        raise ApiError(404, "DATA_ISSUE_REPORT_NOT_FOUND", "Data issue report not found")

    if scope_mode in ("org", "teach"):
        assert scoped_org_id is not None
        if problem.origin_org_id != scoped_org_id:
            raise ApiError(404, "DATA_ISSUE_REPORT_NOT_FOUND", "Data issue report not found")
        if problem.visibility == "platform_public":
            raise ApiError(
                403,
                "FORBIDDEN",
                "Only Super Admin may triage data issue reports on Platform Public problems",
            )
        if (
            scope_mode == "teach"
            and ctx.actor_user.role == Role.TEACHER
            and problem.visibility == "private"
            and problem.created_by != ctx.actor_user.id
        ):
            raise ApiError(404, "DATA_ISSUE_REPORT_NOT_FOUND", "Data issue report not found")

    if report.status != "open":
        raise ApiError(
            409,
            "DATA_ISSUE_REPORT_NOT_OPEN",
            f"Data issue report is already '{report.status}'",
        )

    previous_problem_status = problem.status
    if action == "downgrade":
        if seams.is_problem_in_active_contest(db, problem.id, now_utc=now_utc):
            raise ApiError(
                409,
                "PROBLEM_IN_ACTIVE_CONTEST",
                "Cannot downgrade problem to draft while referenced by an active contest",
            )
        problem.status = "draft"
        report.status = "downgraded"
    elif action == "resolve":
        report.status = "resolved"
    elif action == "dismiss":
        report.status = "dismissed"
    else:
        raise ValueError(f"Unsupported action: {action!r}")

    report.resolved_by = ctx.actor_user.id
    report.resolution_note = payload.resolution_note
    report.resolved_at = utc_now()

    event_map: dict[DataIssueTriageAction, str] = {
        "downgrade": "data_issue_report.downgraded",
        "resolve": "data_issue_report.resolved",
        "dismiss": "data_issue_report.dismissed",
    }
    metadata: dict[str, Any] = {
        "problem_id": report.problem_id,
        "problem_code": problem.problem_code,
        "test_bundle_id": report.test_bundle_id,
        "report_status": report.status,
        "resolution_note": report.resolution_note,
    }
    if action == "downgrade":
        metadata["previous_problem_status"] = previous_problem_status
        metadata["problem_status"] = problem.status

    if scoped is not None:
        audit_event = _build_org_audit_event(
            scoped,
            native_event_type=event_map[action],
            resource_type="data_issue_report",
            resource_id=report.id,
            action=f"{action}_data_issue_report",
            metadata=metadata,
        )
    else:
        audit_event = AuditEvent(
            event_type=event_map[action],
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=problem.origin_org_id,
            resource_type="data_issue_report",
            resource_id=str(report.id),
            metadata=metadata,
        )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)
    return _reload_data_issue_report(db, report.id), previous_problem_status


def data_issue_report_to_create_response(
    report: DataIssueReport,
    *,
    auto_downgraded: bool,
    distinct_open_student_reporters: int,
) -> DataIssueReportCreateResponse:
    base = data_issue_report_to_response(report)
    return DataIssueReportCreateResponse(
        **base.model_dump(),
        auto_downgraded=auto_downgraded,
        distinct_open_student_reporters=distinct_open_student_reporters,
    )
