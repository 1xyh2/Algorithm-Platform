from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import Base
from app.models.audit import AuditLog
from app.models.classroom import Classroom, ClassStudent
from app.models.community import (
    CodeTemplate,
    ContentUpvote,
    DiscussionReply,
    DiscussionThread,
    ModerationLog,
    TemplateComment,
)
from app.models.contest import Contest, ContestProblem, ContestTargetClass
from app.models.org_user import Organization, User
from app.models.problem import MediaAsset, Problem, ProblemStatement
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
from app.modules.contests.service import (
    PROBLEM_DISCUSSION_LOCKED_CODE,
    PROBLEM_DISCUSSION_LOCKED_MESSAGE,
    get_locked_discussion_problem_ids_for_org,
    is_problem_discussion_locked_for_org,
)
from app.modules.discussions.domain import (
    DELETED_REPLY_TOMBSTONE,
    DiscussionValidationError,
    normalize_reply_content,
    normalize_thread_content,
    normalize_thread_title,
    validate_scope_target_consistency,
)
from app.modules.discussions.router import _require_discussion_org_scope
from app.modules.discussions.schemas import (
    CreateDiscussionReplyRequest,
    CreateDiscussionThreadRequest,
    UpdateDiscussionReplyRequest,
    UpdateDiscussionThreadRequest,
)
from app.modules.discussions.service import (
    create_discussion_reply,
    create_discussion_thread,
    get_discussion_thread_detail,
    get_problem_discussion_status,
    list_discussion_replies,
    list_discussion_threads,
    register_discussion_asset_authorizers,
    restore_discussion_reply,
    restore_discussion_thread,
    set_discussion_accepted_reply,
    set_discussion_thread_locked,
    set_discussion_thread_pinned,
    soft_delete_discussion_reply,
    soft_delete_discussion_thread,
    toggle_discussion_reply_upvote,
    toggle_discussion_thread_upvote,
    update_discussion_reply,
    update_discussion_thread,
)
from app.modules.moderation.service import list_moderation_logs, toggle_content_upvote
from app.modules.problems.assets_service import ASSET_TARGET_AUTHORIZERS, authorize_media_asset_read
from app.modules.submissions.reconcile import reconcile_platform_counters


def _make_sqlite_session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)()


def _make_ctx(user: User, *, acting_org_id: int | None = None) -> AuthContext:
    actor = ActorUser(
        id=user.id,
        org_id=user.org_id,
        org_name=None,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        status=UserStatus(user.status),
        must_change_password=False,
        avatar_url=None,
        preferred_language="cpp20",
        bio=None,
    )
    eff_org = acting_org_id if user.role == Role.SUPER_ADMIN.value else user.org_id
    return AuthContext(
        actor_user=actor,
        effective_org_id=eff_org,
        is_acting_org=user.role == Role.SUPER_ADMIN.value and acting_org_id is not None,
        session_id="test-sid",
    )


def _make_scoped(user: User, org: Organization) -> OrgScopedAuthContext:
    ctx = _make_ctx(user, acting_org_id=org.id if user.role == Role.SUPER_ADMIN.value else None)
    return OrgScopedAuthContext(
        auth=ctx,
        org=ActingOrg(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone or "UTC",
            status=OrgStatus(org.status),
        ),
    )


def _seed_org_and_users(db: Session) -> dict[str, object]:
    org_a = Organization(name="Org Alpha", slug="org-alpha", status="active")
    org_b = Organization(name="Org Beta", slug="org-beta", status="active")
    db.add_all([org_a, org_b])
    db.flush()

    def mk_user(org_id: int, username: str, display_name: str, role: str) -> User:
        u = User(
            org_id=org_id,
            username=username,
            display_name=display_name,
            password_hash="x",
            role=role,
            status="active",
            must_change_password=False,
            preferred_language="cpp20",
        )
        db.add(u)
        return u

    stu_a1 = mk_user(org_a.id, "stu_a1", "Alice A1", "student")
    stu_a2 = mk_user(org_a.id, "stu_a2", "Bob A2", "student")
    tch_a = mk_user(org_a.id, "tch_a", "Teacher A", "teacher")
    adm_a = mk_user(org_a.id, "adm_a", "Admin A", "org_admin")
    stu_b = mk_user(org_b.id, "stu_b", "Carol B", "student")
    db.flush()

    cls_a = Classroom(org_id=org_a.id, name="Class A1", status="active")
    cls_b = Classroom(org_id=org_b.id, name="Class B1", status="active")
    db.add_all([cls_a, cls_b])
    db.flush()
    db.add(ClassStudent(class_id=cls_a.id, student_id=stu_a1.id, org_id=org_a.id))

    prob_pub = Problem(
        problem_code="P1001",
        visibility="platform_public",
        status="published",
        difficulty="easy",
        created_by=tch_a.id,
        origin_org_id=None,
    )
    prob_org_a = Problem(
        problem_code="P2001",
        visibility="org_only",
        status="published",
        difficulty="medium",
        created_by=tch_a.id,
        origin_org_id=org_a.id,
    )
    db.add_all([prob_pub, prob_org_a])
    db.flush()
    db.add_all(
        [
            ProblemStatement(
                problem_id=prob_pub.id,
                lang="zh",
                title="A+B Problem",
                description_md="Given a and b.",
                input_format_md="Two integers a and b.",
                output_format_md="Sum a + b.",
                constraints_and_hints_md="",
            ),
            ProblemStatement(
                problem_id=prob_org_a.id,
                lang="zh",
                title="Org Alpha Exclusive",
                description_md="Exclusive problem.",
                input_format_md="One integer n.",
                output_format_md="Answer.",
                constraints_and_hints_md="",
            ),
        ]
    )
    db.commit()
    return {
        "org_a": org_a,
        "org_b": org_b,
        "stu_a1": stu_a1,
        "stu_a2": stu_a2,
        "tch_a": tch_a,
        "adm_a": adm_a,
        "stu_b": stu_b,
        "cls_a": cls_a,
        "cls_b": cls_b,
        "prob_pub": prob_pub,
        "prob_org_a": prob_org_a,
    }


def test_domain_normalization_preserves_indented_code_blocks_and_validates_scope() -> None:
    assert normalize_thread_title("  Segment Tree Tips  ") == "Segment Tree Tips"
    indented = "    int x = 1;\n    return x;\r\n"
    assert normalize_thread_content(indented) == "    int x = 1;\n    return x;"
    assert normalize_reply_content(indented) == "    int x = 1;\n    return x;"

    with pytest.raises(DiscussionValidationError) as exc_info:
        normalize_thread_content("   \n  ")
    assert exc_info.value.code == "INVALID_CONTENT"

    with pytest.raises(DiscussionValidationError) as exc_scope:
        validate_scope_target_consistency(
            scope_type="problem",
            problem_id=1,
            problem_code=None,
            class_id=2,
        )
    assert exc_scope.value.code == "INVALID_SCOPE"

    with pytest.raises(DiscussionValidationError) as exc_forum:
        validate_scope_target_consistency(
            scope_type="org_forum",
            problem_id=1,
            problem_code=None,
            class_id=None,
        )
    assert exc_forum.value.code == "INVALID_SCOPE"


def test_active_contest_auto_lock_and_asset_authorization_and_unlock_on_end() -> None:
    register_discussion_asset_authorizers()
    db = _make_sqlite_session()
    env = _seed_org_and_users(db)
    org_a: Organization = env["org_a"]  # type: ignore[assignment]
    org_b: Organization = env["org_b"]  # type: ignore[assignment]
    stu_a1: User = env["stu_a1"]  # type: ignore[assignment]
    stu_a2: User = env["stu_a2"]  # type: ignore[assignment]
    tch_a: User = env["tch_a"]  # type: ignore[assignment]
    stu_b: User = env["stu_b"]  # type: ignore[assignment]
    cls_a: Classroom = env["cls_a"]  # type: ignore[assignment]
    prob_pub: Problem = env["prob_pub"]  # type: ignore[assignment]

    t_before = dt.datetime(2026, 12, 10, 9, 0, 0)
    t_during = dt.datetime(2026, 12, 10, 10, 30, 0)
    t_after = dt.datetime(2026, 12, 10, 12, 0, 0)

    asset_pub = str(uuid.uuid4())
    db.add(
        MediaAsset(
            public_id=asset_pub,
            org_id=org_a.id,
            uploaded_by=stu_a1.id,
            mime_type="image/png",
            size_bytes=1024,
            sha256="a" * 64,
            storage_rel_path="a.png",
            status="pending",
        )
    )
    db.commit()

    stu_a1_scoped = _make_scoped(stu_a1, org_a)
    stu_a2_scoped = _make_scoped(stu_a2, org_a)
    tch_a_scoped = _make_scoped(tch_a, org_a)
    stu_b_scoped = _make_scoped(stu_b, org_b)

    thread_a = create_discussion_thread(
        db,
        scoped=stu_a1_scoped,
        payload=CreateDiscussionThreadRequest(
            scope_type="problem",
            problem_code=prob_pub.problem_code,
            category="qa",
            title="Need hint on P1001",
            content=f"Look at this:\n\n![hint](/api/v1/assets/{asset_pub})",
        ),
        now_utc=t_before,
    )
    thread_b = create_discussion_thread(
        db,
        scoped=stu_b_scoped,
        payload=CreateDiscussionThreadRequest(
            scope_type="problem",
            problem_code=prob_pub.problem_code,
            category="share",
            title="Org B thread on P1001",
            content="Org B discussion stays open.",
        ),
        now_utc=t_before,
    )

    contest = Contest(
        org_id=org_a.id,
        title="Org A Weekly Round",
        created_by=tch_a.id,
        scoring_mode="icpc",
        enrollment_mode="classes",
        status="scheduled",
        start_at=dt.datetime(2026, 12, 10, 10, 0, 0),
        end_at=dt.datetime(2026, 12, 10, 12, 0, 0),
        is_exam_mode=False,
    )
    db.add(contest)
    db.flush()
    db.add(ContestTargetClass(contest_id=contest.id, class_id=cls_a.id, org_id=org_a.id))
    db.add(
        ContestProblem(
            contest_id=contest.id,
            problem_id=prob_pub.id,
            org_id=org_a.id,
            label="A",
            sort_order=0,
        )
    )
    db.commit()

    assert is_problem_discussion_locked_for_org(db, org_a.id, prob_pub.id, t_before) is False
    assert is_problem_discussion_locked_for_org(db, org_a.id, prob_pub.id, t_during) is True
    assert is_problem_discussion_locked_for_org(db, org_b.id, prob_pub.id, t_during) is False
    assert get_locked_discussion_problem_ids_for_org(db, org_a.id, [prob_pub.id], t_during) == {
        prob_pub.id
    }
    assert is_problem_discussion_locked_for_org(db, org_a.id, prob_pub.id, t_after) is False

    status_during = get_problem_discussion_status(
        db,
        scoped=stu_a2_scoped,
        problem_code=prob_pub.problem_code,
        now_utc=t_during,
    )
    assert status_during.locked_by_active_contest is True
    assert status_during.message == PROBLEM_DISCUSSION_LOCKED_MESSAGE

    for student_scoped in (stu_a1_scoped, stu_a2_scoped):
        with pytest.raises(ApiError) as exc_get:
            get_discussion_thread_detail(
                db, scoped=student_scoped, thread_id=thread_a.id, now_utc=t_during
            )
        assert exc_get.value.status_code == 403
        assert exc_get.value.code == PROBLEM_DISCUSSION_LOCKED_CODE
        assert exc_get.value.detail == PROBLEM_DISCUSSION_LOCKED_MESSAGE

        with pytest.raises(ApiError) as exc_upv:
            toggle_discussion_thread_upvote(
                db, scoped=student_scoped, thread_id=thread_a.id, upvote=True, now_utc=t_during
            )
        assert exc_upv.value.code == PROBLEM_DISCUSSION_LOCKED_CODE

        feed = list_discussion_threads(db, scoped=student_scoped, now_utc=t_during)
        assert all(item.id != thread_a.id for item in feed.items)

        asset_row = db.execute(
            select(MediaAsset).where(MediaAsset.public_id == asset_pub)
        ).scalar_one()
        with pytest.raises(ApiError) as exc_asset:
            authorize_media_asset_read(db, student_scoped.auth, asset_row, now_utc=t_during)
        assert exc_asset.value.status_code == 403
        assert exc_asset.value.code == PROBLEM_DISCUSSION_LOCKED_CODE

    teacher_detail = get_discussion_thread_detail(
        db, scoped=tch_a_scoped, thread_id=thread_a.id, now_utc=t_during
    )
    assert teacher_detail.locked_by_active_contest is True
    assert teacher_detail.lock_message == PROBLEM_DISCUSSION_LOCKED_MESSAGE

    org_b_detail = get_discussion_thread_detail(
        db, scoped=stu_b_scoped, thread_id=thread_b.id, now_utc=t_during
    )
    assert org_b_detail.locked_by_active_contest is False

    unlocked = get_discussion_thread_detail(
        db, scoped=stu_a2_scoped, thread_id=thread_a.id, now_utc=t_after
    )
    assert unlocked.id == thread_a.id
    assert unlocked.locked_by_active_contest is False


def test_exam_mode_blocks_before_role_check_on_moderator_routes() -> None:
    db = _make_sqlite_session()
    env = _seed_org_and_users(db)
    org_a: Organization = env["org_a"]  # type: ignore[assignment]
    stu_a1: User = env["stu_a1"]  # type: ignore[assignment]
    tch_a: User = env["tch_a"]  # type: ignore[assignment]
    cls_a: Classroom = env["cls_a"]  # type: ignore[assignment]

    now = dt.datetime(2026, 12, 10, 14, 30, 0)
    exam = Contest(
        org_id=org_a.id,
        title="Final Exam",
        created_by=tch_a.id,
        scoring_mode="oi",
        enrollment_mode="classes",
        status="running",
        start_at=now - dt.timedelta(minutes=30),
        end_at=now + dt.timedelta(minutes=30),
        is_exam_mode=True,
        lock_workspace_tree=True,
        single_device_lock=False,
    )
    db.add(exam)
    db.flush()
    db.add(ContestTargetClass(contest_id=exam.id, class_id=cls_a.id, org_id=org_a.id))
    db.commit()

    stu_a1_scoped = _make_scoped(stu_a1, org_a)
    dep = _require_discussion_org_scope(Role.ORG_ADMIN)
    with pytest.raises(ApiError) as exc_info:
        dep(scoped=stu_a1_scoped, db=db, now_utc=now)
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "EXAM_MODE_ACTIVE"


def test_two_level_replies_lock_tombstone_accepted_answer_and_moderation_logs() -> None:
    db = _make_sqlite_session()
    env = _seed_org_and_users(db)
    org_a: Organization = env["org_a"]  # type: ignore[assignment]
    stu_a1: User = env["stu_a1"]  # type: ignore[assignment]
    stu_a2: User = env["stu_a2"]  # type: ignore[assignment]
    tch_a: User = env["tch_a"]  # type: ignore[assignment]
    adm_a: User = env["adm_a"]  # type: ignore[assignment]
    cls_a: Classroom = env["cls_a"]  # type: ignore[assignment]

    t0 = dt.datetime(2026, 12, 11, 8, 0, 0)
    stu1_s = _make_scoped(stu_a1, org_a)
    stu2_s = _make_scoped(stu_a2, org_a)
    tch_s = _make_scoped(tch_a, org_a)
    adm_s = _make_scoped(adm_a, org_a)

    with pytest.raises(ApiError) as exc_ann:
        create_discussion_thread(
            db,
            scoped=stu1_s,
            payload=CreateDiscussionThreadRequest(
                scope_type="org_forum",
                class_id=cls_a.id,
                category="announcement",
                title="Student Announcement",
                content="Should fail",
            ),
            now_utc=t0,
        )
    assert exc_ann.value.status_code == 403

    thread = create_discussion_thread(
        db,
        scoped=stu1_s,
        payload=CreateDiscussionThreadRequest(
            scope_type="org_forum",
            class_id=cls_a.id,
            category="qa",
            title="How to implement lazy propagation?",
            content="    push_down(node);\nPlease help!",
        ),
        now_utc=t0,
    )
    assert thread.content.startswith("    push_down(node);")

    r1 = create_discussion_reply(
        db,
        scoped=stu2_s,
        thread_id=thread.id,
        payload=CreateDiscussionReplyRequest(content="Maintain a lazy tag array."),
        now_utc=t0 + dt.timedelta(minutes=1),
    )
    r2 = create_discussion_reply(
        db,
        scoped=stu1_s,
        thread_id=thread.id,
        payload=CreateDiscussionReplyRequest(
            content="What order should push_down run?",
            parent_reply_id=r1.id,
        ),
        now_utc=t0 + dt.timedelta(minutes=2),
    )
    r3 = create_discussion_reply(
        db,
        scoped=tch_s,
        thread_id=thread.id,
        payload=CreateDiscussionReplyRequest(
            content="Push down before recursing into children.",
            parent_reply_id=r2.id,
        ),
        now_utc=t0 + dt.timedelta(minutes=3),
    )
    assert r2.root_reply_id == r1.id
    assert r2.reply_to_user is not None and r2.reply_to_user.id == stu_a2.id
    assert r3.root_reply_id == r1.id
    assert r3.reply_to_user is not None and r3.reply_to_user.id == stu_a1.id

    accepted_detail = set_discussion_accepted_reply(
        db,
        scoped=stu1_s,
        thread_id=thread.id,
        reply_id=r1.id,
        accept=True,
        reason=None,
        now_utc=t0 + dt.timedelta(minutes=4),
    )
    assert accepted_detail.accepted_reply_id == r1.id
    assert accepted_detail.reply_count == 3

    del_res = soft_delete_discussion_reply(
        db,
        scoped=tch_s,
        thread_id=thread.id,
        reply_id=r1.id,
        reason="Outdated snippet",
        now_utc=t0 + dt.timedelta(minutes=5),
    )
    assert del_res["reply_count"] == 2
    detail_after_del = get_discussion_thread_detail(
        db, scoped=stu1_s, thread_id=thread.id, now_utc=t0 + dt.timedelta(minutes=5)
    )
    assert detail_after_del.accepted_reply_id is None

    replies_tree = list_discussion_replies(
        db, scoped=stu1_s, thread_id=thread.id, now_utc=t0 + dt.timedelta(minutes=5)
    )
    assert len(replies_tree.items) == 1
    assert replies_tree.items[0].is_deleted is True
    assert replies_tree.items[0].content == DELETED_REPLY_TOMBSTONE
    assert len(replies_tree.items[0].replies) == 2

    restored_r1 = restore_discussion_reply(
        db,
        scoped=adm_s,
        thread_id=thread.id,
        reply_id=r1.id,
        reason="Mistakenly removed",
        now_utc=t0 + dt.timedelta(minutes=6),
    )
    assert restored_r1.is_deleted is False
    assert restored_r1.content == "Maintain a lazy tag array."

    set_discussion_thread_pinned(
        db, scoped=tch_s, thread_id=thread.id, is_pinned=True, reason="FAQ", now_utc=t0 + dt.timedelta(minutes=7)
    )
    set_discussion_thread_locked(
        db, scoped=tch_s, thread_id=thread.id, is_locked=True, reason="Resolved", now_utc=t0 + dt.timedelta(minutes=8)
    )
    for caller in (stu1_s, tch_s, adm_s):
        with pytest.raises(ApiError) as exc_lock:
            create_discussion_reply(
                db,
                scoped=caller,
                thread_id=thread.id,
                payload=CreateDiscussionReplyRequest(content="Should be blocked"),
                now_utc=t0 + dt.timedelta(minutes=9),
            )
        assert exc_lock.value.status_code == 403
        assert exc_lock.value.code == "THREAD_LOCKED"

    unlocked = set_discussion_thread_locked(
        db, scoped=tch_s, thread_id=thread.id, is_locked=False, reason="Reopen", now_utc=t0 + dt.timedelta(minutes=10)
    )
    stale_ts = unlocked.updated_at - dt.timedelta(seconds=5)
    with pytest.raises(ApiError) as exc_conflict:
        update_discussion_thread(
            db,
            scoped=stu1_s,
            thread_id=thread.id,
            payload=UpdateDiscussionThreadRequest(
                title="Updated Title",
                expected_updated_at=stale_ts,
            ),
            now_utc=t0 + dt.timedelta(minutes=11),
        )
    assert exc_conflict.value.status_code == 409
    assert exc_conflict.value.code == "DISCUSSION_CONFLICT"

    soft_delete_discussion_thread(
        db, scoped=tch_s, thread_id=thread.id, reason="Cleanup", now_utc=t0 + dt.timedelta(minutes=12)
    )
    restored_thread = restore_discussion_thread(
        db, scoped=adm_s, thread_id=thread.id, reason="Keep FAQ", now_utc=t0 + dt.timedelta(minutes=13)
    )
    assert restored_thread.deleted_at is None

    tch_logs, tch_total = list_moderation_logs(db, org_id=org_a.id, actor_user_id=tch_a.id)
    assert tch_total >= 5
    assert all(log.actor_user_id == tch_a.id for log, _u in tch_logs)
    assert db.execute(select(AuditLog)).scalars().all() == []


def test_reconcile_platform_counters_heals_all_five_community_counters_idempotently() -> None:
    db = _make_sqlite_session()
    env = _seed_org_and_users(db)
    org_a: Organization = env["org_a"]  # type: ignore[assignment]
    stu_a1: User = env["stu_a1"]  # type: ignore[assignment]
    stu_a2: User = env["stu_a2"]  # type: ignore[assignment]
    now = dt.datetime(2026, 12, 12, 10, 0, 0)

    thread = DiscussionThread(
        org_id=org_a.id,
        scope_type="org_forum",
        category="qa",
        author_id=stu_a1.id,
        title="Counter Test Thread",
        content="Body",
        reply_count=99,
        upvote_count=77,
        last_activity_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(thread)
    db.flush()

    r_live = DiscussionReply(
        org_id=org_a.id,
        thread_id=thread.id,
        author_id=stu_a2.id,
        content="Live reply",
        upvote_count=55,
        created_at=now,
        updated_at=now,
    )
    r_deleted = DiscussionReply(
        org_id=org_a.id,
        thread_id=thread.id,
        author_id=stu_a2.id,
        content="Deleted reply",
        upvote_count=0,
        deleted_at=now,
        deleted_by=stu_a2.id,
        created_at=now,
        updated_at=now,
    )
    tpl = CodeTemplate(
        org_id=org_a.id,
        author_id=stu_a1.id,
        title="DSU",
        language="cpp20",
        code="struct DSU {};",
        visibility="org_shared",
        upvote_count=44,
        created_at=now,
        updated_at=now,
    )
    db.add_all([r_live, r_deleted, tpl])
    db.flush()

    cmt = TemplateComment(
        org_id=org_a.id,
        template_id=tpl.id,
        author_id=stu_a2.id,
        content="Nice template",
        upvote_count=33,
        created_at=now,
        updated_at=now,
    )
    db.add(cmt)
    db.flush()

    db.add_all(
        [
            ContentUpvote(
                target_type="discussion_thread",
                target_id=thread.id,
                user_id=stu_a1.id,
                org_id=org_a.id,
                created_at=now,
            ),
            ContentUpvote(
                target_type="discussion_thread",
                target_id=thread.id,
                user_id=stu_a2.id,
                org_id=org_a.id,
                created_at=now,
            ),
            ContentUpvote(
                target_type="discussion_reply",
                target_id=r_live.id,
                user_id=stu_a1.id,
                org_id=org_a.id,
                created_at=now,
            ),
            ContentUpvote(
                target_type="code_template",
                target_id=tpl.id,
                user_id=stu_a2.id,
                org_id=org_a.id,
                created_at=now,
            ),
            ContentUpvote(
                target_type="template_comment",
                target_id=cmt.id,
                user_id=stu_a1.id,
                org_id=org_a.id,
                created_at=now,
            ),
        ]
    )
    db.commit()

    report1 = reconcile_platform_counters(db)
    assert report1.discussion_threads_reply_count_updated == 1
    assert report1.discussion_threads_upvote_count_updated == 1
    assert report1.discussion_replies_upvote_count_updated == 1
    assert report1.code_templates_upvote_count_updated == 1
    assert report1.template_comments_upvote_count_updated == 1

    assert db.get(DiscussionThread, thread.id).reply_count == 1  # type: ignore[union-attr]
    assert db.get(DiscussionThread, thread.id).upvote_count == 2  # type: ignore[union-attr]
    assert db.get(DiscussionReply, r_live.id).upvote_count == 1  # type: ignore[union-attr]
    assert db.get(CodeTemplate, tpl.id).upvote_count == 1  # type: ignore[union-attr]
    assert db.get(TemplateComment, cmt.id).upvote_count == 1  # type: ignore[union-attr]

    report2 = reconcile_platform_counters(db)
    assert report2.discussion_threads_reply_count_updated == 0
    assert report2.discussion_threads_upvote_count_updated == 0
    assert report2.discussion_replies_upvote_count_updated == 0
    assert report2.code_templates_upvote_count_updated == 0
    assert report2.template_comments_upvote_count_updated == 0
