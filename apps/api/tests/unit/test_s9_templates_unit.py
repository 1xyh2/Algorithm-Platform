from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import Base
from app.models.audit import AuditLog
from app.models.classroom import Classroom, ClassStudent
from app.models.community import (
    CodeTemplate,
    ContentUpvote,
    ModerationLog,
    TemplateComment,
)
from app.models.contest import Contest, ContestTargetClass
from app.models.org_user import Organization, User
from app.models.problem import MediaAsset, TopicTag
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
from app.modules.moderation.service import record_moderation_log, toggle_content_upvote
from app.modules.moderation.ugc_markdown import UgcMarkdownError, validate_ugc_markdown
from app.modules.problems.assets_service import ASSET_TARGET_AUTHORIZERS
from app.modules.templates.domain import (
    MAX_TEMPLATE_CODE_BYTES,
    TemplateValidationError,
    can_view_template,
    normalize_free_tags,
    normalize_template_title,
    normalize_topic_tag_ids,
    should_auto_verify,
    validate_template_code,
    validate_template_language,
    validate_template_visibility,
)
from app.modules.templates.router import _require_template_org_scope
from app.modules.templates.schemas import CreateCodeTemplateRequest, UpdateCodeTemplateRequest
from app.modules.templates.service import (
    create_code_template,
    demote_code_template_private,
    register_template_asset_authorizers,
    restore_code_template,
    restore_template_comment,
    set_code_template_verified,
    update_code_template,
)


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


def test_validate_ugc_markdown_accepts_safe_notes_code_math_and_up_to_10_assets() -> None:
    asset_ids = [str(uuid.uuid4()) for _ in range(10)]
    images_md = "\n".join(f"![img{i}](/api/v1/assets/{aid})" for i, aid in enumerate(asset_ids))
    md = "\n\n".join(
        [
            "Complexity: $O(n \\log n)$ when $a < b$ and $x < y$ and $x<y$.",
            "Comparisons outside math: a < b and x <= y and n < 10.",
            "Safe autolinks: <https://oi-wiki.org/ds/seg/> and <mailto:coach@example.org>.",
            "Use `std::vector<int>`, `<custom-el>`, and `a < b` inline.",
            "```cpp\n#include <iostream>\n// <script>literal in code fence</script>\n<custom-el attr=1>ok</custom-el>\n```",
            "[OI Wiki](https://oi-wiki.org/ds/seg/)",
            images_md,
        ]
    )
    result = validate_ugc_markdown(md)
    assert list(result.asset_public_ids) == asset_ids
    assert result.image_count == 10


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ("<script>alert(1)</script>", "UGC_RAW_HTML_FORBIDDEN"),
        ('<img src="x" onerror="alert(1)" />', "UGC_RAW_HTML_FORBIDDEN"),
        ("<img/src=x/onerror=alert(1)>", "UGC_RAW_HTML_FORBIDDEN"),
        ('<iframe src="https://evil.example"></iframe>', "UGC_RAW_HTML_FORBIDDEN"),
        ("<svg onload=alert(1)>", "UGC_RAW_HTML_FORBIDDEN"),
        ("<custom-el>", "UGC_RAW_HTML_FORBIDDEN"),
        ("<custom-el attr=1>body</custom-el>", "UGC_RAW_HTML_FORBIDDEN"),
        ("<foo>bar</foo>", "UGC_RAW_HTML_FORBIDDEN"),
        ("</div>", "UGC_RAW_HTML_FORBIDDEN"),
        ("<!DOCTYPE html>", "UGC_RAW_HTML_FORBIDDEN"),
        ('<?xml version="1.0"?>', "UGC_RAW_HTML_FORBIDDEN"),
        ("<>", "UGC_RAW_HTML_FORBIDDEN"),
        ("\\\\<custom-el>", "UGC_RAW_HTML_FORBIDDEN"),
        ("[x](<custom-el>bar)", "UGC_RAW_HTML_FORBIDDEN"),
        ("<!-- hidden html -->", "UGC_RAW_HTML_FORBIDDEN"),
        ("<javascript:alert(1)>", "UGC_UNSAFE_URL"),
        ("[bad](javascript:alert(1))", "UGC_UNSAFE_URL"),
        ("[bad][r]\n\n[r]: javascript:alert(1)", "UGC_UNSAFE_URL"),
        ("[bad](data:text/plain;base64,SGVsbG8=)", "UGC_UNSAFE_URL"),
        ("[bad](data:text/html,<script>alert(1)</script>)", "UGC_RAW_HTML_FORBIDDEN"),
        ("![ext](https://evil.example/tracker.png)", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![ext](http://cdn.example/pic.jpg)", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![rel](./local.png)", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![ref][fig]\n\n[fig]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![fig]\n\n[fig]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![fig][]\n\n[fig]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![x][r](bypass)\n\n[r]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![x][r]\n\n[r]:\n  https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![x][r]\n\n> [r]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("![x][my ref]\n\n[MY   REF]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("[prefix ![x](https://evil.example/pic.png)]", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("[prefix ![r]]\n\n[r]: https://evil.example/pic.png", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        (
            "[![badge][imgref]][lnk]\n\n[imgref]: https://evil.example/b.png\n[lnk]: https://example.com",
            "UGC_EXTERNAL_IMAGE_FORBIDDEN",
        ),
        ("[![badge](https://evil.example/b.png)](https://example.com)", "UGC_EXTERNAL_IMAGE_FORBIDDEN"),
        ("$\\href{javascript:alert(1)}{click}$", "UGC_UNSAFE_MARKDOWN"),
    ],
)
def test_validate_ugc_markdown_rejects_xss_and_external_images(
    payload: str, expected_code: str
) -> None:
    with pytest.raises(UgcMarkdownError) as exc_info:
        validate_ugc_markdown(payload)
    assert exc_info.value.code == expected_code


def test_validate_ugc_markdown_rejects_more_than_10_images() -> None:
    md = "\n".join(f"![img{i}](/api/v1/assets/{uuid.uuid4()})" for i in range(11))
    with pytest.raises(UgcMarkdownError) as exc_info:
        validate_ugc_markdown(md)
    assert exc_info.value.code == "UGC_TOO_MANY_IMAGES"

    shared_id = str(uuid.uuid4())
    repeated_refs_11 = "\n".join(
        ["![r]" for _ in range(11)] + ["", f"[r]: /api/v1/assets/{shared_id}"]
    )
    with pytest.raises(UgcMarkdownError) as exc_rep:
        validate_ugc_markdown(repeated_refs_11)
    assert exc_rep.value.code == "UGC_TOO_MANY_IMAGES"

    repeated_refs_10 = "\n".join(
        [
            "![a][my ref]",
            "![my ref][]",
            "![my ref]",
            "![b][MY   REF]",
            "![c][my ref](trailing)",
            "![my ref]",
            "![my ref]",
            "![my ref]",
            "![my ref]",
            "![my ref]",
            "",
            f"[my ref]: </api/v1/assets/{shared_id}>",
        ]
    )
    valid_res = validate_ugc_markdown(repeated_refs_10)
    assert valid_res.image_count == 10
    assert valid_res.asset_public_ids == (shared_id,)


def test_template_domain_validators_and_policies() -> None:
    assert normalize_template_title("  Segment Tree  ") == "Segment Tree"
    assert validate_template_language("CPP20") == "cpp20"
    assert validate_template_visibility("ORG_SHARED") == "org_shared"
    assert len(validate_template_code("a" * MAX_TEMPLATE_CODE_BYTES)) == MAX_TEMPLATE_CODE_BYTES

    with pytest.raises(TemplateValidationError) as exc_big:
        validate_template_code("a" * (MAX_TEMPLATE_CODE_BYTES + 1))
    assert exc_big.value.code == "CODE_TOO_LARGE"

    assert normalize_topic_tag_ids([3, 1, 3, 2]) == [3, 1, 2]
    with pytest.raises(TemplateValidationError):
        normalize_topic_tag_ids([])
    with pytest.raises(TemplateValidationError):
        normalize_topic_tag_ids([1, 2, 3, 4])

    tags, tags_text = normalize_free_tags([" Lazy  Prop ", "lazy prop", "线段树"])
    assert tags == ["Lazy Prop", "线段树"]
    assert tags_text == "Lazy Prop 线段树"
    with pytest.raises(TemplateValidationError):
        normalize_free_tags(["t1", "t2", "t3", "t4", "t5", "t6"])

    assert should_auto_verify(Role.TEACHER, "org_shared") is True
    assert should_auto_verify(Role.ORG_ADMIN, "org_shared") is True
    assert should_auto_verify(Role.STUDENT, "org_shared") is False
    assert should_auto_verify(Role.TEACHER, "private") is False

    assert can_view_template(
        actor_user_id=10,
        actor_role=Role.STUDENT,
        effective_org_id=1,
        template_org_id=1,
        author_id=20,
        visibility="org_shared",
        deleted_at=None,
    ) is True
    assert can_view_template(
        actor_user_id=10,
        actor_role=Role.TEACHER,
        effective_org_id=1,
        template_org_id=1,
        author_id=20,
        visibility="private",
        deleted_at=None,
    ) is False
    assert can_view_template(
        actor_user_id=10,
        actor_role=Role.ORG_ADMIN,
        effective_org_id=1,
        template_org_id=1,
        author_id=20,
        visibility="private",
        deleted_at=None,
    ) is True
    assert can_view_template(
        actor_user_id=20,
        actor_role=Role.STUDENT,
        effective_org_id=1,
        template_org_id=1,
        author_id=20,
        visibility="private",
        deleted_at=dt.datetime.now(dt.UTC).replace(tzinfo=None),
    ) is False


def test_moderation_log_separate_from_audit_and_upvote_idempotency() -> None:
    db = _make_sqlite_session()
    org = Organization(name="Org A", slug="org-a", status="active")
    db.add(org)
    db.flush()
    teacher = User(
        org_id=org.id,
        username="t1",
        display_name="Teacher 1",
        password_hash="x",
        role="teacher",
        status="active",
    )
    student = User(
        org_id=org.id,
        username="s1",
        display_name="Student 1",
        password_hash="x",
        role="student",
        status="active",
    )
    db.add_all([teacher, student])
    db.flush()

    tpl = CodeTemplate(
        org_id=org.id,
        author_id=student.id,
        title="DSU",
        language="cpp20",
        code="int find(int x) { return x; }",
        visibility="org_shared",
    )
    db.add(tpl)
    db.flush()

    record_moderation_log(
        db,
        org_id=org.id,
        actor_user_id=teacher.id,
        action="verify_template",
        target_type="code_template",
        target_id=tpl.id,
        reason="Reviewed",
        metadata={"previous_is_verified": False},
    )
    db.commit()

    assert db.execute(select(ModerationLog)).scalars().all()[0].action == "verify_template"
    assert db.execute(select(AuditLog)).scalars().all() == []

    up1, cnt1 = toggle_content_upvote(
        db, org_id=org.id, user_id=student.id, target_type="code_template", target_id=tpl.id, upvote=True
    )
    up2, cnt2 = toggle_content_upvote(
        db, org_id=org.id, user_id=student.id, target_type="code_template", target_id=tpl.id, upvote=True
    )
    assert (up1, cnt1) == (True, 1)
    assert (up2, cnt2) == (True, 1)

    up3, cnt3 = toggle_content_upvote(
        db, org_id=org.id, user_id=student.id, target_type="code_template", target_id=tpl.id, upvote=False
    )
    up4, cnt4 = toggle_content_upvote(
        db, org_id=org.id, user_id=student.id, target_type="code_template", target_id=tpl.id, upvote=False
    )
    assert (up3, cnt3) == (False, 0)
    assert (up4, cnt4) == (False, 0)
    assert db.execute(select(ContentUpvote)).scalars().all() == []
    db.close()


def test_template_and_comment_asset_authorizers_enforce_private_and_soft_delete() -> None:
    register_template_asset_authorizers()
    db = _make_sqlite_session()
    org = Organization(name="Org A", slug="org-a", status="active")
    db.add(org)
    db.flush()

    author = User(org_id=org.id, username="stu_a", display_name="A", password_hash="x", role="student", status="active")
    other_stu = User(org_id=org.id, username="stu_b", display_name="B", password_hash="x", role="student", status="active")
    teacher = User(org_id=org.id, username="t_a", display_name="T", password_hash="x", role="teacher", status="active")
    admin = User(org_id=org.id, username="adm_a", display_name="Adm", password_hash="x", role="org_admin", status="active")
    super_admin = User(org_id=None, username="sa", display_name="SA", password_hash="x", role="super_admin", status="active")
    db.add_all([author, other_stu, teacher, admin, super_admin])
    db.flush()

    priv_tpl = CodeTemplate(
        org_id=org.id,
        author_id=author.id,
        title="Private FFT",
        language="cpp20",
        code="void fft() {}",
        visibility="private",
    )
    db.add(priv_tpl)
    db.flush()

    tpl_asset = MediaAsset(
        public_id=str(uuid.uuid4()),
        org_id=org.id,
        uploaded_by=author.id,
        attached_target_type="code_template",
        attached_target_id=priv_tpl.id,
        mime_type="image/png",
        size_bytes=100,
        sha256="0" * 64,
        storage_rel_path="a/b.png",
        status="attached",
    )
    cmt = TemplateComment(
        org_id=org.id,
        template_id=priv_tpl.id,
        author_id=author.id,
        content="note",
    )
    db.add_all([tpl_asset, cmt])
    db.flush()

    cmt_asset = MediaAsset(
        public_id=str(uuid.uuid4()),
        org_id=org.id,
        uploaded_by=author.id,
        attached_target_type="template_comment",
        attached_target_id=cmt.id,
        mime_type="image/png",
        size_bytes=100,
        sha256="1" * 64,
        storage_rel_path="a/c.png",
        status="attached",
    )
    db.add(cmt_asset)
    db.commit()

    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    auth_tpl = ASSET_TARGET_AUTHORIZERS["code_template"]
    auth_cmt = ASSET_TARGET_AUTHORIZERS["template_comment"]

    assert auth_tpl(db, _make_ctx(author), tpl_asset, now) is True
    assert auth_tpl(db, _make_ctx(admin), tpl_asset, now) is True
    assert auth_tpl(db, _make_ctx(super_admin, acting_org_id=org.id), tpl_asset, now) is True
    assert auth_tpl(db, _make_ctx(other_stu), tpl_asset, now) is False
    assert auth_tpl(db, _make_ctx(teacher), tpl_asset, now) is False

    assert auth_cmt(db, _make_ctx(author), cmt_asset, now) is True
    assert auth_cmt(db, _make_ctx(teacher), cmt_asset, now) is False

    cmt.deleted_at = now
    db.commit()
    assert auth_cmt(db, _make_ctx(author), cmt_asset, now) is False
    assert auth_cmt(db, _make_ctx(admin), cmt_asset, now) is True
    db.close()


def _make_scoped(org: Organization, user: User) -> OrgScopedAuthContext:
    ctx = _make_ctx(user, acting_org_id=org.id if user.role == Role.SUPER_ADMIN.value else None)
    return OrgScopedAuthContext(
        auth=ctx,
        org=ActingOrg(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        ),
    )


def test_exam_mode_check_precedes_teacher_and_admin_role_checks_even_when_workspace_unlocked() -> None:
    db = _make_sqlite_session()
    org = Organization(name="Org Exam", slug="org-exam", status="active")
    db.add(org)
    db.flush()

    teacher = User(
        org_id=org.id,
        username="t_exam",
        display_name="Teacher",
        password_hash="x",
        role="teacher",
        status="active",
    )
    student = User(
        org_id=org.id,
        username="s_exam",
        display_name="Student",
        password_hash="x",
        role="student",
        status="active",
    )
    db.add_all([teacher, student])
    db.flush()

    cls = Classroom(org_id=org.id, name="Class Exam", status="active")
    db.add(cls)
    db.flush()
    db.add(ClassStudent(class_id=cls.id, student_id=student.id, org_id=org.id))

    now = dt.datetime(2026, 12, 5, 10, 0, 0)
    exam = Contest(
        org_id=org.id,
        title="Unlocked Workspace Exam",
        scoring_mode="icpc",
        enrollment_mode="classes",
        start_at=now - dt.timedelta(minutes=5),
        end_at=now + dt.timedelta(minutes=55),
        status="running",
        is_exam_mode=True,
        lock_workspace_tree=False,
        created_by=teacher.id,
    )
    db.add(exam)
    db.flush()
    db.add(ContestTargetClass(contest_id=exam.id, class_id=cls.id, org_id=org.id))
    db.commit()

    stu_scoped = _make_scoped(org, student)

    for required_role in (Role.STUDENT, Role.TEACHER, Role.ORG_ADMIN):
        dep = _require_template_org_scope(required_role)
        with pytest.raises(ApiError) as exc_dep:
            dep(scoped=stu_scoped, db=db, now_utc=now)
        assert exc_dep.value.status_code == 403
        assert exc_dep.value.code == "EXAM_MODE_ACTIVE"

    for fn in (
        lambda: set_code_template_verified(
            db, scoped=stu_scoped, template_id=1, verified=True, reason=None, now_utc=now
        ),
        lambda: demote_code_template_private(
            db, scoped=stu_scoped, template_id=1, reason="reason", now_utc=now
        ),
        lambda: restore_code_template(
            db, scoped=stu_scoped, template_id=1, reason=None, now_utc=now
        ),
        lambda: restore_template_comment(
            db, scoped=stu_scoped, template_id=1, comment_id=1, reason=None, now_utc=now
        ),
    ):
        with pytest.raises(ApiError) as exc_svc:
            fn()
        assert exc_svc.value.status_code == 403
        assert exc_svc.value.code == "EXAM_MODE_ACTIVE"

    exam.status = "ended"
    exam.end_at = now - dt.timedelta(minutes=1)
    db.commit()

    dep_teacher = _require_template_org_scope(Role.TEACHER)
    with pytest.raises(ApiError) as exc_role:
        dep_teacher(scoped=stu_scoped, db=db, now_utc=now)
    assert exc_role.value.status_code == 403
    assert exc_role.value.code == "FORBIDDEN"
    db.close()


def test_update_code_template_enforces_expected_updated_at_optimistic_lock() -> None:
    db = _make_sqlite_session()
    org = Organization(name="Org Lock", slug="org-lock", status="active")
    tag = TopicTag(slug="dp-lock", name="DP", sort_order=1)
    db.add_all([org, tag])
    db.flush()

    student = User(
        org_id=org.id,
        username="stu_lock",
        display_name="Student",
        password_hash="x",
        role="student",
        status="active",
    )
    teacher = User(
        org_id=org.id,
        username="tch_lock",
        display_name="Teacher",
        password_hash="x",
        role="teacher",
        status="active",
    )
    db.add_all([student, teacher])
    db.commit()

    stu_scoped = _make_scoped(org, student)
    tch_scoped = _make_scoped(org, teacher)
    t0 = dt.datetime(2026, 12, 5, 11, 0, 0, 123000)

    created = create_code_template(
        db,
        scoped=stu_scoped,
        payload=CreateCodeTemplateRequest(
            title="DP Template",
            language="cpp20",
            code="int dp[100];",
            notes="Original notes",
            topic_tag_ids=[tag.id],
            visibility="org_shared",
        ),
        now_utc=t0,
    )

    demoted = demote_code_template_private(
        db,
        scoped=tch_scoped,
        template_id=created.id,
        reason="Add complexity notes first",
        now_utc=t0,
    )
    assert demoted.visibility == "private"
    assert demoted.updated_at > created.updated_at

    with pytest.raises(ApiError) as exc_conflict:
        update_code_template(
            db,
            scoped=stu_scoped,
            template_id=created.id,
            payload=UpdateCodeTemplateRequest(
                notes="Updated notes",
                visibility="org_shared",
                expected_updated_at=created.updated_at,
            ),
            now_utc=t0 + dt.timedelta(seconds=5),
        )
    assert exc_conflict.value.status_code == 409
    assert exc_conflict.value.code == "TEMPLATE_CONFLICT"

    row = db.get(CodeTemplate, created.id)
    assert row is not None and row.visibility == "private"

    saved = update_code_template(
        db,
        scoped=stu_scoped,
        template_id=created.id,
        payload=UpdateCodeTemplateRequest(
            notes="Updated notes after reload",
            expected_updated_at=demoted.updated_at,
        ),
        now_utc=t0 + dt.timedelta(seconds=10),
    )
    assert saved.visibility == "private"
    assert saved.notes == "Updated notes after reload"
    db.close()


def test_ugc_markdown_prose_comparison_indented_code_and_list_ref_defs() -> None:
    res_cmp = validate_ugc_markdown("When a<b the result is true.")
    assert res_cmp.image_count == 0

    res_indented = validate_ugc_markdown("Example:\n\n    std::vector<int> values;\n")
    assert res_indented.image_count == 0

    res_after_heading = validate_ugc_markdown("# Example\n    std::vector<int> values;\n")
    assert res_after_heading.image_count == 0

    from app.modules.templates.domain import normalize_comment_content

    comment_indented = normalize_comment_content("    std::vector<int> values;\n")
    assert comment_indented == "    std::vector<int> values;"
    assert validate_ugc_markdown(comment_indented).image_count == 0

    res_quoted_fence = validate_ugc_markdown("> ```cpp\n> std::vector<int> values;\n> ```\n")
    assert res_quoted_fence.image_count == 0

    uid = "8fd4fe6f-d75b-4a80-a37b-10919bde9891"
    list_11_imgs = "\n".join(
        [
            "- item",
            "  - nested",
            f"    [pic]: /api/v1/assets/{uid}",
            "",
            " ".join(f"![i{k}][pic]" for k in range(11)),
        ]
    )
    with pytest.raises(UgcMarkdownError) as exc_many:
        validate_ugc_markdown(list_11_imgs)
    assert exc_many.value.code == "UGC_TOO_MANY_IMAGES"

    list_2_imgs = "\n".join(
        [
            "- item",
            "  - nested",
            f"    [pic]: /api/v1/assets/{uid}",
            "",
            "![a][pic] ![b][pic]",
        ]
    )
    res_list = validate_ugc_markdown(list_2_imgs)
    assert res_list.image_count == 2
    assert res_list.asset_public_ids == (uid,)

    with pytest.raises(UgcMarkdownError) as exc_tag:
        validate_ugc_markdown("Hello <custom-el>world</custom-el>")
    assert exc_tag.value.code == "UGC_RAW_HTML_FORBIDDEN"


def test_regular_template_update_acquires_org_lock_before_template_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _make_sqlite_session()
    org = Organization(name="OrgLock", slug="org-lock", timezone="UTC", status="active")
    db.add(org)
    db.flush()
    tag = TopicTag(slug="lock-dp", name="DP")
    db.add(tag)
    db.flush()
    user = User(
        org_id=org.id,
        username="stu_lock",
        display_name="Stu Lock",
        password_hash="x",
        role="student",
        status="active",
    )
    db.add(user)
    db.commit()

    from app.modules.templates import service as tpl_svc

    lock_calls: list[tuple[bool, bool]] = []
    orig_assert = tpl_svc.assert_org_active_for_execution

    def _spy_org_lock(session_db: Any, org_id: int | None, *, lock_share: bool = False, lock_update: bool = False) -> Any:
        lock_calls.append((lock_share, lock_update))
        return orig_assert(session_db, org_id, lock_share=lock_share, lock_update=lock_update)

    monkeypatch.setattr(tpl_svc, "assert_org_active_for_execution", _spy_org_lock)

    scoped = _make_scoped(org, user)
    t0 = dt.datetime(2026, 12, 5, 12, 0, 0)
    created = create_code_template(
        db,
        scoped=scoped,
        payload=CreateCodeTemplateRequest(
            title="Lock Order",
            language="cpp20",
            code="int main() {}",
            topic_tag_ids=[tag.id],
            visibility="org_shared",
        ),
        now_utc=t0,
    )
    lock_calls.clear()
    update_code_template(
        db,
        scoped=scoped,
        payload=UpdateCodeTemplateRequest(title="Lock Order 2"),
        template_id=created.id,
        now_utc=t0 + dt.timedelta(seconds=5),
    )
    assert lock_calls == [(True, False)]
    db.close()

