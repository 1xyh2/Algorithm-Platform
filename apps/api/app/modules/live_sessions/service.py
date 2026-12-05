from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from redis import Redis
from sqlalchemy import Row, desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import normalize_utc_naive
from app.core.config import Settings
from app.models.attendance import AttendanceSession
from app.models.classroom import Classroom, ClassStudent, ClassTeacher
from app.models.live_session import LiveSession, LiveWhiteboardSnapshot
from app.models.org_user import utc_now
from app.models.problem import MediaAsset
from app.modules.attendance.schemas import AttendanceSessionDetailResponse
from app.modules.attendance.service import create_attendance_session
from app.modules.auth.errors import ApiError
from app.modules.auth.rbac import assert_same_org_or_404
from app.modules.auth.types import AuthContext, OrgScopedAuthContext, OrgStatus, Role
from app.modules.contests.service import get_active_exam_lock_status
from app.modules.custom_runs.schemas import CustomRunCreateRequest
from app.modules.custom_runs.service import create_custom_run
from app.modules.live_sessions.domain import (
    WB_MAX_PAGES,
    WB_MIN_PAGES,
    WS_CLOSE_FORBIDDEN,
    extract_whiteboard_asset_uuids,
    sanitize_stage_for_student,
    sanitize_student_outbound_payload,
    utc_iso_ms,
    whiteboard_scene_has_elements,
)
from app.modules.live_sessions.redis_store import SyncLiveSessionStore
from app.modules.live_sessions.schemas import (
    CreateLiveSessionRequest,
    CreateWhiteboardSnapshotRequest,
    LinkedAttendanceCreateInput,
    LiveCustomRunRequest,
    LiveCustomRunResponse,
    LiveSessionDetailResponse,
    LiveSessionStageSummaryResponse,
    LiveSessionSummaryResponse,
    WhiteboardSnapshotDetailResponse,
    WhiteboardSnapshotSummaryResponse,
)
from app.modules.orgs.quotas import assert_org_active_for_execution, is_mysql_session
from app.modules.orgs.schemas import ClassStatus
from app.modules.orgs.service import get_authorized_teach_class, get_org_class_or_404
from app.modules.problems.assets_service import (
    attach_assets_to_target,
    is_asset_attached_to_class_live_resource,
    should_rebind_asset_to_whiteboard_snapshot,
)

logger = logging.getLogger(__name__)


def _effective_now(now_utc: dt.datetime | None) -> dt.datetime:
    return normalize_utc_naive(now_utc) if now_utc is not None else normalize_utc_naive(utc_now())


def enforce_student_not_in_exam_mode(
    db: Session,
    ctx: AuthContext,
    *,
    now_utc: dt.datetime,
) -> None:
    if ctx.actor_user.role != Role.STUDENT:
        return
    lock = get_active_exam_lock_status(db, ctx=ctx, now_utc=now_utc)
    if lock.in_active_exam:
        raise ApiError(
            403,
            "EXAM_MODE_ACTIVE",
            "Live classroom is unavailable during an active Exam Mode contest",
            extra={"contest_id": lock.contest_id, "contest_title": lock.contest_title},
        )


def _assert_class_read_access(
    db: Session,
    ctx: AuthContext,
    cls: Classroom,
) -> None:
    if ctx.is_super_admin or ctx.actor_user.role == Role.ORG_ADMIN:
        return
    if ctx.actor_user.role == Role.TEACHER:
        assigned = db.execute(
            select(ClassTeacher.class_id).where(
                ClassTeacher.class_id == cls.id,
                ClassTeacher.teacher_id == ctx.actor_user.id,
                ClassTeacher.org_id == cls.org_id,
            )
        ).scalar_one_or_none()
        if assigned is None:
            raise ApiError(403, "FORBIDDEN", "You are not assigned to this class")
        return
    if ctx.actor_user.role == Role.STUDENT:
        enrolled = db.execute(
            select(ClassStudent.class_id).where(
                ClassStudent.class_id == cls.id,
                ClassStudent.student_id == ctx.actor_user.id,
                ClassStudent.org_id == cls.org_id,
            )
        ).scalar_one_or_none()
        if enrolled is None:
            raise ApiError(403, "FORBIDDEN", "You are not enrolled in this class")
        return
    raise ApiError(403, "FORBIDDEN", "Insufficient permissions")


def _load_live_session_by_public_id(
    db: Session,
    public_id: str,
    *,
    for_update: bool = False,
) -> LiveSession | None:
    cleaned = public_id.strip()
    if not cleaned:
        return None
    stmt = (
        select(LiveSession)
        .where(LiveSession.public_id == cleaned)
        .execution_options(populate_existing=True)
    )
    if for_update and is_mysql_session(db):
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _latest_linked_attendance_id(db: Session, live_session_id: int) -> int | None:
    return db.execute(
        select(AttendanceSession.id)
        .where(AttendanceSession.live_session_id == live_session_id)
        .order_by(desc(AttendanceSession.id))
        .limit(1)
    ).scalar_one_or_none()


def _build_session_summary(
    db: Session,
    session: LiveSession,
    *,
    class_name: str,
    redis_realtime: Redis | None,
    for_student: bool = False,
    attendance_session_id: int | None = None,
) -> LiveSessionSummaryResponse:
    linked_att_id = (
        attendance_session_id
        if attendance_session_id is not None
        else _latest_linked_attendance_id(db, session.id)
    )
    stage_summary = LiveSessionStageSummaryResponse(mode="idle")
    teacher_count = 0
    share_count = 0
    page_count = 1

    if session.status == "active" and redis_realtime is not None:
        store = SyncLiveSessionStore(redis_realtime)
        try:
            raw_stage = store.read_stage(session.public_id)
            shares = store.read_shares(session.public_id)
            wb_scene = store.read_wb_scene(session.public_id)
            teacher_count = store.count_online_teachers(session.public_id)
            share_count = len(shares)
            page_count = max(1, len(wb_scene.get("pages") or []))
            if for_student:
                stage_sid = raw_stage.get("student_id")
                share_meta = shares.get(int(stage_sid)) if isinstance(stage_sid, int) else None
                sanitized = sanitize_stage_for_student(
                    raw_stage,
                    student_display_name=(
                        str(share_meta.get("display_name"))
                        if isinstance(share_meta, Mapping) and share_meta.get("display_name")
                        else None
                    ),
                )
                stage_summary = LiveSessionStageSummaryResponse(
                    mode=sanitized["mode"],
                    student_id=sanitized["student_id"],
                    anonymous=bool(sanitized["anonymous"]),
                    student_display_label=sanitized["student_display_label"],
                    updated_at=sanitized.get("updated_at"),
                )
            else:
                stage_sid = raw_stage.get("student_id")
                share_meta = shares.get(int(stage_sid)) if isinstance(stage_sid, int) else None
                anonymous = bool(raw_stage.get("anonymous", False))
                display_label = (
                    str(raw_stage.get("anonymous_label") or "Student #1")
                    if anonymous
                    else (
                        str(share_meta.get("display_name"))
                        if isinstance(share_meta, Mapping) and share_meta.get("display_name")
                        else None
                    )
                )
                stage_summary = LiveSessionStageSummaryResponse(
                    mode=str(raw_stage.get("mode") or "idle"),
                    student_id=int(stage_sid) if isinstance(stage_sid, int) else None,
                    anonymous=anonymous,
                    student_display_label=display_label,
                    updated_at=raw_stage.get("updated_at"),
                )
        except Exception:
            logger.debug(
                "failed to read live session realtime state from redis",
                extra={"public_id": session.public_id},
            )

    return LiveSessionSummaryResponse(
        id=session.id,
        public_id=session.public_id,
        org_id=session.org_id,
        class_id=session.class_id,
        class_name=class_name,
        started_by=session.started_by,
        ended_by=session.ended_by,
        title=session.title,
        status="active" if session.status == "active" else "ended",
        end_reason=session.end_reason,
        resumed_from_snapshot_id=session.resumed_from_snapshot_id,
        attendance_session_id=linked_att_id,
        started_at=session.started_at,
        last_teacher_seen_at=session.last_teacher_seen_at,
        ended_at=session.ended_at,
        stage=stage_summary,
        active_teacher_count=teacher_count,
        active_student_share_count=share_count,
        whiteboard_page_count=page_count,
    )


def create_live_session(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    payload: CreateLiveSessionRequest,
    redis_cache: Redis,
    redis_realtime: Redis,
    now_utc: dt.datetime | None = None,
) -> LiveSessionDetailResponse:
    now = _effective_now(now_utc)
    assert_org_active_for_execution(db, scoped.org_id, lock_share=True)
    cls = get_authorized_teach_class(db, scoped, payload.class_id)
    if cls.status != ClassStatus.ACTIVE.value:
        raise ApiError(400, "CLASS_ARCHIVED", "Cannot start a live session in an archived class")

    resumed_scene: dict[str, Any] | None = None
    resumed_snapshot_id: int | None = None
    if payload.resume_snapshot_id is not None:
        snap = db.get(LiveWhiteboardSnapshot, payload.resume_snapshot_id)
        if snap is None or snap.org_id != scoped.org_id or snap.class_id != cls.id:
            raise ApiError(404, "SNAPSHOT_NOT_FOUND", "Whiteboard snapshot not found")
        if snap.expires_at <= now:
            raise ApiError(410, "SNAPSHOT_EXPIRED", "Whiteboard snapshot has expired")
        try:
            parsed_scene = json.loads(snap.scene_json)
        except ValueError as exc:
            raise ApiError(400, "INVALID_SNAPSHOT_SCENE", "Stored whiteboard snapshot is corrupted") from exc
        if not isinstance(parsed_scene, dict):
            raise ApiError(400, "INVALID_SNAPSHOT_SCENE", "Stored whiteboard snapshot is corrupted")
        resumed_scene = parsed_scene
        resumed_snapshot_id = snap.id

    existing_active = db.execute(
        select(LiveSession.id).where(
            LiveSession.class_id == cls.id,
            LiveSession.status == "active",
        )
    ).scalar_one_or_none()
    if existing_active is not None:
        raise ApiError(
            409,
            "LIVE_SESSION_ALREADY_ACTIVE",
            "An active live session already exists for this class",
        )

    clean_title = payload.title.strip() if isinstance(payload.title, str) and payload.title.strip() else None
    public_id = str(uuid.uuid4())
    session = LiveSession(
        public_id=public_id,
        org_id=scoped.org_id,
        class_id=cls.id,
        started_by=scoped.actor_user.id,
        title=clean_title,
        status="active",
        resumed_from_snapshot_id=resumed_snapshot_id,
        started_at=now,
        last_teacher_seen_at=now,
    )
    attendance_detail: AttendanceSessionDetailResponse | None = None
    try:
        db.add(session)
        db.flush()
        if payload.create_attendance_session is not None:
            attendance_detail = create_attendance_session(
                db,
                scoped=scoped,
                class_id=cls.id,
                title=payload.create_attendance_session.title or clean_title,
                duration_minutes=payload.create_attendance_session.duration_minutes,
                late_grace_minutes=payload.create_attendance_session.late_grace_minutes,
                live_session_id=session.id,
                commit=False,
                now_utc=now,
                redis_cache=redis_cache,
            )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(
            409,
            "LIVE_SESSION_ALREADY_ACTIVE",
            "An active live session already exists for this class",
        ) from None
    except Exception:
        db.rollback()
        raise

    db.refresh(session)
    store = SyncLiveSessionStore(redis_realtime)
    store.seed_session_state(session.public_id, resumed_scene=resumed_scene)

    summary = _build_session_summary(
        db,
        session,
        class_name=cls.name,
        redis_realtime=redis_realtime,
        for_student=False,
        attendance_session_id=attendance_detail.id if attendance_detail is not None else None,
    )
    return LiveSessionDetailResponse(
        **summary.model_dump(),
        attendance_session=attendance_detail,
    )


def visible_active_live_classes(
    db: Session,
    *,
    ctx: AuthContext,
    now_utc: dt.datetime | None = None,
) -> Sequence[Row[tuple[LiveSession, str]]]:
    now = _effective_now(now_utc)
    enforce_student_not_in_exam_mode(db, ctx, now_utc=now)

    stmt = (
        select(LiveSession, Classroom.name)
        .join(Classroom, Classroom.id == LiveSession.class_id)
        .where(LiveSession.status == "active", Classroom.status == "active")
    )
    if ctx.is_super_admin:
        if ctx.is_acting_org and ctx.effective_org_id is not None:
            stmt = stmt.where(LiveSession.org_id == ctx.effective_org_id)
    elif ctx.actor_user.role == Role.ORG_ADMIN:
        if ctx.effective_org_id is None:
            return []
        stmt = stmt.where(LiveSession.org_id == ctx.effective_org_id)
    elif ctx.actor_user.role == Role.TEACHER:
        if ctx.effective_org_id is None:
            return []
        stmt = stmt.join(
            ClassTeacher,
            (ClassTeacher.class_id == LiveSession.class_id)
            & (ClassTeacher.teacher_id == ctx.actor_user.id)
            & (ClassTeacher.org_id == ctx.effective_org_id),
        ).where(LiveSession.org_id == ctx.effective_org_id)
    elif ctx.actor_user.role == Role.STUDENT:
        if ctx.effective_org_id is None:
            return []
        stmt = stmt.join(
            ClassStudent,
            (ClassStudent.class_id == LiveSession.class_id)
            & (ClassStudent.student_id == ctx.actor_user.id)
            & (ClassStudent.org_id == ctx.effective_org_id),
        ).where(LiveSession.org_id == ctx.effective_org_id)
    else:
        return []

    return db.execute(
        stmt.order_by(LiveSession.started_at.desc(), LiveSession.id.desc())
    ).all()


def list_active_live_sessions(
    db: Session,
    *,
    ctx: AuthContext,
    redis_realtime: Redis | None,
    now_utc: dt.datetime | None = None,
) -> list[LiveSessionSummaryResponse]:
    rows = visible_active_live_classes(db, ctx=ctx, now_utc=now_utc)
    for_student = ctx.actor_user.role == Role.STUDENT
    return [
        _build_session_summary(
            db,
            sess,
            class_name=cls_name,
            redis_realtime=redis_realtime,
            for_student=for_student,
        )
        for sess, cls_name in rows
    ]


def get_live_session_detail(
    db: Session,
    *,
    ctx: AuthContext,
    public_id: str,
    redis_realtime: Redis | None,
    now_utc: dt.datetime | None = None,
) -> LiveSessionDetailResponse:
    now = _effective_now(now_utc)
    session = _load_live_session_by_public_id(db, public_id)
    if session is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")

    if not ctx.is_super_admin:
        if ctx.effective_org_id is None or session.org_id != ctx.effective_org_id:
            raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    elif ctx.is_acting_org and session.org_id != ctx.effective_org_id:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")

    enforce_student_not_in_exam_mode(db, ctx, now_utc=now)
    cls = db.get(Classroom, session.class_id)
    if cls is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    _assert_class_read_access(db, ctx, cls)

    summary = _build_session_summary(
        db,
        session,
        class_name=cls.name,
        redis_realtime=redis_realtime,
        for_student=(ctx.actor_user.role == Role.STUDENT),
    )
    return LiveSessionDetailResponse(**summary.model_dump())


def end_live_session_internal(
    db: Session,
    *,
    session: LiveSession,
    end_reason: str,
    ended_by_user_id: int | None,
    redis_realtime: Redis | None,
    retention_days: int = 30,
    now_utc: dt.datetime | None = None,
    close_code: int = 1000,
    save_auto_snapshot: bool = True,
    commit: bool = True,
) -> tuple[bool, int | None]:
    now = _effective_now(now_utc)
    store = SyncLiveSessionStore(redis_realtime) if redis_realtime is not None else None

    if session.status == "ended":
        if store is not None:
            try:
                store.delete_session_keys(session.public_id)
            except Exception:
                pass
        return True, None

    auto_snapshot_id: int | None = None
    if save_auto_snapshot and store is not None:
        try:
            scene = store.read_wb_scene(session.public_id)
            pages_data = scene.get("pages_data") or {}
            pages = list(scene.get("pages") or [])
            if whiteboard_scene_has_elements(pages_data) and pages:
                page_count = max(WB_MIN_PAGES, min(WB_MAX_PAGES, len(pages)))
                active_page_id = str(scene.get("active_page_id") or pages[0]["id"])[:64]
                scene_json = json.dumps(scene, separators=(",", ":"), ensure_ascii=False)
                asset_public_ids: list[str] = []
                for page_content in pages_data.values():
                    if isinstance(page_content, Mapping):
                        elems = list((page_content.get("elements") or {}).values())
                        files = (
                            page_content.get("files")
                            if isinstance(page_content.get("files"), Mapping)
                            else None
                        )
                        asset_public_ids.extend(extract_whiteboard_asset_uuids(elems, files))
                with db.begin_nested():
                    snap = LiveWhiteboardSnapshot(
                        org_id=session.org_id,
                        live_session_id=session.id,
                        class_id=session.class_id,
                        created_by=ended_by_user_id or session.started_by,
                        snapshot_type="auto_end",
                        label=None,
                        page_count=page_count,
                        active_page_id=active_page_id,
                        scene_json=scene_json,
                        preview_asset_id=None,
                        expires_at=now + dt.timedelta(days=retention_days),
                        created_at=now,
                    )
                    db.add(snap)
                    db.flush()
                    if asset_public_ids:
                        attach_assets_to_target(
                            db,
                            public_ids=asset_public_ids,
                            target_type="live_whiteboard_snapshot",
                            target_id=snap.id,
                            org_id=session.org_id,
                            actor_user_id=ended_by_user_id or session.started_by,
                            actor_role=Role.ORG_ADMIN,
                            allow_already_attached_to_targets=[("live_session", session.id)],
                            allow_existing_asset=lambda _db, asset: is_asset_attached_to_class_live_resource(
                                _db,
                                asset,
                                org_id=session.org_id,
                                class_id=session.class_id,
                            ),
                            rebind_existing_asset=lambda _db, asset: should_rebind_asset_to_whiteboard_snapshot(
                                _db,
                                asset,
                                org_id=session.org_id,
                                class_id=session.class_id,
                                new_expires_at=snap.expires_at,
                            ),
                            now_utc=now,
                        )
                    auto_snapshot_id = snap.id
        except Exception:
            auto_snapshot_id = None
            logger.exception(
                "failed to persist auto_end whiteboard snapshot",
                extra={"public_id": session.public_id, "live_session_id": session.id},
            )

    session.status = "ended"
    session.end_reason = end_reason
    session.ended_by = ended_by_user_id
    session.ended_at = now
    session.updated_at = now
    if commit:
        db.commit()
        db.refresh(session)
    else:
        db.flush()

    if store is not None:
        try:
            store.publish_broadcast(
                session.public_id,
                "session.ended",
                {
                    "public_id": session.public_id,
                    "end_reason": end_reason,
                    "auto_snapshot_id": auto_snapshot_id,
                    "ended_at": utc_iso_ms(now),
                },
                close_code=close_code,
            )
        except Exception:
            logger.warning(
                "failed to publish session.ended event to realtime pubsub",
                extra={"public_id": session.public_id},
            )
        try:
            store.delete_session_keys(session.public_id)
        except Exception:
            logger.warning(
                "failed to clean live session redis keys on end",
                extra={"public_id": session.public_id},
            )

    return False, auto_snapshot_id


def end_live_session_by_teacher(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    public_id: str,
    redis_realtime: Redis,
    retention_days: int = 30,
    now_utc: dt.datetime | None = None,
) -> LiveSessionDetailResponse:
    now = _effective_now(now_utc)
    session = _load_live_session_by_public_id(db, public_id, for_update=True)
    if session is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    assert_same_org_or_404(session.org_id, scoped.org_id)
    cls = get_authorized_teach_class(db, scoped, session.class_id)

    already_ended, auto_snapshot_id = end_live_session_internal(
        db,
        session=session,
        end_reason="manual",
        ended_by_user_id=scoped.actor_user.id,
        redis_realtime=redis_realtime,
        retention_days=retention_days,
        now_utc=now,
        close_code=1000,
        save_auto_snapshot=True,
        commit=True,
    )
    summary = _build_session_summary(
        db,
        session,
        class_name=cls.name,
        redis_realtime=None,
        for_student=False,
    )
    return LiveSessionDetailResponse(
        **summary.model_dump(),
        auto_snapshot_id=auto_snapshot_id,
        already_ended=already_ended,
    )


def create_linked_attendance_for_live_session(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    public_id: str,
    payload: LinkedAttendanceCreateInput,
    redis_cache: Redis,
    now_utc: dt.datetime | None = None,
) -> AttendanceSessionDetailResponse:
    now = _effective_now(now_utc)
    assert_org_active_for_execution(db, scoped.org_id)
    session = _load_live_session_by_public_id(db, public_id)
    if session is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    assert_same_org_or_404(session.org_id, scoped.org_id)
    get_authorized_teach_class(db, scoped, session.class_id)
    if session.status != "active":
        raise ApiError(409, "LIVE_SESSION_ENDED", "Cannot create attendance for an ended live session")

    return create_attendance_session(
        db,
        scoped=scoped,
        class_id=session.class_id,
        title=payload.title or session.title,
        duration_minutes=payload.duration_minutes,
        late_grace_minutes=payload.late_grace_minutes,
        live_session_id=session.id,
        commit=True,
        now_utc=now,
        redis_cache=redis_cache,
    )


def trigger_teacher_live_custom_run(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    public_id: str,
    payload: LiveCustomRunRequest,
    redis_cache: Redis,
    redis_mq: Redis,
    redis_realtime: Redis,
    settings: Settings,
) -> LiveCustomRunResponse:
    assert_org_active_for_execution(db, scoped.org_id)
    session = _load_live_session_by_public_id(db, public_id)
    if session is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    assert_same_org_or_404(session.org_id, scoped.org_id)
    get_authorized_teach_class(db, scoped, session.class_id)
    if session.status != "active":
        raise ApiError(409, "LIVE_SESSION_ENDED", "Cannot execute custom run on an ended live session")

    store = SyncLiveSessionStore(redis_realtime)
    snapshot: dict[str, Any] | None = None
    if payload.student_id is not None:
        snapshot = store.read_student_code(session.public_id, payload.student_id)
        if snapshot is None and payload.source_code is None:
            raise ApiError(
                404,
                "STUDENT_SHARE_NOT_FOUND",
                "Target student does not have an active shared code snapshot",
            )

    source_code = payload.source_code
    if source_code is None:
        if snapshot is None:
            raise ApiError(
                400,
                "SOURCE_CODE_REQUIRED",
                "Provide student_id with active share or explicit source_code",
            )
        source_code = str(snapshot.get("code") or "")

    language = payload.language or (str(snapshot.get("language") or "") if snapshot else "")
    if not language:
        raise ApiError(400, "LANGUAGE_REQUIRED", "Language is required for custom run")

    problem_code = payload.problem_code or (
        str(snapshot.get("problem_code") or "") if snapshot and snapshot.get("problem_code") else None
    )

    run_resp = create_custom_run(
        db,
        scoped.auth,
        CustomRunCreateRequest(
            language=language,
            source_code=source_code,
            stdin=payload.stdin,
            problem_id=payload.problem_id,
            problem_code=problem_code,
        ),
        redis_cache=redis_cache,
        redis_mq=redis_mq,
        settings=settings,
    )

    if payload.broadcast_to_stage:
        try:
            stage = store.read_stage(session.public_id)
            is_anon = bool(stage.get("anonymous", False))
            run_event = sanitize_student_outbound_payload(
                "stage.custom_run",
                {
                    "job_id": run_resp.job_id,
                    "status": run_resp.status,
                    "language": language,
                    "student_id": None if is_anon else payload.student_id,
                    "anonymous": is_anon,
                    "student_display_label": (
                        stage.get("anonymous_label") if is_anon else None
                    ),
                    "stage_version": int(stage.get("stage_version") or 0),
                    "updated_at": utc_iso_ms(),
                },
                stage_anonymous=is_anon,
                anonymous_label=stage.get("anonymous_label") if is_anon else None,
            )
            store.publish_broadcast(session.public_id, "stage.custom_run", run_event)
        except Exception:
            logger.warning(
                "failed to broadcast live custom run event",
                extra={"public_id": session.public_id, "job_id": run_resp.job_id},
            )

    return LiveCustomRunResponse(
        job_id=run_resp.job_id,
        status=run_resp.status,
        time_limit_ms=run_resp.time_limit_ms,
        memory_limit_kb=run_resp.memory_limit_kb,
        billed_user_id=scoped.actor_user.id,
        student_id=payload.student_id,
        broadcast_to_stage=payload.broadcast_to_stage,
    )


def _snapshot_to_summary(
    snap: LiveWhiteboardSnapshot,
    *,
    preview_public_id: str | None = None,
) -> WhiteboardSnapshotSummaryResponse:
    return WhiteboardSnapshotSummaryResponse(
        id=snap.id,
        org_id=snap.org_id,
        live_session_id=snap.live_session_id,
        class_id=snap.class_id,
        created_by=snap.created_by,
        snapshot_type="manual" if snap.snapshot_type == "manual" else "auto_end",
        label=snap.label,
        page_count=snap.page_count,
        active_page_id=snap.active_page_id,
        preview_asset_id=snap.preview_asset_id,
        preview_asset_public_id=preview_public_id,
        preview_asset_url=(
            f"/api/v1/assets/{preview_public_id}" if preview_public_id is not None else None
        ),
        expires_at=snap.expires_at,
        created_at=snap.created_at,
    )


def create_manual_whiteboard_snapshot(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    public_id: str,
    payload: CreateWhiteboardSnapshotRequest,
    redis_realtime: Redis,
    retention_days: int = 30,
    now_utc: dt.datetime | None = None,
) -> WhiteboardSnapshotDetailResponse:
    now = _effective_now(now_utc)
    assert_org_active_for_execution(db, scoped.org_id)
    session = _load_live_session_by_public_id(db, public_id)
    if session is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    assert_same_org_or_404(session.org_id, scoped.org_id)
    get_authorized_teach_class(db, scoped, session.class_id)
    if session.status != "active":
        raise ApiError(409, "LIVE_SESSION_ENDED", "Cannot snapshot an ended live session")

    store = SyncLiveSessionStore(redis_realtime)
    scene = store.read_wb_scene(session.public_id)
    pages = list(scene.get("pages") or [])
    page_count = max(WB_MIN_PAGES, min(WB_MAX_PAGES, len(pages)))
    active_page_id = str(scene.get("active_page_id") or (pages[0]["id"] if pages else "page-1"))[:64]
    scene_json = json.dumps(scene, separators=(",", ":"), ensure_ascii=False)

    preview_asset_public_id: str | None = None
    if payload.preview_asset_id is not None:
        if isinstance(payload.preview_asset_id, int):
            found = db.get(MediaAsset, payload.preview_asset_id)
            if found is None or found.status == "deleted" or found.org_id != scoped.org_id:
                raise ApiError(404, "ASSET_NOT_FOUND", "Preview asset not found")
            preview_asset_public_id = found.public_id
        else:
            cleaned_pid = payload.preview_asset_id.strip().lower()
            if cleaned_pid:
                preview_asset_public_id = cleaned_pid

    clean_label = (
        payload.label.strip()[:160]
        if isinstance(payload.label, str) and payload.label.strip()
        else None
    )
    snap = LiveWhiteboardSnapshot(
        org_id=scoped.org_id,
        live_session_id=session.id,
        class_id=session.class_id,
        created_by=scoped.actor_user.id,
        snapshot_type="manual",
        label=clean_label,
        page_count=page_count,
        active_page_id=active_page_id,
        scene_json=scene_json,
        preview_asset_id=None,
        expires_at=now + dt.timedelta(days=retention_days),
        created_at=now,
    )
    try:
        db.add(snap)
        db.flush()

        asset_public_ids: list[str] = []
        if preview_asset_public_id is not None:
            asset_public_ids.append(preview_asset_public_id)
        for page_content in (scene.get("pages_data") or {}).values():
            if isinstance(page_content, Mapping):
                elems = list((page_content.get("elements") or {}).values())
                files = page_content.get("files") if isinstance(page_content.get("files"), Mapping) else None
                asset_public_ids.extend(extract_whiteboard_asset_uuids(elems, files))

        if asset_public_ids:
            attached = attach_assets_to_target(
                db,
                public_ids=asset_public_ids,
                target_type="live_whiteboard_snapshot",
                target_id=snap.id,
                org_id=scoped.org_id,
                actor_user_id=scoped.actor_user.id,
                actor_role=scoped.actor_user.role,
                allow_already_attached_to_targets=[("live_session", session.id)],
                allow_existing_asset=lambda _db, asset: is_asset_attached_to_class_live_resource(
                    _db,
                    asset,
                    org_id=scoped.org_id,
                    class_id=session.class_id,
                ),
                rebind_existing_asset=lambda _db, asset: should_rebind_asset_to_whiteboard_snapshot(
                    _db,
                    asset,
                    org_id=scoped.org_id,
                    class_id=session.class_id,
                    new_expires_at=snap.expires_at,
                ),
                now_utc=now,
            )
            if preview_asset_public_id is not None:
                preview_asset = next(
                    (a for a in attached if a.public_id.lower() == preview_asset_public_id.lower()),
                    None,
                )
                if preview_asset is not None:
                    snap.preview_asset_id = preview_asset.id

        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(snap)
    summary = _snapshot_to_summary(snap, preview_public_id=preview_asset_public_id)
    return WhiteboardSnapshotDetailResponse(
        **summary.model_dump(),
        scene=scene,
        scene_json=snap.scene_json,
    )


def list_class_whiteboard_snapshots(
    db: Session,
    *,
    ctx: AuthContext,
    class_id: int,
    now_utc: dt.datetime | None = None,
) -> list[WhiteboardSnapshotSummaryResponse]:
    now = _effective_now(now_utc)
    if ctx.is_super_admin and not ctx.is_acting_org:
        cls = db.get(Classroom, class_id)
        if cls is None:
            raise ApiError(404, "NOT_FOUND", "Resource not found")
    else:
        if ctx.effective_org_id is None:
            raise ApiError(404, "NOT_FOUND", "Resource not found")
        cls = get_org_class_or_404(db, class_id, ctx.effective_org_id)

    enforce_student_not_in_exam_mode(db, ctx, now_utc=now)
    _assert_class_read_access(db, ctx, cls)

    rows = (
        db.execute(
            select(LiveWhiteboardSnapshot)
            .where(
                LiveWhiteboardSnapshot.org_id == cls.org_id,
                LiveWhiteboardSnapshot.class_id == cls.id,
                LiveWhiteboardSnapshot.expires_at > now,
            )
            .order_by(
                LiveWhiteboardSnapshot.created_at.desc(),
                LiveWhiteboardSnapshot.id.desc(),
            )
        )
        .scalars()
        .all()
    )
    preview_ids = {s.preview_asset_id for s in rows if s.preview_asset_id is not None}
    preview_map: dict[int, str] = {}
    if preview_ids:
        asset_rows = db.execute(
            select(MediaAsset.id, MediaAsset.public_id).where(MediaAsset.id.in_(preview_ids))
        ).all()
        preview_map = {int(aid): str(pid) for aid, pid in asset_rows}

    return [
        _snapshot_to_summary(
            snap,
            preview_public_id=(
                preview_map.get(snap.preview_asset_id)
                if snap.preview_asset_id is not None
                else None
            ),
        )
        for snap in rows
    ]


def get_whiteboard_snapshot_detail(
    db: Session,
    *,
    ctx: AuthContext,
    snapshot_id: int,
    now_utc: dt.datetime | None = None,
) -> WhiteboardSnapshotDetailResponse:
    now = _effective_now(now_utc)
    snap = db.get(LiveWhiteboardSnapshot, snapshot_id)
    if snap is None:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", "Whiteboard snapshot not found")

    if not ctx.is_super_admin:
        if ctx.effective_org_id is None or snap.org_id != ctx.effective_org_id:
            raise ApiError(404, "SNAPSHOT_NOT_FOUND", "Whiteboard snapshot not found")
    elif ctx.is_acting_org and snap.org_id != ctx.effective_org_id:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", "Whiteboard snapshot not found")

    enforce_student_not_in_exam_mode(db, ctx, now_utc=now)
    if snap.expires_at <= now:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", "Whiteboard snapshot not found")

    cls = db.get(Classroom, snap.class_id)
    if cls is None:
        raise ApiError(404, "SNAPSHOT_NOT_FOUND", "Whiteboard snapshot not found")
    _assert_class_read_access(db, ctx, cls)

    preview_public_id: str | None = None
    if snap.preview_asset_id is not None:
        asset = db.get(MediaAsset, snap.preview_asset_id)
        if asset is not None:
            preview_public_id = asset.public_id

    try:
        parsed_scene = json.loads(snap.scene_json)
        if not isinstance(parsed_scene, dict):
            parsed_scene = {}
    except ValueError:
        parsed_scene = {}

    summary = _snapshot_to_summary(snap, preview_public_id=preview_public_id)
    return WhiteboardSnapshotDetailResponse(
        **summary.model_dump(),
        scene=parsed_scene,
        scene_json=snap.scene_json,
    )


def attach_assets_to_live_session_endpoint_service(
    db: Session,
    *,
    scoped: OrgScopedAuthContext,
    public_id: str,
    asset_public_ids: list[str],
    now_utc: dt.datetime | None = None,
) -> list[str]:
    now = _effective_now(now_utc)
    assert_org_active_for_execution(db, scoped.org_id)
    session = _load_live_session_by_public_id(db, public_id)
    if session is None:
        raise ApiError(404, "LIVE_SESSION_NOT_FOUND", "Live session not found")
    assert_same_org_or_404(session.org_id, scoped.org_id)
    get_authorized_teach_class(db, scoped, session.class_id)
    if session.status != "active":
        raise ApiError(409, "LIVE_SESSION_ENDED", "Live session has ended")

    try:
        attached = attach_assets_to_target(
            db,
            public_ids=asset_public_ids,
            target_type="live_session",
            target_id=session.id,
            org_id=scoped.org_id,
            actor_user_id=scoped.actor_user.id,
            actor_role=scoped.actor_user.role,
            allow_existing_asset=lambda _db, asset: is_asset_attached_to_class_live_resource(
                _db,
                asset,
                org_id=scoped.org_id,
                class_id=session.class_id,
            ),
            now_utc=now,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return [a.public_id for a in attached]


def end_active_org_live_sessions_in_tx(
    db: Session,
    *,
    org_id: int,
    new_status: OrgStatus,
    actor_user_id: int | None,
    now_utc: dt.datetime,
) -> list[str]:
    now = normalize_utc_naive(now_utc)
    end_reason = "org_suspended" if new_status == OrgStatus.SUSPENDED else "org_archived"
    stmt = (
        select(LiveSession)
        .where(LiveSession.org_id == org_id, LiveSession.status == "active")
        .order_by(LiveSession.id.asc())
        .execution_options(populate_existing=True)
    )
    if is_mysql_session(db):
        stmt = stmt.with_for_update()
    sessions = db.execute(stmt).scalars().all()
    ended_public_ids: list[str] = []
    for sess in sessions:
        sess.status = "ended"
        sess.end_reason = end_reason
        sess.ended_by = actor_user_id
        sess.ended_at = now
        sess.updated_at = now
        ended_public_ids.append(sess.public_id)
    return ended_public_ids


def cleanup_ended_org_live_sessions_redis(
    redis_realtime: Redis | None,
    *,
    public_ids: list[str],
    end_reason: str,
) -> None:
    if redis_realtime is None or not public_ids:
        return
    store = SyncLiveSessionStore(redis_realtime)
    now_iso = utc_iso_ms()
    for pub in public_ids:
        try:
            store.publish_broadcast(
                pub,
                "session.ended",
                {"public_id": pub, "end_reason": end_reason, "ended_at": now_iso},
                close_code=WS_CLOSE_FORBIDDEN,
            )
        except Exception:
            logger.warning(
                "failed to publish org-drain session.ended",
                extra={"public_id": pub, "end_reason": end_reason},
            )
        try:
            store.delete_session_keys(pub)
        except Exception:
            logger.warning(
                "failed to clear live session redis keys on org drain",
                extra={"public_id": pub},
            )
