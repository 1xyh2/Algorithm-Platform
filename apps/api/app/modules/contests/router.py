from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.clock import get_now
from app.core.config import Settings
from app.core.db import get_db
from app.modules.audit.context import extract_client_ip, get_audit_request_context
from app.modules.auth.audit import AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    get_auth_context,
    record_org_audit,
    require_org_scope,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.contests.rejudge import (
    get_contest_rejudge_status,
    trigger_contest_rejudge,
)
from app.modules.contests.schemas import (
    ActiveExamLockResponse,
    ContestAnnouncementCreateRequest,
    ContestCreateRequest,
    ContestExtendRequest,
    ContestProblemDetailResponse,
    ContestProblemsPutRequest,
    ContestRegisterRequest,
    ContestRejudgeRequest,
    ContestRejudgeResponse,
    ContestRejudgeStatusResponse,
    ContestStandingsResponse,
    ContestSubmissionListResponse,
    ContestTargetClassesPutRequest,
    ContestUpdateRequest,
    ContestWhitelistPutRequest,
    ExamEnterResponse,
    ProctorAlertsAcknowledgeResponse,
    StudentContestDetailResponse,
    StudentContestListResponse,
    TeachContestDetailResponse,
    TeachContestListResponse,
    TeachContestProctorResponse,
)
from app.modules.contests.scoring import ContestStatus, ScoringMode
from app.modules.contests.service import (
    acknowledge_contest_participant_alerts,
    create_contest,
    create_contest_submission,
    create_upsolve_submission,
    enter_contest,
    extend_contest,
    get_active_exam_lock_status,
    get_contest_standings,
    get_student_contest_detail,
    get_student_contest_problem,
    get_teach_contest_detail,
    get_teach_contest_proctor,
    list_student_contest_submissions,
    list_student_contests,
    list_teach_contest_submissions,
    list_teach_contests,
    post_contest_announcement,
    publish_contest,
    register_for_contest,
    replace_contest_problems,
    replace_contest_target_classes,
    replace_contest_whitelist,
    unfreeze_contest,
    update_contest,
)
from app.modules.submissions.schemas import SubmissionCreateRequest, SubmissionSummaryResponse

router = APIRouter(prefix="/api/v1", tags=["contests"])


def _resolve_client_ip(request: Request, settings: Settings) -> str | None:
    req_ctx = get_audit_request_context()
    if req_ctx.ip_address:
        return req_ctx.ip_address
    peer_host = request.client.host if request.client is not None else None
    return extract_client_ip(
        peer_host,
        request.headers,
        forwarded_allow_ips=settings.forwarded_allow_ips,
    )


@router.post(
    "/teach/contests",
    response_model=TeachContestDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_teach_contest(
    payload: ContestCreateRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    settings: Settings = request.app.state.settings
    detail = create_contest(
        db,
        scoped=scoped,
        payload=payload,
        testcases_dir=settings.testcases_dir,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.created",
        resource_type="contest",
        resource_id=detail.id,
        action="create_contest",
        metadata={
            "title": detail.title,
            "scoring_mode": detail.scoring_mode.value,
            "enrollment_mode": detail.enrollment_mode.value,
            "is_exam_mode": detail.is_exam_mode,
        },
    )
    return detail


@router.get("/teach/contests", response_model=TeachContestListResponse)
def get_teach_contests(
    status_filter: ContestStatus | None = Query(default=None, alias="status"),
    scoring_mode: ScoringMode | None = Query(default=None),
    class_id: int | None = Query(default=None, ge=1),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestListResponse:
    return list_teach_contests(
        db,
        scoped=scoped,
        status_filter=status_filter,
        scoring_mode_filter=scoring_mode,
        class_id=class_id,
        now_utc=now_utc,
    )


@router.get("/teach/contests/{contest_id}", response_model=TeachContestDetailResponse)
def get_teach_contest(
    contest_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    return get_teach_contest_detail(
        db,
        scoped=scoped,
        contest_id=contest_id,
        now_utc=now_utc,
    )


@router.patch("/teach/contests/{contest_id}", response_model=TeachContestDetailResponse)
def patch_teach_contest(
    contest_id: int,
    payload: ContestUpdateRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    redis_cache = request.app.state.redis_clients.cache
    detail = update_contest(
        db,
        scoped=scoped,
        contest_id=contest_id,
        payload=payload,
        redis_cache=redis_cache,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.updated",
        resource_type="contest",
        resource_id=detail.id,
        action="update_contest",
        metadata={"fields": sorted(payload.model_fields_set)},
    )
    return detail


@router.put("/teach/contests/{contest_id}/problems", response_model=TeachContestDetailResponse)
def put_teach_contest_problems(
    contest_id: int,
    payload: ContestProblemsPutRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    settings: Settings = request.app.state.settings
    detail = replace_contest_problems(
        db,
        scoped=scoped,
        contest_id=contest_id,
        items=payload.problems,
        testcases_dir=settings.testcases_dir,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.problems_updated",
        resource_type="contest",
        resource_id=detail.id,
        action="replace_contest_problems",
        metadata={"problem_count": detail.problem_count},
    )
    return detail


@router.put(
    "/teach/contests/{contest_id}/target-classes",
    response_model=TeachContestDetailResponse,
)
def put_teach_contest_target_classes(
    contest_id: int,
    payload: ContestTargetClassesPutRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    detail = replace_contest_target_classes(
        db,
        scoped=scoped,
        contest_id=contest_id,
        class_ids=payload.class_ids,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.target_classes_updated",
        resource_type="contest",
        resource_id=detail.id,
        action="replace_contest_target_classes",
        metadata={"class_ids": list(payload.class_ids)},
    )
    return detail


@router.put("/teach/contests/{contest_id}/whitelist", response_model=TeachContestDetailResponse)
def put_teach_contest_whitelist(
    contest_id: int,
    payload: ContestWhitelistPutRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    detail = replace_contest_whitelist(
        db,
        scoped=scoped,
        contest_id=contest_id,
        user_ids=payload.user_ids,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.whitelist_updated",
        resource_type="contest",
        resource_id=detail.id,
        action="replace_contest_whitelist",
        metadata={"whitelist_count": len(payload.user_ids)},
    )
    return detail


@router.post("/teach/contests/{contest_id}/publish", response_model=TeachContestDetailResponse)
def post_teach_contest_publish(
    contest_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    settings: Settings = request.app.state.settings
    detail = publish_contest(
        db,
        scoped=scoped,
        contest_id=contest_id,
        testcases_dir=settings.testcases_dir,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.published",
        resource_type="contest",
        resource_id=detail.id,
        action="publish_contest",
        metadata={"problem_count": detail.problem_count, "status": detail.status.value},
    )
    return detail


@router.post("/teach/contests/{contest_id}/extend", response_model=TeachContestDetailResponse)
def post_teach_contest_extend(
    contest_id: int,
    payload: ContestExtendRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    redis_cache = request.app.state.redis_clients.cache
    return extend_contest(
        db,
        scoped=scoped,
        contest_id=contest_id,
        payload=payload,
        redis_cache=redis_cache,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )


@router.post("/teach/contests/{contest_id}/unfreeze", response_model=TeachContestDetailResponse)
def post_teach_contest_unfreeze(
    contest_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    redis_cache = request.app.state.redis_clients.cache
    return unfreeze_contest(
        db,
        scoped=scoped,
        contest_id=contest_id,
        redis_cache=redis_cache,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )


@router.post(
    "/teach/contests/{contest_id}/rejudge",
    response_model=ContestRejudgeResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def post_teach_contest_rejudge(
    contest_id: int,
    request: Request,
    payload: ContestRejudgeRequest | None = Body(default=None),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ContestRejudgeResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache
    return trigger_contest_rejudge(
        db,
        scoped=scoped,
        contest_id=contest_id,
        payload=payload or ContestRejudgeRequest(),
        redis_cache=redis_cache,
        settings=settings,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )


@router.get(
    "/teach/contests/{contest_id}/rejudge/status",
    response_model=ContestRejudgeStatusResponse,
)
def get_teach_contest_rejudge_status(
    contest_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ContestRejudgeStatusResponse:
    redis_cache = request.app.state.redis_clients.cache
    return get_contest_rejudge_status(
        db,
        scoped=scoped,
        contest_id=contest_id,
        redis_cache=redis_cache,
    )


@router.post(
    "/teach/contests/{contest_id}/announcements",
    response_model=TeachContestDetailResponse,
)
def post_teach_contest_announcement(
    contest_id: int,
    payload: ContestAnnouncementCreateRequest,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestDetailResponse:
    detail = post_contest_announcement(
        db,
        scoped=scoped,
        contest_id=contest_id,
        payload=payload,
        now_utc=now_utc,
    )
    record_org_audit(
        audit_recorder,
        scoped,
        native_event_type="contest.announcement_posted",
        resource_type="contest",
        resource_id=detail.id,
        action="post_contest_announcement",
        metadata={"announcement_count": detail.announcement_count},
    )
    return detail


@router.get(
    "/teach/contests/{contest_id}/submissions",
    response_model=ContestSubmissionListResponse,
)
def get_teach_contest_submissions(
    contest_id: int,
    label: str | None = Query(default=None, max_length=8),
    user_id: int | None = Query(default=None, ge=1),
    verdict: str | None = Query(default=None, max_length=16),
    context_type: Literal["contest", "upsolving", "all"] = Query(default="contest"),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=50, ge=1, le=200),
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> ContestSubmissionListResponse:
    return list_teach_contest_submissions(
        db,
        scoped=scoped,
        contest_id=contest_id,
        label=label,
        user_id=user_id,
        verdict=verdict,
        context_type=context_type,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/teach/contests/{contest_id}/proctor",
    response_model=TeachContestProctorResponse,
)
def get_teach_contest_proctor_route(
    contest_id: int,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> TeachContestProctorResponse:
    return get_teach_contest_proctor(
        db,
        scoped=scoped,
        contest_id=contest_id,
        now_utc=now_utc,
    )


@router.post(
    "/teach/contests/{contest_id}/participants/{user_id}/acknowledge-alerts",
    response_model=ProctorAlertsAcknowledgeResponse,
)
def post_teach_contest_acknowledge_alerts(
    contest_id: int,
    user_id: int,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ProctorAlertsAcknowledgeResponse:
    return acknowledge_contest_participant_alerts(
        db,
        scoped=scoped,
        contest_id=contest_id,
        user_id=user_id,
        redis_cache=request.app.state.redis_clients.cache,
        audit_recorder=audit_recorder,
        now_utc=now_utc,
    )


@router.get("/contests", response_model=StudentContestListResponse)
def get_student_contests(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> StudentContestListResponse:
    return list_student_contests(db, ctx=ctx, now_utc=now_utc)


@router.get("/contests/active-exam-lock", response_model=ActiveExamLockResponse)
def get_student_active_exam_lock(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ActiveExamLockResponse:
    return get_active_exam_lock_status(db, ctx=ctx, now_utc=now_utc)


@router.get("/contests/{contest_id}", response_model=StudentContestDetailResponse)
def get_student_contest(
    contest_id: int,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> StudentContestDetailResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache
    return get_student_contest_detail(
        db,
        ctx=ctx,
        contest_id=contest_id,
        redis_cache=redis_cache,
        audit_recorder=audit_recorder,
        client_ip=_resolve_client_ip(request, settings),
        now_utc=now_utc,
    )


@router.post("/contests/{contest_id}/enter", response_model=ExamEnterResponse)
def post_student_contest_enter(
    contest_id: int,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ExamEnterResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache
    return enter_contest(
        db,
        ctx=ctx,
        contest_id=contest_id,
        redis_cache=redis_cache,
        audit_recorder=audit_recorder,
        client_ip=_resolve_client_ip(request, settings),
        now_utc=now_utc,
    )


@router.post("/contests/{contest_id}/register", response_model=StudentContestDetailResponse)
def post_student_contest_register(
    contest_id: int,
    payload: ContestRegisterRequest | None = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> StudentContestDetailResponse:
    return register_for_contest(
        db,
        ctx=ctx,
        contest_id=contest_id,
        payload=payload or ContestRegisterRequest(),
        now_utc=now_utc,
    )


@router.get(
    "/contests/{contest_id}/problems/{label}",
    response_model=ContestProblemDetailResponse,
)
def get_contest_problem_detail(
    contest_id: int,
    label: str,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ContestProblemDetailResponse:
    settings: Settings = request.app.state.settings
    redis_cache = request.app.state.redis_clients.cache
    return get_student_contest_problem(
        db,
        ctx=ctx,
        contest_id=contest_id,
        label=label,
        testcases_dir=settings.testcases_dir,
        redis_cache=redis_cache,
        audit_recorder=audit_recorder,
        client_ip=_resolve_client_ip(request, settings),
        now_utc=now_utc,
    )


@router.post(
    "/contests/{contest_id}/problems/{label}/submissions",
    response_model=SubmissionSummaryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def post_contest_problem_submission(
    contest_id: int,
    label: str,
    payload: SubmissionCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> SubmissionSummaryResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    return create_contest_submission(
        db,
        ctx=ctx,
        contest_id=contest_id,
        label=label,
        payload=payload,
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        settings=settings,
        audit_recorder=audit_recorder,
        client_ip=_resolve_client_ip(request, settings),
        now_utc=now_utc,
    )


@router.get(
    "/contests/{contest_id}/standings",
    response_model=ContestStandingsResponse,
    responses={304: {"description": "Not Modified"}},
)
def get_contest_standings_route(
    contest_id: int,
    request: Request,
    view: Literal["live", "frozen"] | None = Query(default=None),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> Response:
    redis_cache = request.app.state.redis_clients.cache
    not_modified, etag, payload = get_contest_standings(
        db,
        ctx=ctx,
        contest_id=contest_id,
        redis_cache=redis_cache,
        requested_view=view,
        if_none_match=if_none_match,
        now_utc=now_utc,
    )
    headers = {
        "ETag": etag,
        "Cache-Control": "private, no-cache",
    }
    if not_modified:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    assert payload is not None
    return JSONResponse(content=payload, headers=headers)


@router.post(
    "/contests/{contest_id}/problems/{label}/upsolve-submissions",
    response_model=SubmissionSummaryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def post_contest_problem_upsolve_submission(
    contest_id: int,
    label: str,
    payload: SubmissionCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> SubmissionSummaryResponse:
    settings: Settings = request.app.state.settings
    redis_clients = request.app.state.redis_clients
    return create_upsolve_submission(
        db,
        ctx=ctx,
        contest_id=contest_id,
        label=label,
        payload=payload,
        redis_cache=redis_clients.cache,
        redis_mq=redis_clients.mq,
        settings=settings,
        now_utc=now_utc,
    )


@router.get(
    "/contests/{contest_id}/submissions",
    response_model=ContestSubmissionListResponse,
)
def get_student_contest_submissions(
    contest_id: int,
    label: str | None = Query(default=None, max_length=8),
    context_type: Literal["all", "contest", "upsolving"] = Query(default="all"),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=50, ge=1, le=200),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    now_utc: dt.datetime = Depends(get_now),
) -> ContestSubmissionListResponse:
    return list_student_contest_submissions(
        db,
        ctx=ctx,
        contest_id=contest_id,
        label=label,
        context_type=context_type,
        page=page,
        page_size=page_size,
        now_utc=now_utc,
    )
