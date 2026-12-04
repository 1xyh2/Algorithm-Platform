from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from redis import Redis
from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.models.org_user import utc_now
from app.models.problem import Problem
from app.models.submission import Submission, SubmissionDetail, UserProblemStatus
from app.modules.judge_transport.consumer import ResultHandler
from app.modules.judge_transport.contract import JudgeResultEvent
from app.modules.ops.metrics import record_judge_verdict_metric
from app.modules.orgs.quotas import release_org_judge_slot
from app.modules.submissions.domain import (
    compute_next_user_problem_status,
    compute_score_pair,
    normalize_submission_verdict,
)
from app.modules.submissions.service import submission_to_detail
from app.modules.submissions.store import (
    invalidate_profile_analytics_cache,
    publish_submission_event,
)

logger = logging.getLogger(__name__)


def _lock_submission_by_job_id(
    db: Session,
    job_id: str,
    *,
    load_relations: bool = False,
) -> Submission | None:
    stmt = select(Submission).where(Submission.judge_job_id == job_id)
    if load_relations:
        stmt = stmt.options(
            selectinload(Submission.problem),
            selectinload(Submission.user),
            selectinload(Submission.detail),
        )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "mysql":
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _upsert_user_problem_status(
    db: Session,
    *,
    user_id: int,
    problem_id: int,
    org_id: int | None,
    verdict: str,
    finished_at: dt.datetime,
) -> None:
    bind = db.get_bind()
    is_ac = verdict == "AC"
    if bind is not None and bind.dialect.name == "mysql":
        insert_stmt = mysql_insert(UserProblemStatus).values(
            user_id=user_id,
            problem_id=problem_id,
            org_id=org_id,
            status="ac" if is_ac else "attempted",
            first_ac_at=finished_at if is_ac else None,
            attempt_count=1,
            updated_at=finished_at,
        )
        upsert_stmt = insert_stmt.on_duplicate_key_update(
            attempt_count=UserProblemStatus.attempt_count + 1,
            status=case(
                (UserProblemStatus.status == "ac", "ac"),
                else_=("ac" if is_ac else "attempted"),
            ),
            first_ac_at=func.coalesce(
                UserProblemStatus.first_ac_at,
                finished_at if is_ac else None,
            ),
            updated_at=finished_at,
        )
        db.execute(upsert_stmt)
        return

    existing = db.get(UserProblemStatus, (user_id, problem_id))
    next_status, next_first_ac_at, next_attempts = compute_next_user_problem_status(
        existing_status=existing.status if existing is not None else None,
        existing_first_ac_at=existing.first_ac_at if existing is not None else None,
        existing_attempt_count=existing.attempt_count if existing is not None else 0,
        verdict=verdict,
        finished_at=finished_at,
    )
    if existing is None:
        db.add(
            UserProblemStatus(
                user_id=user_id,
                problem_id=problem_id,
                org_id=org_id,
                status=next_status,
                first_ac_at=next_first_ac_at,
                attempt_count=next_attempts,
                updated_at=finished_at,
            )
        )
    else:
        existing.status = next_status
        existing.first_ac_at = next_first_ac_at
        existing.attempt_count = next_attempts
        existing.updated_at = finished_at


def _merge_progress_case(
    existing_cases: Any,
    incoming_case: dict[str, Any],
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = [
        dict(c) for c in existing_cases if isinstance(c, dict) and isinstance(c.get("case_id"), str)
    ] if isinstance(existing_cases, list) else []
    target_id = incoming_case["case_id"]
    for idx, item in enumerate(cases):
        if item.get("case_id") == target_id:
            cases[idx] = incoming_case
            return cases
    cases.append(incoming_case)
    return cases


def apply_submission_result(
    session_factory: sessionmaker[Session],
    redis_cache: Redis,
    event: JudgeResultEvent,
) -> bool:
    is_terminal_event = event.is_final or event.event_type == "finished"

    if not is_terminal_event:
        return _apply_progress_event(session_factory, redis_cache, event)
    return _apply_terminal_event(session_factory, redis_cache, event)


def _apply_progress_event(
    session_factory: sessionmaker[Session],
    redis_cache: Redis,
    event: JudgeResultEvent,
) -> bool:
    publish_target: tuple[int, dict[str, Any]] | None = None

    with session_factory() as db:
        submission = _lock_submission_by_job_id(db, event.job_id)
        if submission is None:
            logger.warning(
                "submission record missing for progress event",
                extra={"job_id": event.job_id, "event_type": event.event_type},
            )
            return True
        if submission.is_terminal:
            db.rollback()
            return True

        if event.event_type == "compiling":
            if submission.status == "pending":
                submission.status = "compiling"
            db.commit()
            publish_target = (
                submission.id,
                {
                    "event": "progress",
                    "data": {
                        "event_type": "compiling",
                        "submission_id": submission.id,
                        "judge_job_id": submission.judge_job_id,
                        "status": submission.status,
                        "passed_cases": submission.passed_cases,
                        "judged_cases": 0,
                        "total_cases": submission.total_cases,
                    },
                },
            )
        elif event.event_type == "testcase_progress":
            submission.status = "judging"
            detail = db.get(SubmissionDetail, submission.id)
            case_dict: dict[str, Any] | None = None
            judged_count = 0
            if event.case is not None:
                case_dict = event.case.to_dict()
                if detail is not None:
                    merged = _merge_progress_case(detail.case_results_json, case_dict)
                    detail.case_results_json = merged
                    judged_count = len(merged)
                    submission.passed_cases = sum(
                        1 for c in merged if c.get("verdict") == "AC"
                    )
                    submission.total_cases = max(submission.total_cases, judged_count)
            db.commit()
            progress_data: dict[str, Any] = {
                "event_type": "testcase_progress",
                "submission_id": submission.id,
                "judge_job_id": submission.judge_job_id,
                "status": submission.status,
                "passed_cases": submission.passed_cases,
                "judged_cases": judged_count,
                "total_cases": submission.total_cases,
            }
            if case_dict is not None:
                progress_data["case"] = case_dict
            publish_target = (
                submission.id,
                {"event": "progress", "data": progress_data},
            )
        else:
            db.rollback()
            return True

    if publish_target is not None:
        sub_id, payload = publish_target
        try:
            publish_submission_event(redis_cache, sub_id, payload)
        except Exception:
            logger.warning(
                "failed to publish submission progress event",
                extra={"submission_id": sub_id, "event_type": event.event_type},
            )
    return True


def _release_org_slot_safely(
    redis_cache: Redis,
    *,
    job_id: str,
    org_id: int | None,
) -> None:
    try:
        release_org_judge_slot(redis_cache, job_id=job_id, org_id=org_id)
    except Exception:
        logger.warning(
            "failed to release org judge inflight slot for submission",
            extra={"judge_job_id": job_id, "org_id": org_id},
        )


def _apply_terminal_event(
    session_factory: sessionmaker[Session],
    redis_cache: Redis,
    event: JudgeResultEvent,
) -> bool:
    post_commit_user_id: int | None = None
    post_commit_org_id: int | None = None
    post_commit_submission_id: int | None = None
    post_commit_payload: dict[str, Any] | None = None
    verdict = normalize_submission_verdict(event.verdict)

    with session_factory() as db:
        submission = _lock_submission_by_job_id(db, event.job_id, load_relations=True)
        if submission is None:
            logger.warning(
                "submission record missing for terminal judge event",
                extra={"job_id": event.job_id, "verdict": verdict},
            )
            _release_org_slot_safely(redis_cache, job_id=event.job_id, org_id=None)
            return True

        post_commit_org_id = submission.org_id
        if submission.is_terminal:
            db.rollback()
            logger.info(
                "duplicate terminal event ignored for submission",
                extra={
                    "submission_id": submission.id,
                    "judge_job_id": submission.judge_job_id,
                    "existing_verdict": submission.verdict,
                    "ignored_verdict": verdict,
                },
            )
            _release_org_slot_safely(redis_cache, job_id=event.job_id, org_id=post_commit_org_id)
            return True

        cases_dicts = [c.to_dict() for c in event.cases]
        if event.summary is not None:
            time_ms: int | None = max(0, event.summary.time_ms)
            memory_kb: int | None = max(0, event.summary.memory_kb)
            raw_score, max_score = compute_score_pair(
                event.summary.raw_score,
                event.summary.max_score,
                verdict=verdict,
            )
        else:
            time_ms = max((c.time_ms for c in event.cases), default=None) if event.cases else None
            memory_kb = (
                max((c.memory_kb for c in event.cases), default=None) if event.cases else None
            )
            raw_score, max_score = None, None

        passed_cases = sum(1 for c in event.cases if c.verdict == "AC")
        total_cases = max(submission.total_cases, len(event.cases))
        compile_output = (
            event.compile.message
            if event.compile is not None and event.compile.message
            else None
        )
        finished_at = utc_now()

        submission.status = "finished"
        submission.verdict = verdict
        submission.time_ms = time_ms
        submission.memory_kb = memory_kb
        submission.raw_score = raw_score
        submission.max_score = max_score
        submission.passed_cases = passed_cases
        submission.total_cases = total_cases
        submission.is_terminal = True
        submission.finished_at = finished_at

        detail = submission.detail or db.get(SubmissionDetail, submission.id)
        if detail is not None:
            detail.compile_output = compile_output
            detail.case_results_json = cases_dicts
            detail.error_message = event.error

        counter_values: dict[str, Any] = {
            "submission_count": Problem.submission_count + 1,
        }
        if verdict == "AC":
            counter_values["accepted_count"] = Problem.accepted_count + 1
        db.execute(
            update(Problem)
            .where(Problem.id == submission.problem_id)
            .values(**counter_values)
        )

        _upsert_user_problem_status(
            db,
            user_id=submission.user_id,
            problem_id=submission.problem_id,
            org_id=submission.org_id,
            verdict=verdict,
            finished_at=finished_at,
        )

        db.flush()
        post_commit_user_id = submission.user_id
        post_commit_submission_id = submission.id
        if detail is not None:
            detail_response = submission_to_detail(submission, detail)
            post_commit_payload = {
                "event": "result",
                "data": detail_response.model_dump(mode="json"),
            }

        db.commit()

        logger.info(
            "submission terminal result persisted",
            extra={
                "submission_id": post_commit_submission_id,
                "judge_job_id": event.job_id,
                "user_id": post_commit_user_id,
                "problem_id": submission.problem_id,
                "verdict": verdict,
                "raw_score": raw_score,
                "max_score": max_score,
                "time_ms": time_ms,
                "memory_kb": memory_kb,
                "passed_cases": passed_cases,
                "total_cases": total_cases,
            },
        )

    _release_org_slot_safely(redis_cache, job_id=event.job_id, org_id=post_commit_org_id)
    record_judge_verdict_metric(redis_cache, verdict)

    if post_commit_user_id is not None:
        try:
            invalidate_profile_analytics_cache(redis_cache, post_commit_user_id)
        except Exception:
            logger.warning(
                "failed to invalidate profile analytics cache after submission finish",
                extra={"user_id": post_commit_user_id},
            )

    if post_commit_submission_id is not None and post_commit_payload is not None:
        try:
            publish_submission_event(
                redis_cache,
                post_commit_submission_id,
                post_commit_payload,
            )
        except Exception:
            logger.warning(
                "failed to publish submission terminal result event",
                extra={"submission_id": post_commit_submission_id},
            )

    return True


def make_submission_result_handler(
    session_factory: sessionmaker[Session],
    redis_cache: Redis,
) -> ResultHandler:
    def _handle(event: JudgeResultEvent) -> None:
        apply_submission_result(session_factory, redis_cache, event)

    return _handle
