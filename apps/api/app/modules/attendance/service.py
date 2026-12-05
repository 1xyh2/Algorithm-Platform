from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterator, Sequence

from redis import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.attendance import (
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    UserDailyCheckin,
)
from app.models.classroom import Classroom, ClassStudent
from app.models.live_session import LiveSession
from app.models.org_user import Organization, User, utc_now
from app.modules.attendance.domain import (
    AttendanceRecordStatus,
    AttendanceSessionStatus,
    CsvSessionColumn,
    CsvStudentAttendanceRow,
    DailyFortune,
    as_aware_utc,
    compute_attendance_rate,
    compute_daily_checkin_streak,
    compute_daily_fortune,
    generate_checkin_code,
    iter_attendance_matrix_csv,
    resolve_local_date,
    resolve_timezone,
    verify_checkin_code,
)
from app.modules.attendance.schemas import (
    ActiveAttendanceSessionResponse,
    AttendanceAuditLogResponse,
    AttendanceCountsResponse,
    AttendanceOverrideResponse,
    AttendanceRecordResponse,
    AttendanceSessionDetailResponse,
    AttendanceSessionSummaryResponse,
    ClassAttendanceSummaryResponse,
    DailyCheckinActionResponse,
    DailyCheckinStatusResponse,
    DailyFortuneResponse,
    FortuneAdviceItemResponse,
    StudentAttendanceSummaryItem,
    StudentCheckinResponse,
)
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import assert_same_org_or_404
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, Role, UserStatus
from app.modules.orgs.schemas import ClassStatus
from app.modules.orgs.service import get_authorized_teach_class
from app.modules.profiles.cache import (
    invalidate_profile_analytics_cache as _invalidate_profile_analytics_cache,
)
from app.modules.profiles.cache import (
    invalidate_profile_analytics_cache_many as _invalidate_profile_analytics_cache_many,
)


def _fortune_to_response(fortune: DailyFortune) -> DailyFortuneResponse:
    return DailyFortuneResponse(
        level=fortune.level,
        good=[FortuneAdviceItemResponse(title=item.title, detail=item.detail) for item in fortune.good],
        bad=[FortuneAdviceItemResponse(title=item.title, detail=item.detail) for item in fortune.bad],
    )


def _resolve_user_timezone(db: Session, ctx: AuthContext) -> str:
    if ctx.acting_org is not None:
        tz_name, _ = resolve_timezone(ctx.acting_org.timezone)
        return tz_name
    if ctx.actor_user.org_id is not None:
        org = db.get(Organization, ctx.actor_user.org_id)
        if org is not None:
            tz_name, _ = resolve_timezone(org.timezone)
            return tz_name
    tz_name, _ = resolve_timezone(None)
    return tz_name


def get_daily_checkin_status(
    db: Session,
    *,
    ctx: AuthContext,
    fortune_secret_salt: str,
    now_utc: dt.datetime | None = None,
) -> DailyCheckinStatusResponse:
    tz_name = _resolve_user_timezone(db, ctx)
    effective_now = now_utc or utc_now()
    today_local = resolve_local_date(effective_now, tz_name)

    rows = (
        db.execute(
            select(UserDailyCheckin.checkin_date, UserDailyCheckin.created_at)
            .where(UserDailyCheckin.user_id == ctx.actor_user.id)
            .order_by(UserDailyCheckin.checkin_date.desc())
        )
        .all()
    )
    dates = [row[0] for row in rows]
    checked_in_at = next((row[1] for row in rows if row[0] == today_local), None)
    streak, checked_in_today = compute_daily_checkin_streak(dates, today_local)

    fortune_resp: DailyFortuneResponse | None = None
    if checked_in_today:
        fortune_resp = _fortune_to_response(
            compute_daily_fortune(ctx.actor_user.id, today_local, fortune_secret_salt)
        )

    return DailyCheckinStatusResponse(
        checked_in=checked_in_today,
        checkin_date=today_local,
        timezone=tz_name,
        streak=streak,
        total_checkins=len(dates),
        checked_in_at=checked_in_at,
        fortune=fortune_resp,
    )


def perform_daily_checkin(
    db: Session,
    *,
    ctx: AuthContext,
    fortune_secret_salt: str,
    now_utc: dt.datetime | None = None,
    redis_cache: Redis | None = None,
) -> DailyCheckinActionResponse:
    tz_name = _resolve_user_timezone(db, ctx)
    effective_now = now_utc or utc_now()
    today_local = resolve_local_date(effective_now, tz_name)

    existing = db.execute(
        select(UserDailyCheckin).where(
            UserDailyCheckin.user_id == ctx.actor_user.id,
            UserDailyCheckin.checkin_date == today_local,
        )
    ).scalar_one_or_none()

    already_checked_in = existing is not None
    if not already_checked_in:
        entry = UserDailyCheckin(
            user_id=ctx.actor_user.id,
            checkin_date=today_local,
            created_at=effective_now.replace(tzinfo=None)
            if effective_now.tzinfo is None
            else effective_now.astimezone(dt.timezone.utc).replace(tzinfo=None),
        )
        db.add(entry)
        try:
            db.commit()
            _invalidate_profile_analytics_cache(redis_cache, ctx.actor_user.id)
        except IntegrityError:
            db.rollback()
            already_checked_in = True

    status_resp = get_daily_checkin_status(
        db,
        ctx=ctx,
        fortune_secret_salt=fortune_secret_salt,
        now_utc=effective_now,
    )
    return DailyCheckinActionResponse(
        **status_resp.model_dump(),
        already_checked_in=already_checked_in,
    )


def _naive_utc(value: dt.datetime | None = None) -> dt.datetime:
    if value is None:
        return utc_now()
    if value.tzinfo is None:
        return value
    return value.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _is_session_window_active(session: AttendanceSession, now_utc: dt.datetime) -> bool:
    return (
        session.status == AttendanceSessionStatus.OPEN.value
        and now_utc <= session.late_until
    )


def _counts_from_statuses(statuses: Sequence[str]) -> AttendanceCountsResponse:
    present = sum(1 for st in statuses if st == AttendanceRecordStatus.PRESENT.value)
    late = sum(1 for st in statuses if st == AttendanceRecordStatus.LATE.value)
    excused = sum(1 for st in statuses if st == AttendanceRecordStatus.EXCUSED.value)
    absent = sum(1 for st in statuses if st == AttendanceRecordStatus.ABSENT.value)
    return AttendanceCountsResponse(
        present=present,
        late=late,
        excused=excused,
        absent=absent,
        total_students=present + late + excused + absent,
        attendance_rate=compute_attendance_rate(
            present=present,
            late=late,
            excused=excused,
            absent=absent,
        ),
    )


def _build_session_summary(
    session: AttendanceSession,
    *,
    class_name: str,
    statuses: Sequence[str],
    now_utc: dt.datetime,
) -> AttendanceSessionSummaryResponse:
    return AttendanceSessionSummaryResponse(
        id=session.id,
        org_id=session.org_id,
        class_id=session.class_id,
        class_name=class_name,
        created_by=session.created_by,
        live_session_id=session.live_session_id,
        title=session.title,
        checkin_code=session.checkin_code,
        status=AttendanceSessionStatus(session.status),
        is_active_window=_is_session_window_active(session, now_utc),
        opens_at=session.opens_at,
        closes_at=session.closes_at,
        late_until=session.late_until,
        closed_at=session.closed_at,
        counts=_counts_from_statuses(statuses),
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


def _build_session_detail(
    db: Session,
    session: AttendanceSession,
    *,
    class_name: str,
    now_utc: dt.datetime,
) -> AttendanceSessionDetailResponse:
    rows = db.execute(
        select(AttendanceRecord, User)
        .join(User, User.id == AttendanceRecord.student_id)
        .where(AttendanceRecord.session_id == session.id)
        .order_by(User.username.asc(), AttendanceRecord.student_id.asc())
    ).all()

    updater_ids = {rec.updated_by for rec, _ in rows if rec.updated_by is not None}
    updater_usernames: dict[int, str] = {}
    if updater_ids:
        updater_rows = db.execute(
            select(User.id, User.username).where(User.id.in_(updater_ids))
        ).all()
        updater_usernames = {uid: uname for uid, uname in updater_rows}

    records = [
        AttendanceRecordResponse(
            id=rec.id,
            session_id=rec.session_id,
            student_id=rec.student_id,
            username=student.username,
            display_name=student.display_name,
            student_status=UserStatus(student.status),
            status=AttendanceRecordStatus(rec.status),
            checked_in_at=rec.checked_in_at,
            note=rec.note,
            updated_by=rec.updated_by,
            updated_by_username=(
                updater_usernames.get(rec.updated_by) if rec.updated_by is not None else None
            ),
            updated_at=rec.updated_at,
        )
        for rec, student in rows
    ]
    summary = _build_session_summary(
        session,
        class_name=class_name,
        statuses=[rec.status for rec, _ in rows],
        now_utc=now_utc,
    )
    return AttendanceSessionDetailResponse(**summary.model_dump(), records=records)


def _get_attendance_session(
    db: Session,
    session_id: int,
    *,
    for_update: bool = False,
) -> AttendanceSession | None:
    if not for_update:
        return db.get(AttendanceSession, session_id)
    return db.execute(
        select(AttendanceSession)
        .where(AttendanceSession.id == session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def get_authorized_teach_session(
    db: Session,
    scoped: OrgScopedAuthContext,
    session_id: int,
    *,
    for_update: bool = False,
) -> tuple[AttendanceSession, Classroom]:
    session = _get_attendance_session(db, session_id, for_update=for_update)
    if session is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(session.org_id, scoped.org_id)
    cls = get_authorized_teach_class(db, scoped, session.class_id)
    return session, cls


def create_attendance_session(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    class_id: int,
    title: str | None,
    duration_minutes: int,
    late_grace_minutes: int,
    live_session_id: int | None = None,
    commit: bool = True,
    now_utc: dt.datetime | None = None,
    redis_cache: Redis | None = None,
) -> AttendanceSessionDetailResponse:
    cls = get_authorized_teach_class(db, scoped, class_id)
    if cls.status != ClassStatus.ACTIVE.value:
        raise ApiError(400, "CLASS_ARCHIVED", "Cannot start attendance in an archived class")

    resolved_live_session_id: int | None = None
    if live_session_id is not None:
        live_sess = db.get(LiveSession, live_session_id)
        if live_sess is None or live_sess.org_id != scoped.org_id:
            raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
        if live_sess.class_id != cls.id:
            raise ApiError(
                400,
                "LIVE_SESSION_CLASS_MISMATCH",
                "Live session does not belong to this class",
            )
        if live_sess.status != "active":
            raise ApiError(
                409,
                "LIVE_SESSION_ENDED",
                "Cannot link attendance to an ended live session",
            )
        resolved_live_session_id = live_sess.id

    clean_title = title.strip() if title is not None else None
    if clean_title == "":
        clean_title = None

    opens_at = _naive_utc(now_utc)
    closes_at = opens_at + dt.timedelta(minutes=duration_minutes)
    late_until = closes_at + dt.timedelta(minutes=late_grace_minutes)

    session = AttendanceSession(
        org_id=scoped.org_id,
        class_id=cls.id,
        created_by=scoped.actor_user.id,
        live_session_id=resolved_live_session_id,
        title=clean_title,
        checkin_code=generate_checkin_code(6),
        status=AttendanceSessionStatus.OPEN.value,
        opens_at=opens_at,
        closes_at=closes_at,
        late_until=late_until,
    )
    db.add(session)
    db.flush()

    active_student_ids = (
        db.execute(
            select(ClassStudent.student_id)
            .join(User, User.id == ClassStudent.student_id)
            .where(
                ClassStudent.class_id == cls.id,
                ClassStudent.org_id == scoped.org_id,
                User.org_id == scoped.org_id,
                User.role == Role.STUDENT.value,
                User.status == UserStatus.ACTIVE.value,
            )
            .order_by(ClassStudent.student_id.asc())
        )
        .scalars()
        .all()
    )

    for student_id in active_student_ids:
        db.add(
            AttendanceRecord(
                org_id=scoped.org_id,
                session_id=session.id,
                student_id=student_id,
                status=AttendanceRecordStatus.ABSENT.value,
            )
        )

    if commit:
        db.commit()
        db.refresh(session)
    else:
        db.flush()
    _invalidate_profile_analytics_cache_many(redis_cache, active_student_ids)
    return _build_session_detail(db, session, class_name=cls.name, now_utc=opens_at)


def list_class_attendance_sessions(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    class_id: int,
    now_utc: dt.datetime | None = None,
) -> list[AttendanceSessionSummaryResponse]:
    cls = get_authorized_teach_class(db, scoped, class_id)
    effective_now = _naive_utc(now_utc)

    sessions = (
        db.execute(
            select(AttendanceSession)
            .where(
                AttendanceSession.org_id == scoped.org_id,
                AttendanceSession.class_id == cls.id,
            )
            .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
        )
        .scalars()
        .all()
    )
    if not sessions:
        return []

    session_ids = [s.id for s in sessions]
    status_rows = db.execute(
        select(AttendanceRecord.session_id, AttendanceRecord.status).where(
            AttendanceRecord.session_id.in_(session_ids)
        )
    ).all()
    statuses_by_session: dict[int, list[str]] = defaultdict(list)
    for sid, st in status_rows:
        statuses_by_session[sid].append(st)

    return [
        _build_session_summary(
            s,
            class_name=cls.name,
            statuses=statuses_by_session.get(s.id, []),
            now_utc=effective_now,
        )
        for s in sessions
    ]


def get_attendance_session_detail(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    session_id: int,
    now_utc: dt.datetime | None = None,
) -> AttendanceSessionDetailResponse:
    session, cls = get_authorized_teach_session(db, scoped, session_id)
    return _build_session_detail(db, session, class_name=cls.name, now_utc=_naive_utc(now_utc))


def close_attendance_session(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    session_id: int,
    now_utc: dt.datetime | None = None,
) -> AttendanceSessionDetailResponse:
    session, cls = get_authorized_teach_session(db, scoped, session_id, for_update=True)
    effective_now = _naive_utc(now_utc)
    if session.status != AttendanceSessionStatus.CLOSED.value:
        session.status = AttendanceSessionStatus.CLOSED.value
        session.closed_at = session.closed_at or effective_now
        db.commit()
        db.refresh(session)
    else:
        db.commit()
    return _build_session_detail(db, session, class_name=cls.name, now_utc=effective_now)


def extend_attendance_session(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    session_id: int,
    extend_minutes: int,
    late_grace_minutes: int | None = None,
    now_utc: dt.datetime | None = None,
) -> AttendanceSessionDetailResponse:
    session, cls = get_authorized_teach_session(db, scoped, session_id, for_update=True)
    if session.status != AttendanceSessionStatus.OPEN.value:
        raise ApiError(409, "SESSION_CLOSED", "Cannot extend a closed attendance session")

    effective_now = _naive_utc(now_utc)
    existing_grace = max(dt.timedelta(0), session.late_until - session.closes_at)
    base_time = max(session.closes_at, effective_now)
    session.closes_at = base_time + dt.timedelta(minutes=extend_minutes)
    grace_delta = (
        dt.timedelta(minutes=late_grace_minutes)
        if late_grace_minutes is not None
        else existing_grace
    )
    session.late_until = session.closes_at + grace_delta
    db.commit()
    db.refresh(session)
    return _build_session_detail(db, session, class_name=cls.name, now_utc=effective_now)


def refresh_attendance_session_code(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    session_id: int,
    now_utc: dt.datetime | None = None,
) -> AttendanceSessionDetailResponse:
    session, cls = get_authorized_teach_session(db, scoped, session_id, for_update=True)
    if session.status != AttendanceSessionStatus.OPEN.value:
        raise ApiError(409, "SESSION_CLOSED", "Cannot refresh code on a closed attendance session")

    new_code = generate_checkin_code(6)
    while new_code == session.checkin_code:
        new_code = generate_checkin_code(6)
    session.checkin_code = new_code
    db.commit()
    db.refresh(session)
    return _build_session_detail(db, session, class_name=cls.name, now_utc=_naive_utc(now_utc))


def override_attendance_record(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    session_id: int,
    student_id: int,
    new_status: AttendanceRecordStatus,
    note: str | None,
    redis_cache: Redis | None = None,
) -> AttendanceOverrideResponse:
    session, _ = get_authorized_teach_session(db, scoped, session_id, for_update=True)
    record = db.execute(
        select(AttendanceRecord)
        .where(
            AttendanceRecord.session_id == session.id,
            AttendanceRecord.student_id == student_id,
            AttendanceRecord.org_id == scoped.org_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if record is None:
        raise ApiError(404, "NOT_FOUND", "Student attendance record not found in this session")

    clean_note = note.strip() if note is not None else None
    if clean_note == "":
        clean_note = None

    from_status = record.status
    to_status = new_status.value
    record.status = to_status
    record.note = clean_note
    record.updated_by = scoped.actor_user.id

    audit_entry = AttendanceAuditLog(
        org_id=scoped.org_id,
        session_id=session.id,
        record_id=record.id,
        student_id=record.student_id,
        actor_user_id=scoped.actor_user.id,
        from_status=from_status,
        to_status=to_status,
        note=clean_note,
    )
    db.add(audit_entry)
    db.commit()
    db.refresh(record)
    db.refresh(audit_entry)
    _invalidate_profile_analytics_cache(redis_cache, record.student_id)

    student = db.get(User, record.student_id)
    assert student is not None
    return AttendanceOverrideResponse(
        record=AttendanceRecordResponse(
            id=record.id,
            session_id=record.session_id,
            student_id=record.student_id,
            username=student.username,
            display_name=student.display_name,
            student_status=UserStatus(student.status),
            status=AttendanceRecordStatus(record.status),
            checked_in_at=record.checked_in_at,
            note=record.note,
            updated_by=record.updated_by,
            updated_by_username=scoped.actor_user.username,
            updated_at=record.updated_at,
        ),
        audit_log_id=audit_entry.id,
    )


def list_session_audit_logs(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    session_id: int,
) -> list[AttendanceAuditLogResponse]:
    session, _ = get_authorized_teach_session(db, scoped, session_id)
    logs = (
        db.execute(
            select(AttendanceAuditLog)
            .where(
                AttendanceAuditLog.session_id == session.id,
                AttendanceAuditLog.org_id == scoped.org_id,
            )
            .order_by(AttendanceAuditLog.created_at.desc(), AttendanceAuditLog.id.desc())
        )
        .scalars()
        .all()
    )
    if not logs:
        return []

    user_ids = {log.student_id for log in logs} | {log.actor_user_id for log in logs}
    users = db.execute(select(User).where(User.id.in_(user_ids))).scalars().all()
    user_map = {u.id: u for u in users}

    results: list[AttendanceAuditLogResponse] = []
    for log in logs:
        student = user_map[log.student_id]
        actor = user_map[log.actor_user_id]
        results.append(
            AttendanceAuditLogResponse(
                id=log.id,
                session_id=log.session_id,
                record_id=log.record_id,
                student_id=log.student_id,
                student_username=student.username,
                student_display_name=student.display_name,
                actor_user_id=log.actor_user_id,
                actor_username=actor.username,
                actor_display_name=actor.display_name,
                from_status=AttendanceRecordStatus(log.from_status),
                to_status=AttendanceRecordStatus(log.to_status),
                note=log.note,
                created_at=log.created_at,
            )
        )
    return results


def list_active_student_sessions(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime | None = None,
) -> list[ActiveAttendanceSessionResponse]:
    if ctx.actor_user.role != Role.STUDENT or ctx.actor_user.org_id is None:
        return []

    effective_now = _naive_utc(now_utc)
    rows = db.execute(
        select(AttendanceSession, AttendanceRecord, Classroom.name)
        .join(AttendanceRecord, AttendanceRecord.session_id == AttendanceSession.id)
        .join(Classroom, Classroom.id == AttendanceSession.class_id)
        .where(
            AttendanceSession.org_id == ctx.actor_user.org_id,
            AttendanceRecord.org_id == ctx.actor_user.org_id,
            AttendanceRecord.student_id == ctx.actor_user.id,
            AttendanceSession.status == AttendanceSessionStatus.OPEN.value,
            AttendanceSession.late_until >= effective_now,
        )
        .order_by(AttendanceSession.opens_at.desc(), AttendanceSession.id.desc())
    ).all()

    return [
        ActiveAttendanceSessionResponse(
            session_id=sess.id,
            class_id=sess.class_id,
            class_name=class_name,
            title=sess.title,
            status=AttendanceSessionStatus(sess.status),
            opens_at=sess.opens_at,
            closes_at=sess.closes_at,
            late_until=sess.late_until,
            is_late_window=effective_now > sess.closes_at,
            my_status=AttendanceRecordStatus(rec.status),
            checked_in_at=rec.checked_in_at,
        )
        for sess, rec, class_name in rows
    ]


def student_check_in_session(
    db: Session,
    *,
    ctx: AuthContext,
    session_id: int,
    code: str,
    now_utc: dt.datetime | None = None,
    redis_cache: Redis | None = None,
) -> StudentCheckinResponse:
    if ctx.actor_user.role != Role.STUDENT or ctx.actor_user.org_id is None:
        raise ApiError(403, "FORBIDDEN", "Only students may check into attendance sessions")

    session = _get_attendance_session(db, session_id, for_update=True)
    if session is None:
        raise ApiError(404, "NOT_FOUND", "Resource not found")
    assert_same_org_or_404(session.org_id, ctx.actor_user.org_id)

    effective_now = _naive_utc(now_utc)
    if session.status != AttendanceSessionStatus.OPEN.value:
        raise ApiError(409, "SESSION_CLOSED", "Attendance session is closed")
    if effective_now > session.late_until:
        raise ApiError(409, "SESSION_EXPIRED", "Attendance check-in window has expired")

    record = db.execute(
        select(AttendanceRecord)
        .where(
            AttendanceRecord.session_id == session.id,
            AttendanceRecord.student_id == ctx.actor_user.id,
            AttendanceRecord.org_id == ctx.actor_user.org_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if record is None:
        raise ApiError(
            403,
            "NOT_IN_SESSION_ROSTER",
            "You are not included in this attendance session roster",
        )

    if not verify_checkin_code(code, session.checkin_code):
        raise ApiError(400, "INVALID_CHECKIN_CODE", "Invalid check-in code")

    if record.status in (
        AttendanceRecordStatus.PRESENT.value,
        AttendanceRecordStatus.LATE.value,
        AttendanceRecordStatus.EXCUSED.value,
    ):
        response = StudentCheckinResponse(
            session_id=session.id,
            status=AttendanceRecordStatus(record.status),
            checked_in_at=record.checked_in_at,
            already_checked_in=True,
        )
        db.commit()
        return response

    new_status = (
        AttendanceRecordStatus.PRESENT
        if effective_now <= session.closes_at
        else AttendanceRecordStatus.LATE
    )
    record.status = new_status.value
    record.checked_in_at = effective_now
    record.updated_by = ctx.actor_user.id
    db.commit()
    db.refresh(record)
    _invalidate_profile_analytics_cache(redis_cache, ctx.actor_user.id)

    return StudentCheckinResponse(
        session_id=session.id,
        status=new_status,
        checked_in_at=record.checked_in_at,
        already_checked_in=False,
    )


def _load_class_attendance_dataset(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    class_id: int,
) -> tuple[
    Classroom,
    list[AttendanceSession],
    dict[int, User],
    set[int],
    dict[int, dict[int, str]],
]:
    cls = get_authorized_teach_class(db, scoped, class_id)
    sessions = (
        db.execute(
            select(AttendanceSession)
            .where(
                AttendanceSession.org_id == scoped.org_id,
                AttendanceSession.class_id == cls.id,
            )
            .order_by(AttendanceSession.opens_at.asc(), AttendanceSession.id.asc())
        )
        .scalars()
        .all()
    )

    enrolled_rows = db.execute(
        select(ClassStudent.student_id, User)
        .join(User, User.id == ClassStudent.student_id)
        .where(
            ClassStudent.class_id == cls.id,
            ClassStudent.org_id == scoped.org_id,
            User.org_id == scoped.org_id,
        )
    ).all()
    enrolled_ids = {sid for sid, _ in enrolled_rows}
    users_by_id: dict[int, User] = {sid: u for sid, u in enrolled_rows}

    statuses_by_student: dict[int, dict[int, str]] = defaultdict(dict)
    if sessions:
        session_ids = [s.id for s in sessions]
        rec_rows = db.execute(
            select(AttendanceRecord.student_id, AttendanceRecord.session_id, AttendanceRecord.status, User)
            .join(User, User.id == AttendanceRecord.student_id)
            .where(AttendanceRecord.session_id.in_(session_ids))
        ).all()
        for sid, sess_id, st, user in rec_rows:
            users_by_id[sid] = user
            statuses_by_student[sid][sess_id] = st

    return cls, sessions, users_by_id, enrolled_ids, statuses_by_student


def get_class_attendance_summary(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    class_id: int,
    now_utc: dt.datetime | None = None,
) -> ClassAttendanceSummaryResponse:
    cls, sessions, users_by_id, enrolled_ids, statuses_by_student = _load_class_attendance_dataset(
        db,
        scoped=scoped,
        class_id=class_id,
    )
    effective_now = _naive_utc(now_utc)

    open_count = sum(1 for s in sessions if _is_session_window_active(s, effective_now))
    closed_count = sum(1 for s in sessions if s.status == AttendanceSessionStatus.CLOSED.value)

    total_present = 0
    total_late = 0
    total_excused = 0
    total_absent = 0

    sorted_users = sorted(users_by_id.values(), key=lambda u: (u.username.lower(), u.id))
    student_items: list[StudentAttendanceSummaryItem] = []
    for student in sorted_users:
        per_session = statuses_by_student.get(student.id, {})
        present = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.PRESENT.value)
        late = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.LATE.value)
        excused = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.EXCUSED.value)
        absent = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.ABSENT.value)
        total_sessions = present + late + excused + absent

        total_present += present
        total_late += late
        total_excused += excused
        total_absent += absent

        student_items.append(
            StudentAttendanceSummaryItem(
                student_id=student.id,
                username=student.username,
                display_name=student.display_name,
                student_status=UserStatus(student.status),
                is_currently_enrolled=student.id in enrolled_ids,
                present=present,
                late=late,
                excused=excused,
                absent=absent,
                total_sessions=total_sessions,
                attendance_rate=compute_attendance_rate(
                    present=present,
                    late=late,
                    excused=excused,
                    absent=absent,
                ),
            )
        )

    tz_name, _ = resolve_timezone(scoped.org.timezone)
    return ClassAttendanceSummaryResponse(
        class_id=cls.id,
        class_name=cls.name,
        timezone=tz_name,
        session_count=len(sessions),
        open_session_count=open_count,
        closed_session_count=closed_count,
        present_count=total_present,
        late_count=total_late,
        excused_count=total_excused,
        absent_count=total_absent,
        attendance_rate=compute_attendance_rate(
            present=total_present,
            late=total_late,
            excused=total_excused,
            absent=total_absent,
        ),
        students=student_items,
    )


def build_class_attendance_export_stream(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    class_id: int,
) -> tuple[int, Iterator[str]]:
    cls, sessions, users_by_id, _, statuses_by_student = _load_class_attendance_dataset(
        db,
        scoped=scoped,
        class_id=class_id,
    )
    _, tz = resolve_timezone(scoped.org.timezone)

    session_cols: list[CsvSessionColumn] = []
    for sess in sessions:
        local_open = as_aware_utc(sess.opens_at).astimezone(tz)
        stamp = local_open.strftime("%Y-%m-%d %H:%M")
        label = f"S{sess.id} {sess.title} ({stamp})" if sess.title else f"S{sess.id} ({stamp})"
        session_cols.append(CsvSessionColumn(session_id=sess.id, header_label=label))

    sorted_users = sorted(users_by_id.values(), key=lambda u: (u.username.lower(), u.id))
    csv_rows: list[CsvStudentAttendanceRow] = []
    for student in sorted_users:
        per_session = statuses_by_student.get(student.id, {})
        present = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.PRESENT.value)
        late = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.LATE.value)
        excused = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.EXCUSED.value)
        absent = sum(1 for st in per_session.values() if st == AttendanceRecordStatus.ABSENT.value)
        total_sessions = present + late + excused + absent
        csv_rows.append(
            CsvStudentAttendanceRow(
                student_id=student.id,
                username=student.username,
                display_name=student.display_name,
                present=present,
                late=late,
                excused=excused,
                absent=absent,
                total_sessions=total_sessions,
                attendance_rate=compute_attendance_rate(
                    present=present,
                    late=late,
                    excused=excused,
                    absent=absent,
                ),
                statuses_by_session=per_session,
            )
        )

    return cls.id, iter_attendance_matrix_csv(session_cols, csv_rows)
