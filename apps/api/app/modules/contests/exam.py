from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

from redis import Redis
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session, selectinload

from app.core.clock import normalize_utc_naive
from app.models.classroom import Classroom, ClassStudent
from app.models.contest import Contest, ContestParticipant, ContestTargetClass
from app.models.org_user import User, utc_now
from app.modules.audit.recorder import emit_post_commit_audit, stage_audit_event
from app.modules.auth.audit import AuditEvent, AuditRecorder
from app.modules.auth.errors import ApiError
from app.modules.auth.sessions import (
    SessionRecord,
    ensure_session_record,
    get_session,
    revoke_all_user_sessions,
)
from app.modules.auth.types import AuthContext, Role
from app.modules.contests.scoring import (
    ContestStatus,
    EnrolledVia,
    EnrollmentMode,
    ParticipationStatus,
)
from app.modules.orgs.quotas import is_mysql_session

logger = logging.getLogger(__name__)


def _is_missing_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "1146" in msg or "no such table" in msg or "doesn't exist" in msg


def session_prefix(session_id: str | None) -> str | None:
    if not session_id:
        return None
    cleaned = session_id.strip()
    if not cleaned:
        return None
    return cleaned[:8]


def _normalize_ip(ip_address: str | None) -> str | None:
    if not isinstance(ip_address, str):
        return None
    cleaned = ip_address.strip()
    if not cleaned:
        return None
    return cleaned[:64]


def _iso_utc(value: dt.datetime) -> str:
    return f"{normalize_utc_naive(value).isoformat()}Z"


def parse_proctor_alerts(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    parsed: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        switched_at = str(item.get("switched_at") or "").strip()
        if not switched_at:
            continue
        ack_by_raw = item.get("acknowledged_by")
        ack_by = int(ack_by_raw) if isinstance(ack_by_raw, int) else None
        ack_at_raw = item.get("acknowledged_at")
        ack_at = str(ack_at_raw) if isinstance(ack_at_raw, str) and ack_at_raw.strip() else None
        parsed.append(
            {
                "switched_at": switched_at,
                "old_ip": _normalize_ip(item.get("old_ip")),
                "new_ip": _normalize_ip(item.get("new_ip")),
                "old_session_prefix": (
                    str(item["old_session_prefix"])[:16]
                    if isinstance(item.get("old_session_prefix"), str) and item["old_session_prefix"]
                    else None
                ),
                "new_session_prefix": (
                    str(item["new_session_prefix"])[:16]
                    if isinstance(item.get("new_session_prefix"), str) and item["new_session_prefix"]
                    else None
                ),
                "acknowledged_by": ack_by,
                "acknowledged_at": ack_at,
            }
        )
    return parsed


def count_unacknowledged_alerts(raw_items: Any) -> int:
    return sum(1 for item in parse_proctor_alerts(raw_items) if item["acknowledged_at"] is None)


@dataclass(frozen=True)
class ActiveExamLockInfo:
    contest_id: int
    contest_title: str
    scoring_mode: str
    start_at: dt.datetime
    end_at: dt.datetime
    lock_workspace_tree: bool
    single_device_lock: bool
    enrolled_via: EnrolledVia


@dataclass(frozen=True)
class ExamSessionBindResult:
    session_bound: bool
    handover_detected: bool
    revoked_other_sessions: int
    active_exam_ip: str | None


def _student_class_ids(db: Session, *, org_id: int, student_id: int) -> set[int]:
    rows = (
        db.execute(
            select(ClassStudent.class_id)
            .join(Classroom, Classroom.id == ClassStudent.class_id)
            .where(
                ClassStudent.org_id == org_id,
                Classroom.org_id == org_id,
                ClassStudent.student_id == student_id,
            )
        )
        .scalars()
        .all()
    )
    return {int(cid) for cid in rows}


def _resolve_enrolled_via_for_student(
    contest: Contest,
    *,
    student_class_ids: set[int],
    participant: ContestParticipant | None,
) -> EnrolledVia | None:
    if contest.enrollment_mode == EnrollmentMode.WHITELIST.value:
        if participant is not None:
            return EnrolledVia(participant.enrolled_via)
        return None
    if contest.enrollment_mode == EnrollmentMode.CLASSES.value:
        target_class_ids = {int(tc.class_id) for tc in contest.target_classes}
        if target_class_ids & student_class_ids:
            return (
                EnrolledVia(participant.enrolled_via)
                if participant is not None
                else EnrolledVia.CLASS
            )
        if participant is not None and participant.enrolled_via == EnrolledVia.WHITELIST.value:
            return EnrolledVia.WHITELIST
        return None
    if participant is not None:
        return EnrolledVia(participant.enrolled_via)
    return None


def get_active_student_exam_locks(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime | None = None,
    require_workspace_lock: bool = False,
    require_single_device_lock: bool = False,
) -> list[ActiveExamLockInfo]:
    if ctx.actor_user.role != Role.STUDENT or ctx.actor_user.org_id is None:
        return []

    now = normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())
    org_id = int(ctx.actor_user.org_id)
    filters: list[Any] = [
        Contest.org_id == org_id,
        Contest.is_exam_mode.is_(True),
        Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
        Contest.start_at <= now,
        Contest.end_at > now,
    ]
    if require_workspace_lock:
        filters.append(Contest.lock_workspace_tree.is_(True))
    if require_single_device_lock:
        filters.append(Contest.single_device_lock.is_(True))

    try:
        contests = (
            db.execute(
                select(Contest)
                .options(selectinload(Contest.target_classes))
                .where(*filters)
                .order_by(Contest.end_at.desc(), Contest.id.asc())
            )
            .scalars()
            .all()
        )
    except (OperationalError, ProgrammingError) as exc:
        if _is_missing_table_error(exc):
            return []
        raise

    if not contests:
        return []

    contest_ids = [int(c.id) for c in contests]
    participants = (
        db.execute(
            select(ContestParticipant).where(
                ContestParticipant.contest_id.in_(contest_ids),
                ContestParticipant.user_id == ctx.actor_user.id,
            )
        )
        .scalars()
        .all()
    )
    part_by_cid = {int(p.contest_id): p for p in participants}
    needs_classes = any(c.enrollment_mode == EnrollmentMode.CLASSES.value for c in contests)
    student_cids = (
        _student_class_ids(db, org_id=org_id, student_id=ctx.actor_user.id)
        if needs_classes
        else set()
    )

    active_locks: list[ActiveExamLockInfo] = []
    for contest in contests:
        via = _resolve_enrolled_via_for_student(
            contest,
            student_class_ids=student_cids,
            participant=part_by_cid.get(int(contest.id)),
        )
        if via is None:
            continue
        active_locks.append(
            ActiveExamLockInfo(
                contest_id=int(contest.id),
                contest_title=contest.title,
                scoring_mode=str(contest.scoring_mode),
                start_at=contest.start_at,
                end_at=contest.end_at,
                lock_workspace_tree=bool(contest.lock_workspace_tree),
                single_device_lock=bool(contest.single_device_lock),
                enrolled_via=via,
            )
        )
    return active_locks


def get_active_student_exam_lock(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime | None = None,
    require_workspace_lock: bool = True,
) -> ActiveExamLockInfo | None:
    locks = get_active_student_exam_locks(
        db,
        ctx,
        now_utc=now_utc,
        require_workspace_lock=require_workspace_lock,
    )
    if not locks:
        return None
    if not require_workspace_lock:
        locked_first = next((item for item in locks if item.lock_workspace_tree), None)
        if locked_first is not None:
            return locked_first
    return locks[0]


def enforce_workspace_not_exam_locked(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime | None = None,
) -> None:
    lock = get_active_student_exam_lock(
        db,
        ctx,
        now_utc=now_utc,
        require_workspace_lock=True,
    )
    if lock is not None:
        raise ApiError(
            403,
            "EXAM_MODE_WORKSPACE_LOCKED",
            f"Coding Workspace is locked during Exam Mode contest '{lock.contest_title}'",
            extra={
                "contest_id": lock.contest_id,
                "contest_title": lock.contest_title,
                "end_at": _iso_utc(lock.end_at),
            },
        )


def _ensure_participant_row_exists(
    db: Session,
    *,
    contest_id: int,
    org_id: int,
    user_id: int,
    enrolled_via: EnrolledVia,
    now: dt.datetime,
) -> None:
    if is_mysql_session(db):
        stmt = (
            mysql_insert(ContestParticipant)
            .values(
                contest_id=contest_id,
                org_id=org_id,
                user_id=user_id,
                enrolled_via=enrolled_via.value,
                participation_status=ParticipationStatus.ENROLLED.value,
                proctor_alerts_json=[],
                problem_states_json={},
                joined_at=now,
                updated_at=now,
            )
            .prefix_with("IGNORE")
        )
        db.execute(stmt)
        db.flush()
        return

    existing = db.execute(
        select(ContestParticipant.id).where(
            ContestParticipant.contest_id == contest_id,
            ContestParticipant.user_id == user_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        try:
            with db.begin_nested():
                db.add(
                    ContestParticipant(
                        contest_id=contest_id,
                        org_id=org_id,
                        user_id=user_id,
                        enrolled_via=enrolled_via.value,
                        participation_status=ParticipationStatus.ENROLLED.value,
                        proctor_alerts_json=[],
                        problem_states_json={},
                        joined_at=now,
                        updated_at=now,
                    )
                )
                db.flush()
        except IntegrityError:
            pass


def _build_handover_alert(
    *,
    now: dt.datetime,
    old_ip: str | None,
    new_ip: str | None,
    old_session_id: str | None,
    new_session_id: str,
) -> dict[str, Any]:
    return {
        "switched_at": _iso_utc(now),
        "old_ip": _normalize_ip(old_ip),
        "new_ip": _normalize_ip(new_ip),
        "old_session_prefix": session_prefix(old_session_id),
        "new_session_prefix": session_prefix(new_session_id),
        "acknowledged_by": None,
        "acknowledged_at": None,
    }


def _build_handover_audit_event(
    *,
    contest_id: int,
    org_id: int,
    user_id: int,
    username: str,
    user_role: str,
    alert: dict[str, Any],
) -> AuditEvent:
    return AuditEvent(
        event_type="contest.exam_device_handover",
        actor_user_id=user_id,
        actor_username=username,
        actor_role=user_role,
        target_org_id=org_id,
        resource_type="contest",
        resource_id=str(contest_id),
        metadata={
            "contest_id": contest_id,
            "user_id": user_id,
            "username": username,
            "switched_at": alert["switched_at"],
            "old_ip": alert["old_ip"],
            "new_ip": alert["new_ip"],
            "old_session_prefix": alert["old_session_prefix"],
            "new_session_prefix": alert["new_session_prefix"],
        },
    )


def ensure_student_exam_session_bound(
    db: Session,
    *,
    redis_cache: Redis | None,
    ctx: AuthContext,
    contest: Contest,
    enrolled_via: EnrolledVia,
    client_ip: str | None,
    now_utc: dt.datetime,
    audit_recorder: AuditRecorder | None = None,
) -> ExamSessionBindResult:
    now = normalize_utc_naive(now_utc)
    if (
        ctx.actor_user.role != Role.STUDENT
        or not bool(contest.is_exam_mode)
        or not bool(contest.single_device_lock)
        or contest.status not in (ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)
        or not (contest.start_at <= now < contest.end_at)
        or not ctx.session_id
    ):
        return ExamSessionBindResult(
            session_bound=False,
            handover_detected=False,
            revoked_other_sessions=0,
            active_exam_ip=None,
        )

    current_sid = ctx.session_id
    _ensure_participant_row_exists(
        db,
        contest_id=contest.id,
        org_id=contest.org_id,
        user_id=ctx.actor_user.id,
        enrolled_via=enrolled_via,
        now=now,
    )

    stmt = (
        select(ContestParticipant)
        .where(
            ContestParticipant.contest_id == contest.id,
            ContestParticipant.user_id == ctx.actor_user.id,
        )
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    participant = db.execute(stmt).scalar_one()

    current_session_rec: SessionRecord | None = None
    if redis_cache is not None:
        current_session_rec = get_session(redis_cache, current_sid)
        if current_session_rec is None:
            db.rollback()
            raise ApiError(401, "UNAUTHENTICATED", "Session expired or invalid")

    effective_ip = _normalize_ip(client_ip) or (
        current_session_rec.ip_address if current_session_rec is not None else None
    )

    if participant.active_exam_session_id is None:
        participant.active_exam_session_id = current_sid
        participant.active_exam_ip = effective_ip
        participant.updated_at = now
        db.commit()
        revoked = (
            revoke_all_user_sessions(
                redis_cache,
                ctx.actor_user.id,
                keep_session_id=current_sid,
            )
            if redis_cache is not None
            else 0
        )
        return ExamSessionBindResult(
            session_bound=True,
            handover_detected=False,
            revoked_other_sessions=revoked,
            active_exam_ip=effective_ip,
        )

    if participant.active_exam_session_id == current_sid:
        if participant.active_exam_ip is None and effective_ip is not None:
            participant.active_exam_ip = effective_ip
            participant.updated_at = now
            db.commit()
        else:
            db.rollback()
        return ExamSessionBindResult(
            session_bound=True,
            handover_detected=False,
            revoked_other_sessions=0,
            active_exam_ip=participant.active_exam_ip,
        )

    old_sid = participant.active_exam_session_id
    old_ip = _normalize_ip(participant.active_exam_ip)
    if old_ip is None and redis_cache is not None and old_sid:
        old_rec = get_session(redis_cache, old_sid)
        if old_rec is not None:
            old_ip = old_rec.ip_address

    alert = _build_handover_alert(
        now=now,
        old_ip=old_ip,
        new_ip=effective_ip,
        old_session_id=old_sid,
        new_session_id=current_sid,
    )
    participant.proctor_alerts_json = [
        *list(participant.proctor_alerts_json or []),
        alert,
    ]
    participant.active_exam_session_id = current_sid
    participant.active_exam_ip = effective_ip
    participant.updated_at = now

    audit_event = _build_handover_audit_event(
        contest_id=contest.id,
        org_id=contest.org_id,
        user_id=ctx.actor_user.id,
        username=ctx.actor_user.username,
        user_role=ctx.actor_user.role.value,
        alert=alert,
    )
    stage_audit_event(db, audit_event, audit_recorder=audit_recorder)
    db.commit()

    from app.modules.profiles.cache import invalidate_profile_analytics_cache

    invalidate_profile_analytics_cache(redis_cache, ctx.actor_user.id)
    revoked = (
        revoke_all_user_sessions(
            redis_cache,
            ctx.actor_user.id,
            keep_session_id=current_sid,
        )
        if redis_cache is not None
        else 0
    )
    if audit_recorder is not None:
        emit_post_commit_audit(audit_recorder, audit_event)

    return ExamSessionBindResult(
        session_bound=True,
        handover_detected=True,
        revoked_other_sessions=revoked,
        active_exam_ip=effective_ip,
    )


def handle_student_login_exam_handover(
    db: Session,
    *,
    redis_cache: Redis,
    user: User,
    new_session: SessionRecord,
    now_utc: dt.datetime,
    session_ttl_seconds: int = 7 * 24 * 60 * 60,
    audit_recorder: AuditRecorder | None = None,
) -> int:
    if user.role != Role.STUDENT.value or user.org_id is None:
        return 0

    now = normalize_utc_naive(now_utc)
    org_id = int(user.org_id)
    if is_mysql_session(db):
        db.execute(select(User.id).where(User.id == user.id).with_for_update()).scalar_one_or_none()
    try:
        candidate_ids = [
            int(pid)
            for pid in db.execute(
                select(ContestParticipant.id)
                .join(Contest, Contest.id == ContestParticipant.contest_id)
                .where(
                    ContestParticipant.user_id == user.id,
                    ContestParticipant.org_id == org_id,
                    ContestParticipant.active_exam_session_id.is_not(None),
                    Contest.org_id == org_id,
                    Contest.is_exam_mode.is_(True),
                    Contest.single_device_lock.is_(True),
                    Contest.status.in_((ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)),
                    Contest.start_at <= now,
                    Contest.end_at > now,
                )
                .order_by(ContestParticipant.id.asc())
            )
            .scalars()
            .all()
        ]
    except (OperationalError, ProgrammingError) as exc:
        if _is_missing_table_error(exc):
            return 0
        raise

    if not candidate_ids:
        return 0

    lock_stmt = (
        select(ContestParticipant)
        .where(ContestParticipant.id.in_(candidate_ids))
        .order_by(ContestParticipant.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        lock_stmt = lock_stmt.with_for_update()
    participants = db.execute(lock_stmt).scalars().all()
    if not participants:
        db.rollback()
        return 0

    contest_ids = sorted({int(p.contest_id) for p in participants})
    contests = (
        db.execute(
            select(Contest)
            .options(selectinload(Contest.target_classes))
            .where(Contest.id.in_(contest_ids))
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    contest_by_id = {int(c.id): c for c in contests}

    needs_classes = any(
        c.enrollment_mode == EnrollmentMode.CLASSES.value for c in contests
    )
    student_cids = (
        _student_class_ids(db, org_id=org_id, student_id=user.id)
        if needs_classes
        else set()
    )

    staged_events: list[AuditEvent] = []
    handover_count = 0

    for participant in participants:
        contest = contest_by_id.get(int(participant.contest_id))
        if (
            contest is None
            or not bool(contest.is_exam_mode)
            or not bool(contest.single_device_lock)
            or contest.status not in (ContestStatus.SCHEDULED.value, ContestStatus.RUNNING.value)
            or not (contest.start_at <= now < contest.end_at)
        ):
            continue
        via = _resolve_enrolled_via_for_student(
            contest,
            student_class_ids=student_cids,
            participant=participant,
        )
        if via is None:
            continue
        old_sid = participant.active_exam_session_id
        if not old_sid or old_sid == new_session.session_id:
            continue

        old_ip = _normalize_ip(participant.active_exam_ip)
        if old_ip is None:
            old_rec = get_session(redis_cache, old_sid)
            if old_rec is not None:
                old_ip = old_rec.ip_address

        alert = _build_handover_alert(
            now=now,
            old_ip=old_ip,
            new_ip=new_session.ip_address,
            old_session_id=old_sid,
            new_session_id=new_session.session_id,
        )
        participant.proctor_alerts_json = [
            *list(participant.proctor_alerts_json or []),
            alert,
        ]
        participant.active_exam_session_id = new_session.session_id
        participant.active_exam_ip = new_session.ip_address
        participant.updated_at = now

        event = _build_handover_audit_event(
            contest_id=contest.id,
            org_id=contest.org_id,
            user_id=user.id,
            username=user.username,
            user_role=user.role,
            alert=alert,
        )
        stage_audit_event(db, event, audit_recorder=audit_recorder)
        staged_events.append(event)
        handover_count += 1

    if handover_count == 0:
        db.rollback()
        return 0

    ensure_session_record(redis_cache, new_session, session_ttl_seconds)
    revoke_all_user_sessions(
        redis_cache,
        user.id,
        keep_session_id=new_session.session_id,
    )
    db.commit()
    from app.modules.profiles.cache import invalidate_profile_analytics_cache

    invalidate_profile_analytics_cache(redis_cache, user.id)
    if audit_recorder is not None:
        for event in staged_events:
            emit_post_commit_audit(audit_recorder, event)

    return handover_count


def rotate_active_exam_session_id(
    db: Session,
    *,
    user_id: int,
    old_session_id: str,
    new_session_id: str,
    new_ip: str | None,
    now_utc: dt.datetime,
) -> None:
    if not old_session_id or old_session_id == new_session_id:
        return
    now = normalize_utc_naive(now_utc)
    try:
        stmt = (
            select(ContestParticipant)
            .where(
                ContestParticipant.user_id == user_id,
                ContestParticipant.active_exam_session_id == old_session_id,
            )
            .order_by(ContestParticipant.id.asc())
            .execution_options(populate_existing=True)
        )
        if is_mysql_session(db):
            stmt = stmt.with_for_update()
        rows = db.execute(stmt).scalars().all()
    except (OperationalError, ProgrammingError) as exc:
        if _is_missing_table_error(exc):
            return
        raise
    if not rows:
        return
    normalized_ip = _normalize_ip(new_ip)
    for row in rows:
        row.active_exam_session_id = new_session_id
        if normalized_ip is not None:
            row.active_exam_ip = normalized_ip
        row.updated_at = now
    db.commit()
