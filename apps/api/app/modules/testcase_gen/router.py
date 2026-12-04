from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.rbac import (
    get_audit_recorder,
    record_super_admin_org_write,
    require_org_scope,
    require_super_admin,
)
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role
from app.modules.problems.service import get_editable_problem_or_404
from app.modules.testcase_gen.schemas import (
    TestcaseGenJobDetailResponse,
    TestcaseGenJobListResponse,
    TestcaseGenTriggerRequest,
)
from app.modules.testcase_gen.service import (
    cancel_testcase_gen_job,
    get_testcase_gen_job_or_404,
    job_to_detail_response,
    list_testcase_gen_jobs,
    trigger_testcase_gen_job,
)

router = APIRouter(tags=["testcase-gen"])


@router.get(
    "/api/v1/teach/problems/{id_or_code}/testcase-gen",
    response_model=TestcaseGenJobListResponse,
)
def list_teach_testcase_gen_jobs(
    id_or_code: str,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> TestcaseGenJobListResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    settings: Settings = request.app.state.settings
    return list_testcase_gen_jobs(db, problem=problem, settings=settings)


@router.post(
    "/api/v1/teach/problems/{id_or_code}/testcase-gen",
    response_model=TestcaseGenJobDetailResponse,
    status_code=201,
)
def trigger_teach_testcase_gen(
    id_or_code: str,
    payload: TestcaseGenTriggerRequest,
    request: Request,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TestcaseGenJobDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    settings: Settings = request.app.state.settings
    job = trigger_testcase_gen_job(
        db,
        problem=problem,
        triggered_by=scoped.auth.actor_user.id,
        payload=payload,
        settings=settings,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="testcase_gen.triggered",
            actor_user_id=scoped.auth.actor_user.id,
            actor_username=scoped.auth.actor_user.username,
            actor_role=scoped.auth.actor_user.role.value,
            target_org_id=scoped.org_id,
            resource_type="testcase_gen_job",
            resource_id=job.job_uuid,
            metadata={
                "problem_id": problem.id,
                "problem_code": problem.problem_code,
                "mode": job.mode,
                "target_case_count": job.target_case_count,
            },
        )
    )
    record_super_admin_org_write(
        audit_recorder,
        scoped,
        resource_type="testcase_gen_job",
        resource_id=job.job_uuid,
        action="trigger_testcase_gen",
        metadata={
            "problem_code": problem.problem_code,
            "mode": job.mode,
            "target_case_count": job.target_case_count,
        },
    )
    return job_to_detail_response(job, problem)


@router.get(
    "/api/v1/teach/problems/{id_or_code}/testcase-gen/{job_uuid}",
    response_model=TestcaseGenJobDetailResponse,
)
def get_teach_testcase_gen_job(
    id_or_code: str,
    job_uuid: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
) -> TestcaseGenJobDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    job = get_testcase_gen_job_or_404(db, problem=problem, job_uuid=job_uuid)
    return job_to_detail_response(job, problem)


@router.post(
    "/api/v1/teach/problems/{id_or_code}/testcase-gen/{job_uuid}/cancel",
    response_model=TestcaseGenJobDetailResponse,
)
def cancel_teach_testcase_gen_job(
    id_or_code: str,
    job_uuid: str,
    scoped: OrgScopedAuthContext = Depends(require_org_scope(Role.TEACHER)),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TestcaseGenJobDetailResponse:
    problem = get_editable_problem_or_404(
        db, scoped.auth, id_or_code, require_org_id=scoped.org_id
    )
    job, newly_cancelled = cancel_testcase_gen_job(db, problem=problem, job_uuid=job_uuid)
    if newly_cancelled:
        audit_recorder.record(
            AuditEvent(
                event_type="testcase_gen.cancelled",
                actor_user_id=scoped.auth.actor_user.id,
                actor_username=scoped.auth.actor_user.username,
                actor_role=scoped.auth.actor_user.role.value,
                target_org_id=scoped.org_id,
                resource_type="testcase_gen_job",
                resource_id=job.job_uuid,
                metadata={"problem_code": problem.problem_code},
            )
        )
        record_super_admin_org_write(
            audit_recorder,
            scoped,
            resource_type="testcase_gen_job",
            resource_id=job.job_uuid,
            action="cancel_testcase_gen",
            metadata={"problem_code": problem.problem_code},
        )
    return job_to_detail_response(job, problem)


@router.get(
    "/api/v1/admin/problems/{id_or_code}/testcase-gen",
    response_model=TestcaseGenJobListResponse,
)
def list_admin_testcase_gen_jobs(
    id_or_code: str,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TestcaseGenJobListResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    settings: Settings = request.app.state.settings
    return list_testcase_gen_jobs(db, problem=problem, settings=settings)


@router.post(
    "/api/v1/admin/problems/{id_or_code}/testcase-gen",
    response_model=TestcaseGenJobDetailResponse,
    status_code=201,
)
def trigger_admin_testcase_gen(
    id_or_code: str,
    payload: TestcaseGenTriggerRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TestcaseGenJobDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    settings: Settings = request.app.state.settings
    job = trigger_testcase_gen_job(
        db,
        problem=problem,
        triggered_by=ctx.actor_user.id,
        payload=payload,
        settings=settings,
    )
    audit_recorder.record(
        AuditEvent(
            event_type="testcase_gen.triggered",
            actor_user_id=ctx.actor_user.id,
            actor_username=ctx.actor_user.username,
            actor_role=ctx.actor_user.role.value,
            target_org_id=problem.origin_org_id,
            resource_type="testcase_gen_job",
            resource_id=job.job_uuid,
            metadata={
                "problem_id": problem.id,
                "problem_code": problem.problem_code,
                "mode": job.mode,
                "target_case_count": job.target_case_count,
            },
        )
    )
    return job_to_detail_response(job, problem)


@router.get(
    "/api/v1/admin/problems/{id_or_code}/testcase-gen/{job_uuid}",
    response_model=TestcaseGenJobDetailResponse,
)
def get_admin_testcase_gen_job(
    id_or_code: str,
    job_uuid: str,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TestcaseGenJobDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    job = get_testcase_gen_job_or_404(db, problem=problem, job_uuid=job_uuid)
    return job_to_detail_response(job, problem)


@router.post(
    "/api/v1/admin/problems/{id_or_code}/testcase-gen/{job_uuid}/cancel",
    response_model=TestcaseGenJobDetailResponse,
)
def cancel_admin_testcase_gen_job(
    id_or_code: str,
    job_uuid: str,
    ctx: AuthContext = Depends(require_super_admin),
    db: Session = Depends(get_db),
    audit_recorder: AuditRecorder = Depends(get_audit_recorder),
) -> TestcaseGenJobDetailResponse:
    problem = get_editable_problem_or_404(db, ctx, id_or_code)
    job, newly_cancelled = cancel_testcase_gen_job(db, problem=problem, job_uuid=job_uuid)
    if newly_cancelled:
        audit_recorder.record(
            AuditEvent(
                event_type="testcase_gen.cancelled",
                actor_user_id=ctx.actor_user.id,
                actor_username=ctx.actor_user.username,
                actor_role=ctx.actor_user.role.value,
                target_org_id=problem.origin_org_id,
                resource_type="testcase_gen_job",
                resource_id=job.job_uuid,
                metadata={"problem_code": problem.problem_code},
            )
        )
    return job_to_detail_response(job, problem)
