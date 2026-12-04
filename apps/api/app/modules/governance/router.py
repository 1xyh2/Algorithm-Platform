from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.config import Settings
from app.core.db import get_db
from app.core.redis_clients import RedisClients
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    get_auth_context,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.governance.schemas import (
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
from app.modules.governance.service import (
    DataIssueScopeMode,
    DataIssueTriageAction,
    apply_edit_proposal,
    approve_promotion_request,
    create_data_issue_report,
    create_edit_proposal,
    create_promotion_request,
    data_issue_report_to_create_response,
    data_issue_report_to_response,
    demote_problem,
    edit_proposal_to_response,
    list_data_issue_reports,
    list_edit_proposals,
    list_org_promoted_problems,
    list_promotion_requests,
    promotion_request_to_response,
    rejudge_practice_submissions,
    reject_edit_proposal,
    reject_promotion_request,
    triage_data_issue_report,
    withdraw_edit_proposal,
    withdraw_promotion_request,
)
from app.modules.problems.schemas import ProblemDetailResponse, ProblemListResponse
from app.modules.problems.service import problem_to_detail

router = APIRouter(tags=["governance"])


@router.post(
    "/api/v1/teach/problems/{id_or_code}/promotion-requests",
    response_model=PromotionRequestResponse,
    status_code=201,
)
def submit_teach_promotion_request(
    id_or_code: str,
    request: Request,
    payload: PromotionRequestCreateRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> PromotionRequestResponse:
    settings: Settings = request.app.state.settings
    req = create_promotion_request(
        db,
        scoped=scoped,
        id_or_code=id_or_code,
        payload=payload or PromotionRequestCreateRequest(),
        testcases_dir=settings.testcases_dir,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )
    return promotion_request_to_response(req)


@router.get(
    "/api/v1/teach/promotion-requests",
    response_model=PromotionRequestListResponse,
)
def get_teach_promotion_requests(
    status: PromotionRequestStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> PromotionRequestListResponse:
    return list_promotion_requests(
        db,
        status=status,
        org_id=scoped.org_id,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/api/v1/org/promotion-requests",
    response_model=PromotionRequestListResponse,
)
def get_org_promotion_requests(
    status: PromotionRequestStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> PromotionRequestListResponse:
    return list_promotion_requests(
        db,
        status=status,
        org_id=scoped.org_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/org/promotion-requests/{request_id}/withdraw",
    response_model=PromotionRequestResponse,
)
def withdraw_org_promotion_request(
    request_id: int,
    payload: WithdrawActionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> PromotionRequestResponse:
    req = withdraw_promotion_request(
        db,
        scoped=scoped,
        request_id=request_id,
        payload=payload or WithdrawActionRequest(),
        audit_recorder=audit_recorder,
    )
    return promotion_request_to_response(req)


@router.get(
    "/api/v1/admin/promotion-requests",
    response_model=PromotionRequestListResponse,
)
def get_admin_promotion_requests(
    status: PromotionRequestStatus | None = Query(default=None),
    org_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> PromotionRequestListResponse:
    return list_promotion_requests(
        db,
        status=status,
        org_id=org_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/admin/promotion-requests/{request_id}/approve",
    response_model=PromotionRequestResponse,
)
def approve_admin_promotion_request(
    request_id: int,
    request: Request,
    payload: ReviewActionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> PromotionRequestResponse:
    settings: Settings = request.app.state.settings
    req, _bundle_bytes = approve_promotion_request(
        db,
        ctx=ctx,
        request_id=request_id,
        payload=payload or ReviewActionRequest(),
        testcases_dir=settings.testcases_dir,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )
    return promotion_request_to_response(req)


@router.post(
    "/api/v1/admin/promotion-requests/{request_id}/reject",
    response_model=PromotionRequestResponse,
)
def reject_admin_promotion_request(
    request_id: int,
    payload: ReviewActionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> PromotionRequestResponse:
    req = reject_promotion_request(
        db,
        ctx=ctx,
        request_id=request_id,
        payload=payload or ReviewActionRequest(),
        audit_recorder=audit_recorder,
    )
    return promotion_request_to_response(req)


@router.get(
    "/api/v1/teach/promoted-problems",
    response_model=ProblemListResponse,
)
def get_teach_promoted_problems(
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=50, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ProblemListResponse:
    return list_org_promoted_problems(
        db,
        scoped=scoped,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/teach/problems/{id_or_code}/edit-proposals",
    response_model=EditProposalResponse,
    status_code=201,
)
def submit_teach_edit_proposal(
    id_or_code: str,
    payload: EditProposalCreateRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> EditProposalResponse:
    proposal = create_edit_proposal(
        db,
        scoped=scoped,
        id_or_code=id_or_code,
        payload=payload,
        audit_recorder=audit_recorder,
    )
    return edit_proposal_to_response(proposal)


@router.get(
    "/api/v1/teach/edit-proposals",
    response_model=EditProposalListResponse,
)
def get_teach_edit_proposals(
    status: EditProposalStatus | None = Query(default=None),
    problem_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> EditProposalListResponse:
    return list_edit_proposals(
        db,
        status=status,
        problem_id=problem_id,
        org_id=scoped.org_id,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/api/v1/org/edit-proposals",
    response_model=EditProposalListResponse,
)
def get_org_edit_proposals(
    status: EditProposalStatus | None = Query(default=None),
    problem_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> EditProposalListResponse:
    return list_edit_proposals(
        db,
        status=status,
        problem_id=problem_id,
        org_id=scoped.org_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/org/edit-proposals/{proposal_id}/withdraw",
    response_model=EditProposalResponse,
)
def withdraw_org_edit_proposal(
    proposal_id: int,
    payload: WithdrawActionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> EditProposalResponse:
    proposal = withdraw_edit_proposal(
        db,
        scoped=scoped,
        proposal_id=proposal_id,
        payload=payload or WithdrawActionRequest(),
        audit_recorder=audit_recorder,
    )
    return edit_proposal_to_response(proposal)


@router.get(
    "/api/v1/admin/edit-proposals",
    response_model=EditProposalListResponse,
)
def get_admin_edit_proposals(
    status: EditProposalStatus | None = Query(default=None),
    problem_id: int | None = Query(default=None, ge=1),
    org_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    _ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> EditProposalListResponse:
    return list_edit_proposals(
        db,
        status=status,
        problem_id=problem_id,
        org_id=org_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/admin/edit-proposals/{proposal_id}/apply",
    response_model=EditProposalResponse,
)
def apply_admin_edit_proposal(
    proposal_id: int,
    payload: ReviewActionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> EditProposalResponse:
    proposal = apply_edit_proposal(
        db,
        ctx=ctx,
        proposal_id=proposal_id,
        payload=payload or ReviewActionRequest(),
        audit_recorder=audit_recorder,
    )
    return edit_proposal_to_response(proposal)


@router.post(
    "/api/v1/admin/edit-proposals/{proposal_id}/reject",
    response_model=EditProposalResponse,
)
def reject_admin_edit_proposal(
    proposal_id: int,
    payload: ReviewActionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> EditProposalResponse:
    proposal = reject_edit_proposal(
        db,
        ctx=ctx,
        proposal_id=proposal_id,
        payload=payload or ReviewActionRequest(),
        audit_recorder=audit_recorder,
    )
    return edit_proposal_to_response(proposal)


@router.post(
    "/api/v1/admin/problems/{id_or_code}/demote",
    response_model=ProblemDetailResponse,
)
def demote_admin_problem(
    id_or_code: str,
    payload: ProblemDemoteRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> ProblemDetailResponse:
    req_payload = payload or ProblemDemoteRequest()
    updated, _bundle_bytes = demote_problem(
        db,
        id_or_code=id_or_code,
        payload=req_payload,
        ctx=ctx,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )
    return problem_to_detail(updated)


@router.post(
    "/api/v1/admin/problems/{id_or_code}/rejudge-practice",
    response_model=PracticeRejudgeResponse,
    status_code=202,
)
def trigger_admin_practice_rejudge(
    id_or_code: str,
    request: Request,
    payload: PracticeRejudgeRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> PracticeRejudgeResponse:
    settings: Settings = request.app.state.settings
    redis_clients: RedisClients = request.app.state.redis_clients
    result = rejudge_practice_submissions(
        db,
        id_or_code=id_or_code,
        payload=payload or PracticeRejudgeRequest(),
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        settings=settings,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="problem.rejudge_practice",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=None,
            resource_type="problem",
            resource_id=result.problem_code,
            metadata={
                "problem_id": result.problem_id,
                "bundle_id": result.bundle_id,
                "bundle_version": result.bundle_version,
                "queued_count": result.queued_count,
                "failed_count": result.failed_count,
                "submission_ids": result.submission_ids[:50],
            },
        )
    )
    return result


@router.post(
    "/api/v1/problems/{id_or_code}/data-issue-reports",
    response_model=DataIssueReportCreateResponse,
    status_code=201,
)
def submit_data_issue_report(
    id_or_code: str,
    payload: DataIssueReportCreateRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> DataIssueReportCreateResponse:
    report, auto_downgraded, distinct_students = create_data_issue_report(
        db,
        ctx=ctx,
        id_or_code=id_or_code,
        payload=payload,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )
    return data_issue_report_to_create_response(
        report,
        auto_downgraded=auto_downgraded,
        distinct_open_student_reporters=distinct_students,
    )


def _handle_triage(
    db: Session,
    audit_recorder: AuditRecorder,
    *,
    scope_mode: DataIssueScopeMode,
    ctx: AuthContext,
    scoped: OrgScopedAuthContext | None,
    report_id: int,
    action: DataIssueTriageAction,
    payload: DataIssueResolutionRequest | None,
    now_utc: dt.datetime | None = None,
) -> DataIssueReportResponse:
    report, _previous_problem_status = triage_data_issue_report(
        db,
        scope_mode=scope_mode,
        ctx=ctx,
        scoped_org_id=scoped.org_id if scoped is not None else None,
        report_id=report_id,
        action=action,
        payload=payload or DataIssueResolutionRequest(),
        scoped=scoped,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )
    return data_issue_report_to_response(report)


@router.get(
    "/api/v1/admin/data-issue-reports",
    response_model=DataIssueReportListResponse,
)
def get_admin_data_issue_reports(
    status: DataIssueReportStatus | None = Query(default=None),
    problem_id: int | None = Query(default=None, ge=1),
    org_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> DataIssueReportListResponse:
    return list_data_issue_reports(
        db,
        scope_mode="admin",
        ctx=ctx,
        status=status,
        problem_id=problem_id,
        org_id=org_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/admin/data-issue-reports/{report_id}/downgrade",
    response_model=DataIssueReportResponse,
)
def downgrade_admin_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="admin",
        ctx=ctx,
        scoped=None,
        report_id=report_id,
        action="downgrade",
        payload=payload,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/admin/data-issue-reports/{report_id}/resolve",
    response_model=DataIssueReportResponse,
)
def resolve_admin_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="admin",
        ctx=ctx,
        scoped=None,
        report_id=report_id,
        action="resolve",
        payload=payload,
    )


@router.post(
    "/api/v1/admin/data-issue-reports/{report_id}/dismiss",
    response_model=DataIssueReportResponse,
)
def dismiss_admin_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="admin",
        ctx=ctx,
        scoped=None,
        report_id=report_id,
        action="dismiss",
        payload=payload,
    )


@router.get(
    "/api/v1/org/data-issue-reports",
    response_model=DataIssueReportListResponse,
)
def get_org_data_issue_reports(
    status: DataIssueReportStatus | None = Query(default=None),
    problem_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
) -> DataIssueReportListResponse:
    return list_data_issue_reports(
        db,
        scope_mode="org",
        ctx=scoped.auth,
        scoped_org_id=scoped.org_id,
        status=status,
        problem_id=problem_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/org/data-issue-reports/{report_id}/downgrade",
    response_model=DataIssueReportResponse,
)
def downgrade_org_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="org",
        ctx=scoped.auth,
        scoped=scoped,
        report_id=report_id,
        action="downgrade",
        payload=payload,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/org/data-issue-reports/{report_id}/resolve",
    response_model=DataIssueReportResponse,
)
def resolve_org_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="org",
        ctx=scoped.auth,
        scoped=scoped,
        report_id=report_id,
        action="resolve",
        payload=payload,
    )


@router.post(
    "/api/v1/org/data-issue-reports/{report_id}/dismiss",
    response_model=DataIssueReportResponse,
)
def dismiss_org_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.ORG_ADMIN)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="org",
        ctx=scoped.auth,
        scoped=scoped,
        report_id=report_id,
        action="dismiss",
        payload=payload,
    )


@router.get(
    "/api/v1/teach/data-issue-reports",
    response_model=DataIssueReportListResponse,
)
def get_teach_data_issue_reports(
    status: DataIssueReportStatus | None = Query(default=None),
    problem_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=20, ge=1, le=100),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> DataIssueReportListResponse:
    return list_data_issue_reports(
        db,
        scope_mode="teach",
        ctx=scoped.auth,
        scoped_org_id=scoped.org_id,
        status=status,
        problem_id=problem_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/v1/teach/data-issue-reports/{report_id}/downgrade",
    response_model=DataIssueReportResponse,
)
def downgrade_teach_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    now_utc: dt.datetime = Depends(get_now),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="teach",
        ctx=scoped.auth,
        scoped=scoped,
        report_id=report_id,
        action="downgrade",
        payload=payload,
        now_utc=now_utc,
    )


@router.post(
    "/api/v1/teach/data-issue-reports/{report_id}/resolve",
    response_model=DataIssueReportResponse,
)
def resolve_teach_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="teach",
        ctx=scoped.auth,
        scoped=scoped,
        report_id=report_id,
        action="resolve",
        payload=payload,
    )


@router.post(
    "/api/v1/teach/data-issue-reports/{report_id}/dismiss",
    response_model=DataIssueReportResponse,
)
def dismiss_teach_data_issue_report(
    report_id: int,
    payload: DataIssueResolutionRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> DataIssueReportResponse:
    return _handle_triage(
        db,
        audit_recorder,
        scope_mode="teach",
        ctx=scoped.auth,
        scoped=scoped,
        report_id=report_id,
        action="dismiss",
        payload=payload,
    )
