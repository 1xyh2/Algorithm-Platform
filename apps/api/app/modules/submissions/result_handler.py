from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from redis import Redis
from sqlalchemy import case, func, select, text, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.core.clock import ClockFn, get_clock_now
from app.core.config import Settings
from app.models.contest import Contest, ContestProblem
from app.models.org_user import utc_now
from app.models.problem import Problem
from app.models.submission import Submission, SubmissionDetail, UserProblemStatus
from app.modules.contests.aggregation import refresh_contest_participant_score
from app.modules.contests.isolation import (
    active_contest_submission_exclusion_clause,
    get_unfinalized_contest_ids,
)
from app.modules.contests.scoring import ContestStatus
from app.modules.contests.standings import refresh_contest_standings_cache_from_factory
from app.modules.judge_transport.consumer import ResultHandler
from app.modules.judge_transport.contract import JudgeResultEvent, is_rejudge_job_id
from app.modules.ops.metrics import record_judge_verdict_metric
from app.modules.orgs.quotas import (
    is_mysql_session,
    release_org_judge_slot,
    release_org_low_slot,
)
from app.modules.profiles.cache import invalidate_profile_analytics_cache_many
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
    stmt = (
        select(Submission)
        .where(Submission.judge_job_id == job_id)
        .execution_options(populate_existing=True)
    )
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


def recompute_problem_and_user_status(
    db: Session,
    *,
    problem_id: int,
    user_ids: Sequence[int],
    fallback_org_by_user: Mapping[int, int | None] | None = None,
    now: dt.datetime | None = None,
) -> None:
    resolved_now = now or utc_now()
    bind = db.get_bind()
    is_mysql = bind is not None and bind.dialect.name == "mysql"

    if is_mysql:
        db.execute(
            select(Problem.id)
            .where(Problem.id == problem_id)
            .with_for_update()
        ).scalar_one_or_none()

    unfinalized_contest_ids = get_unfinalized_contest_ids(db)

    sub_filters: list[Any] = [
        Submission.problem_id == problem_id,
        Submission.is_terminal.is_(True),
    ]
    exclusion = active_contest_submission_exclusion_clause(unfinalized_contest_ids)
    if exclusion is not None:
        sub_filters.append(exclusion)
    sub_rows_stmt = select(
        Submission.user_id,
        Submission.verdict,
        Submission.finished_at,
        Submission.created_at,
    ).where(*sub_filters)
    terminal_rows = db.execute(sub_rows_stmt).all()

    total_cnt = len(terminal_rows)
    ac_cnt = sum(1 for row in terminal_rows if row[1] == "AC")

    db.execute(
        update(Problem)
        .where(Problem.id == problem_id)
        .values(
            submission_count=total_cnt,
            accepted_count=ac_cnt,
        )
    )

    unique_user_ids = sorted(set(user_ids))
    if not unique_user_ids:
        return

    attempts_by_user: dict[int, int] = {uid: 0 for uid in unique_user_ids}
    first_ac_by_user: dict[int, dt.datetime | None] = {uid: None for uid in unique_user_ids}
    for row_user_id, row_verdict, row_finished_at, row_created_at in terminal_rows:
        uid_key = int(row_user_id)
        if uid_key not in attempts_by_user:
            continue
        attempts_by_user[uid_key] += 1
        if row_verdict == "AC":
            ac_ts = row_finished_at or row_created_at
            prev_ac = first_ac_by_user[uid_key]
            if prev_ac is None or (ac_ts is not None and ac_ts < prev_ac):
                first_ac_by_user[uid_key] = ac_ts

    org_lookup = fallback_org_by_user or {}

    for uid in unique_user_ids:
        attempts = attempts_by_user[uid]
        first_ac = first_ac_by_user[uid]
        next_status = "ac" if first_ac is not None else "attempted"
        next_first_ac_at: dt.datetime | None = first_ac

        ups_stmt = (
            select(UserProblemStatus)
            .where(
                UserProblemStatus.user_id == uid,
                UserProblemStatus.problem_id == problem_id,
            )
            .execution_options(populate_existing=True)
        )
        if is_mysql:
            ups_stmt = ups_stmt.with_for_update()
        existing = db.execute(ups_stmt).scalar_one_or_none()

        if attempts == 0 and existing is None:
            continue

        if is_mysql:
            insert_stmt = mysql_insert(UserProblemStatus).values(
                user_id=uid,
                problem_id=problem_id,
                org_id=existing.org_id if existing is not None else org_lookup.get(uid),
                status=next_status,
                first_ac_at=next_first_ac_at,
                attempt_count=attempts,
                updated_at=resolved_now,
            )
            upsert_stmt = insert_stmt.on_duplicate_key_update(
                status=next_status,
                first_ac_at=next_first_ac_at,
                attempt_count=attempts,
                updated_at=resolved_now,
            )
            db.execute(upsert_stmt)
        elif existing is None:
            db.add(
                UserProblemStatus(
                    user_id=uid,
                    problem_id=problem_id,
                    org_id=org_lookup.get(uid),
                    status=next_status,
                    first_ac_at=next_first_ac_at,
                    attempt_count=attempts,
                    updated_at=resolved_now,
                )
            )
        else:
            existing.status = next_status
            existing.first_ac_at = next_first_ac_at
            existing.attempt_count = attempts
            existing.updated_at = resolved_now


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
    *,
    settings: Settings | None = None,
    clock: ClockFn | None = None,
) -> bool:
    is_terminal_event = event.is_final or event.event_type == "finished"

    if not is_terminal_event:
        return _apply_progress_event(session_factory, redis_cache, event)
    return _apply_terminal_event(
        session_factory,
        redis_cache,
        event,
        settings=settings,
        clock=clock,
    )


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
                detail = db.get(SubmissionDetail, submission.id)
                if detail is not None:
                    detail.compile_output = None
                    detail.case_results_json = None
                    detail.error_message = None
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
            was_judging = submission.status == "judging"
            submission.status = "judging"
            detail = db.get(SubmissionDetail, submission.id)
            case_dict: dict[str, Any] | None = None
            judged_count = 0
            if event.case is not None:
                case_dict = event.case.to_dict()
                if detail is not None:
                    base_cases = detail.case_results_json if was_judging else None
                    merged = _merge_progress_case(base_cases, case_dict)
                    detail.case_results_json = merged
                    if not was_judging:
                        detail.compile_output = None
                        detail.error_message = None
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
    rejudge: bool = False,
) -> None:
    try:
        release_org_judge_slot(redis_cache, job_id=job_id, org_id=org_id)
    except Exception:
        logger.warning(
            "failed to release org judge inflight slot for submission",
            extra={"judge_job_id": job_id, "org_id": org_id},
        )
    if rejudge:
        try:
            release_org_low_slot(redis_cache, job_id=job_id, org_id=org_id)
        except Exception:
            logger.warning(
                "failed to release org low-lane inflight slot for rejudge submission",
                extra={"judge_job_id": job_id, "org_id": org_id},
            )


def _apply_terminal_event(
    session_factory: sessionmaker[Session],
    redis_cache: Redis,
    event: JudgeResultEvent,
    *,
    settings: Settings | None = None,
    clock: ClockFn | None = None,
) -> bool:
    post_commit_user_id: int | None = None
    post_commit_extra_user_ids: list[int] = []
    post_commit_org_id: int | None = None
    post_commit_contest_id: int | None = None
    post_commit_submission_id: int | None = None
    post_commit_payload: dict[str, Any] | None = None
    verdict = normalize_submission_verdict(event.verdict)
    rejudge = is_rejudge_job_id(event.job_id)

    with session_factory() as db:
        pre_row = db.execute(
            select(
                Submission.problem_id,
                Submission.context_type,
                Submission.context_id,
            ).where(Submission.judge_job_id == event.job_id)
        ).one_or_none()
        if pre_row is None:
            logger.warning(
                "submission record missing for terminal judge event",
                extra={"job_id": event.job_id, "verdict": verdict},
            )
            _release_org_slot_safely(
                redis_cache, job_id=event.job_id, org_id=None, rejudge=rejudge
            )
            return True

        pid = int(pre_row[0])
        pre_context_type = str(pre_row[1])
        pre_context_id = int(pre_row[2]) if pre_row[2] is not None else None
        db.rollback()
        bind = db.get_bind()
        is_mysql = bind is not None and bind.dialect.name == "mysql"
        if is_mysql:
            if pre_context_type == "contest" and pre_context_id is not None:
                db.execute(
                    select(Contest.id)
                    .where(Contest.id == pre_context_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if rejudge:
                    cp_pids = [
                        int(row_pid)
                        for row_pid in db.execute(
                            select(ContestProblem.problem_id).where(
                                ContestProblem.contest_id == pre_context_id
                            )
                        )
                        .scalars()
                        .all()
                    ]
                    lock_pids = sorted(set(cp_pids) | {pid})
                    db.execute(
                        select(Problem.id)
                        .where(Problem.id.in_(lock_pids))
                        .order_by(Problem.id.asc())
                        .with_for_update()
                    ).all()
            else:
                db.execute(
                    select(Problem.id)
                    .where(Problem.id == pid)
                    .with_for_update()
                ).scalar_one_or_none()

        submission = _lock_submission_by_job_id(db, event.job_id, load_relations=True)
        if submission is None:
            logger.warning(
                "submission record missing for terminal judge event",
                extra={"job_id": event.job_id, "verdict": verdict},
            )
            _release_org_slot_safely(
                redis_cache, job_id=event.job_id, org_id=None, rejudge=rejudge
            )
            return True

        post_commit_org_id = submission.org_id
        if submission.is_terminal:
            dup_sub_id = int(submission.id)
            dup_job_id = str(submission.judge_job_id)
            dup_verdict = submission.verdict
            dup_pid = int(submission.problem_id)
            dup_uid = int(submission.user_id)
            dup_org_id = submission.org_id
            dup_ctx_type = str(submission.context_type)
            dup_ctx_id = int(submission.context_id) if submission.context_id is not None else None
            db.rollback()
            if rejudge:
                retry_now = get_clock_now(
                    clock=clock,
                    redis_cache=redis_cache,
                    settings=settings,
                )
                if dup_ctx_type != "contest":
                    if is_mysql:
                        db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
                    recompute_problem_and_user_status(
                        db,
                        problem_id=dup_pid,
                        user_ids=[dup_uid],
                        fallback_org_by_user={dup_uid: dup_org_id},
                        now=retry_now,
                    )
                    db.commit()
                elif dup_ctx_id is not None:
                    contest_status = db.execute(
                        select(Contest.status).where(Contest.id == dup_ctx_id)
                    ).scalar_one_or_none()
                    remaining_pending = int(
                        db.execute(
                            select(func.count(Submission.id)).where(
                                Submission.context_type == "contest",
                                Submission.context_id == dup_ctx_id,
                                Submission.is_terminal.is_(False),
                            )
                        ).scalar_one()
                    )
                    db.rollback()
                    if contest_status == ContestStatus.FINALIZED.value:
                        if remaining_pending == 0:
                            from app.modules.contests.lifecycle import (
                                backfill_contest_problem_counters,
                            )

                            backfill_contest_problem_counters(
                                db,
                                contest_id=dup_ctx_id,
                                now=retry_now,
                                force_recompute=True,
                            )
                        else:
                            if is_mysql:
                                db.execute(
                                    text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                                )
                            recompute_problem_and_user_status(
                                db,
                                problem_id=dup_pid,
                                user_ids=[dup_uid],
                                fallback_org_by_user={dup_uid: dup_org_id},
                                now=retry_now,
                            )
                            db.commit()
                try:
                    invalidate_profile_analytics_cache(redis_cache, dup_uid)
                except Exception:
                    logger.warning(
                        "failed to invalidate profile analytics cache during rejudge retry",
                        extra={"user_id": dup_uid},
                    )
            logger.info(
                "duplicate terminal event ignored for submission",
                extra={
                    "submission_id": dup_sub_id,
                    "judge_job_id": dup_job_id,
                    "existing_verdict": dup_verdict,
                    "ignored_verdict": verdict,
                },
            )
            _release_org_slot_safely(
                redis_cache,
                job_id=event.job_id,
                org_id=post_commit_org_id,
                rejudge=rejudge,
            )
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
        finished_at = get_clock_now(
            clock=clock,
            redis_cache=redis_cache,
            settings=settings,
        )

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

        post_commit_backfill_contest_id: int | None = None
        post_commit_backfill_force: bool = False
        post_commit_recompute_single: tuple[int, int, int | None] | None = None
        if submission.context_type == "contest":
            db.flush()
            if submission.context_id is not None:
                cid = int(submission.context_id)
                contest_stmt = (
                    select(Contest)
                    .where(Contest.id == cid)
                    .execution_options(populate_existing=True)
                )
                if is_mysql_session(db):
                    contest_stmt = contest_stmt.with_for_update()
                contest_row = db.execute(contest_stmt).scalar_one_or_none()

                if (
                    rejudge
                    and contest_row is not None
                    and contest_row.status == ContestStatus.FINALIZED.value
                ):
                    post_commit_recompute_single = (
                        int(submission.problem_id),
                        int(submission.user_id),
                        submission.org_id,
                    )
                    remaining_pending = int(
                        db.execute(
                            select(func.count(Submission.id)).where(
                                Submission.context_type == "contest",
                                Submission.context_id == cid,
                                Submission.is_terminal.is_(False),
                            )
                        ).scalar_one()
                    )
                    if remaining_pending == 0:
                        from app.modules.contests.lifecycle import finalize_contest_in_db

                        post_commit_contest_id = cid
                        changed, part_uids = finalize_contest_in_db(
                            db,
                            contest_id=cid,
                            now=finished_at,
                            force_recompute=True,
                            contest_already_locked=True,
                            backfill_counters=False,
                        )
                        if changed:
                            post_commit_extra_user_ids = part_uids
                            post_commit_backfill_contest_id = cid
                            post_commit_backfill_force = True
                            post_commit_recompute_single = None
                else:
                    post_commit_contest_id = cid
                    refresh_contest_participant_score(
                        db,
                        contest_id=cid,
                        user_id=submission.user_id,
                        now=finished_at,
                        bump_standings_version=True,
                    )
                    if (
                        rejudge
                        and contest_row is not None
                        and contest_row.status == ContestStatus.ENDED.value
                    ):
                        remaining_pending = int(
                            db.execute(
                                select(func.count(Submission.id)).where(
                                    Submission.context_type == "contest",
                                    Submission.context_id == cid,
                                    Submission.is_terminal.is_(False),
                                )
                            ).scalar_one()
                        )
                        if remaining_pending == 0:
                            from app.modules.contests.lifecycle import finalize_contest_in_db

                            changed, part_uids = finalize_contest_in_db(
                                db,
                                contest_id=cid,
                                now=finished_at,
                                force_recompute=False,
                                contest_already_locked=True,
                                backfill_counters=False,
                            )
                            if changed:
                                post_commit_extra_user_ids = part_uids
                                post_commit_backfill_contest_id = cid
                                post_commit_backfill_force = True
                                post_commit_recompute_single = None
        elif rejudge:
            db.flush()
            post_commit_recompute_single = (
                int(submission.problem_id),
                int(submission.user_id),
                submission.org_id,
            )
        else:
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
        post_commit_problem_id = submission.problem_id
        if detail is not None:
            detail_response = submission_to_detail(submission, detail)
            post_commit_payload = {
                "event": "result",
                "data": detail_response.model_dump(mode="json"),
            }

        db.commit()

        if post_commit_backfill_contest_id is not None:
            from app.modules.contests.lifecycle import backfill_contest_problem_counters

            backfill_contest_problem_counters(
                db,
                contest_id=post_commit_backfill_contest_id,
                now=finished_at,
                force_recompute=post_commit_backfill_force,
            )
        elif post_commit_recompute_single is not None:
            b_pid, b_uid, b_org = post_commit_recompute_single
            bind = db.get_bind()
            if bind is not None and bind.dialect.name == "mysql":
                db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            recompute_problem_and_user_status(
                db,
                problem_id=b_pid,
                user_ids=[b_uid],
                fallback_org_by_user={b_uid: b_org},
                now=finished_at,
            )
            db.commit()

        logger.info(
            "submission terminal result persisted",
            extra={
                "submission_id": post_commit_submission_id,
                "judge_job_id": event.job_id,
                "user_id": post_commit_user_id,
                "problem_id": post_commit_problem_id,
                "verdict": verdict,
                "raw_score": raw_score,
                "max_score": max_score,
                "time_ms": time_ms,
                "memory_kb": memory_kb,
                "passed_cases": passed_cases,
                "total_cases": total_cases,
            },
        )

    _release_org_slot_safely(
        redis_cache,
        job_id=event.job_id,
        org_id=post_commit_org_id,
        rejudge=rejudge,
    )
    record_judge_verdict_metric(redis_cache, verdict)

    if post_commit_contest_id is not None:
        refresh_contest_standings_cache_from_factory(
            session_factory,
            redis_cache,
            post_commit_contest_id,
        )

    users_to_invalidate: list[int] = []
    if post_commit_user_id is not None:
        users_to_invalidate.append(post_commit_user_id)
    if post_commit_extra_user_ids:
        users_to_invalidate.extend(post_commit_extra_user_ids)
    unique_invalidate = list(dict.fromkeys(users_to_invalidate))
    if len(unique_invalidate) > 1:
        try:
            invalidate_profile_analytics_cache_many(redis_cache, unique_invalidate)
        except Exception:
            logger.warning(
                "failed to batch-invalidate profile analytics cache after contest rejudge",
                extra={"contest_id": post_commit_contest_id},
            )
    elif len(unique_invalidate) == 1:
        try:
            invalidate_profile_analytics_cache(redis_cache, unique_invalidate[0])
        except Exception:
            logger.warning(
                "failed to invalidate profile analytics cache after submission finish",
                extra={"user_id": unique_invalidate[0]},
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
    *,
    settings: Settings | None = None,
    clock: ClockFn | None = None,
) -> ResultHandler:
    def _handle(event: JudgeResultEvent) -> None:
        apply_submission_result(
            session_factory,
            redis_cache,
            event,
            settings=settings,
            clock=clock,
        )

    return _handle
