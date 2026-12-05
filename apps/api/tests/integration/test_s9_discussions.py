from __future__ import annotations

import concurrent.futures
import datetime as dt
import os
import threading
import uuid

import httpx
import pytest
from sqlalchemy import func, select, text, update

from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models import (
    AuditLog,
    Classroom,
    ClassStudent,
    ClassTeacher,
    CodeTemplate,
    Contest,
    ContestProblem,
    ContestTargetClass,
    DiscussionReply,
    DiscussionThread,
    MediaAsset,
    ModerationLog,
    Organization,
    Problem,
    ProblemStatement,
    TemplateComment,
    TopicTag,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.contests.service import (
    PROBLEM_DISCUSSION_LOCKED_CODE,
    PROBLEM_DISCUSSION_LOCKED_MESSAGE,
)
from app.modules.problems.asset_gc import sweep_orphan_pending_assets
from app.modules.problems.asset_storage import AssetStorage
from app.modules.submissions.reconcile import reconcile_platform_counters

pytestmark = pytest.mark.integration

API_URL = os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")
SUPER_ADMIN_USERNAME = os.environ.get("BOOTSTRAP_SUPER_ADMIN_USERNAME", "admin")
SUPER_ADMIN_PASSWORD = os.environ.get("BOOTSTRAP_SUPER_ADMIN_PASSWORD", "")

MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _login(username: str, password: str) -> httpx.Client:
    client = httpx.Client(base_url=API_URL, timeout=20.0, follow_redirects=False)
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, f"login failed for {username}: {resp.status_code} {resp.text}"
    return client


def _upload_png(client: httpx.Client, *, headers: dict[str, str] | None = None) -> dict[str, str]:
    resp = client.post(
        "/api/v1/assets",
        files={"file": ("diagram.png", MINIMAL_PNG, "image/png")},
        headers=headers or {},
    )
    assert resp.status_code == 201, f"asset upload failed: {resp.status_code} {resp.text}"
    return resp.json()


@pytest.fixture(scope="module")
def db_ctx():
    settings = Settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    yield settings, engine, session_factory
    engine.dispose()


@pytest.fixture(scope="module")
def seeded_env(db_ctx):
    _settings, _engine, session_factory = db_ctx
    suffix = uuid.uuid4().hex[:8]
    pw = "S9DiscussionsPass#2026"
    pw_hash = hash_password(pw)

    with session_factory() as db:
        tags = db.execute(select(TopicTag).order_by(TopicTag.id.asc()).limit(3)).scalars().all()
        assert len(tags) >= 2, "expected seeded topic_tags"
        tag_ids = [t.id for t in tags]

        org_a = Organization(name=f"S9D Org A {suffix}", slug=f"s9d-org-a-{suffix}", status="active")
        org_b = Organization(name=f"S9D Org B {suffix}", slug=f"s9d-org-b-{suffix}", status="active")
        org_c = Organization(
            name=f"S9D Suspended {suffix}",
            slug=f"s9d-org-c-{suffix}",
            status="suspended",
        )
        db.add_all([org_a, org_b, org_c])
        db.flush()

        def mk_user(org_id: int, uname: str, dname: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=f"{uname}_{suffix}",
                display_name=dname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
                preferred_language="cpp20",
            )
            db.add(u)
            return u

        stu_a1 = mk_user(org_a.id, "s9d_stu_a1", "Alice A1", "student")
        stu_a2 = mk_user(org_a.id, "s9d_stu_a2", "Bob A2", "student")
        tch_a = mk_user(org_a.id, "s9d_tch_a", "Coach Alpha", "teacher")
        adm_a = mk_user(org_a.id, "s9d_adm_a", "Admin Alpha", "org_admin")
        stu_b = mk_user(org_b.id, "s9d_stu_b", "Carol B", "student")
        tch_b = mk_user(org_b.id, "s9d_tch_b", "Coach Beta", "teacher")
        adm_b = mk_user(org_b.id, "s9d_adm_b", "Admin Beta", "org_admin")
        db.flush()

        cls_a = Classroom(org_id=org_a.id, name=f"S9D Class A {suffix}", status="active")
        cls_b = Classroom(org_id=org_b.id, name=f"S9D Class B {suffix}", status="active")
        db.add_all([cls_a, cls_b])
        db.flush()
        db.add(ClassStudent(class_id=cls_a.id, student_id=stu_a1.id, org_id=org_a.id))

        code_pub = f"S9PUB{suffix[:4].upper()}"
        code_org_a = f"S9OA{suffix[:4].upper()}"
        prob_pub = Problem(
            problem_code=code_pub,
            visibility="platform_public",
            status="published",
            difficulty="medium",
            created_by=tch_a.id,
            origin_org_id=None,
        )
        prob_org_a = Problem(
            problem_code=code_org_a,
            visibility="org_only",
            status="published",
            difficulty="hard",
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
                    title="Public Contest Lock Problem",
                    description_md="Given $n$, compute shortest path.",
                    input_format_md="One integer n.",
                    output_format_md="Minimum distance.",
                    constraints_and_hints_md="",
                ),
                ProblemStatement(
                    problem_id=prob_org_a.id,
                    lang="zh",
                    title="Org A Exclusive Problem",
                    description_md="Org A only.",
                    input_format_md="One integer n.",
                    output_format_md="Answer.",
                    constraints_and_hints_md="",
                ),
            ]
        )
        db.commit()

        env = {
            "suffix": suffix,
            "pw": pw,
            "tag_ids": tag_ids,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "org_c_id": org_c.id,
            "cls_a_id": cls_a.id,
            "cls_b_id": cls_b.id,
            "prob_pub_id": prob_pub.id,
            "prob_pub_code": code_pub,
            "prob_org_a_id": prob_org_a.id,
            "prob_org_a_code": code_org_a,
            "stu_a1": (stu_a1.id, stu_a1.username),
            "stu_a2": (stu_a2.id, stu_a2.username),
            "tch_a": (tch_a.id, tch_a.username),
            "adm_a": (adm_a.id, adm_a.username),
            "stu_b": (stu_b.id, stu_b.username),
            "tch_b": (tch_b.id, tch_b.username),
            "adm_b": (adm_b.id, adm_b.username),
        }

    clients = {
        "super_admin": _login(SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD),
        "stu_a1": _login(env["stu_a1"][1], pw),
        "stu_a2": _login(env["stu_a2"][1], pw),
        "tch_a": _login(env["tch_a"][1], pw),
        "adm_a": _login(env["adm_a"][1], pw),
        "stu_b": _login(env["stu_b"][1], pw),
        "tch_b": _login(env["tch_b"][1], pw),
        "adm_b": _login(env["adm_b"][1], pw),
    }
    env["clients"] = clients
    yield env
    for c in clients.values():
        c.close()


def test_active_contest_problem_discussion_auto_lock_cross_org_and_end_restore(
    db_ctx, seeded_env
) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    adm_a: httpx.Client = seeded_env["clients"]["adm_a"]
    stu_b: httpx.Client = seeded_env["clients"]["stu_b"]
    prob_code = seeded_env["prob_pub_code"]
    prob_id = seeded_env["prob_pub_id"]

    forum_a = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "class_id": seeded_env["cls_a_id"],
            "category": "share",
            "title": "Org A General Forum Thread",
            "content": "Remains visible during a non-exam contest.",
        },
    )
    assert forum_a.status_code == 201, forum_a.text
    forum_a_id = forum_a.json()["id"]

    thread_asset = _upload_png(stu_a1)
    reply_asset = _upload_png(stu_a2)

    p_thread_a = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "problem",
            "problem_code": prob_code,
            "category": "qa",
            "title": "Org A Problem Discussion",
            "content": f"Diagram:\n\n![t]({thread_asset['url']})",
        },
    )
    assert p_thread_a.status_code == 201, p_thread_a.text
    p_thread_a_id = p_thread_a.json()["id"]

    p_reply_a = stu_a2.post(
        f"/api/v1/discussions/{p_thread_a_id}/replies",
        json={"content": f"Reply asset:\n\n![r]({reply_asset['url']})"},
    )
    assert p_reply_a.status_code == 201, p_reply_a.text
    p_reply_a_id = p_reply_a.json()["id"]

    p_thread_b = stu_b.post(
        "/api/v1/discussions",
        json={
            "scope_type": "problem",
            "problem_code": prob_code,
            "category": "solution",
            "title": "Org B Problem Discussion",
            "content": "Org B discussion on same public problem.",
        },
    )
    assert p_thread_b.status_code == 201, p_thread_b.text
    p_thread_b_id = p_thread_b.json()["id"]

    assert stu_a1.get(thread_asset["url"]).status_code == 200
    assert stu_a2.get(reply_asset["url"]).status_code == 200

    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    with session_factory() as db:
        contest = Contest(
            org_id=seeded_env["org_a_id"],
            title=f"Org A Running Contest {seeded_env['suffix']}",
            created_by=seeded_env["tch_a"][0],
            scoring_mode="icpc",
            enrollment_mode="classes",
            status="running",
            start_at=now - dt.timedelta(minutes=10),
            end_at=now + dt.timedelta(hours=1),
            is_exam_mode=False,
        )
        db.add(contest)
        db.flush()
        db.add(
            ContestTargetClass(
                contest_id=contest.id,
                class_id=seeded_env["cls_a_id"],
                org_id=seeded_env["org_a_id"],
            )
        )
        db.add(
            ContestProblem(
                contest_id=contest.id,
                problem_id=prob_id,
                org_id=seeded_env["org_a_id"],
                label="A",
                sort_order=0,
            )
        )
        db.commit()
        contest_id = contest.id

    try:
        for viewer in (stu_a1, tch_a, adm_a):
            home = viewer.get("/api/v1/home/activity?community=true")
            assert home.status_code == 200, home.text
            highlights = {item["id"] for item in home.json()["community"]["discussions"]}
            assert forum_a_id in highlights
            assert p_thread_a_id not in highlights
        for stu_client in (stu_a1, stu_a2):
            st = stu_client.get(f"/api/v1/problems/{prob_code}/discussion-status")
            assert st.status_code == 200
            assert st.json()["locked_by_active_contest"] is True
            assert st.json()["message"] == PROBLEM_DISCUSSION_LOCKED_MESSAGE

            for resp in (
                stu_client.get(f"/api/v1/discussions/{p_thread_a_id}"),
                stu_client.get("/api/v1/discussions", params={"problem_code": prob_code}),
                stu_client.post(
                    "/api/v1/discussions",
                    json={
                        "scope_type": "problem",
                        "problem_code": prob_code,
                        "category": "qa",
                        "title": "Blocked Post",
                        "content": "Blocked",
                    },
                ),
                stu_client.patch(f"/api/v1/discussions/{p_thread_a_id}", json={"title": "Blocked"}),
                stu_client.delete(f"/api/v1/discussions/{p_thread_a_id}"),
                stu_client.get(f"/api/v1/discussions/{p_thread_a_id}/replies"),
                stu_client.post(
                    f"/api/v1/discussions/{p_thread_a_id}/replies",
                    json={"content": "Blocked reply"},
                ),
                stu_client.post(f"/api/v1/discussions/{p_thread_a_id}/upvote"),
                stu_client.post(f"/api/v1/discussions/{p_thread_a_id}/replies/{p_reply_a_id}/upvote"),
                stu_client.get(thread_asset["url"]),
                stu_client.get(reply_asset["url"]),
            ):
                assert resp.status_code == 403, f"expected 403, got {resp.status_code} {resp.text}"
                body = resp.json()
                assert body["code"] == PROBLEM_DISCUSSION_LOCKED_CODE
                assert body["detail"] == PROBLEM_DISCUSSION_LOCKED_MESSAGE

            feed = stu_client.get("/api/v1/discussions")
            assert feed.status_code == 200
            feed_ids = {item["id"] for item in feed.json()["items"]}
            assert p_thread_a_id not in feed_ids
            assert forum_a_id in feed_ids

        for mod_client in (tch_a, adm_a):
            mod_detail = mod_client.get(f"/api/v1/discussions/{p_thread_a_id}")
            assert mod_detail.status_code == 200
            assert mod_detail.json()["locked_by_active_contest"] is True
            assert mod_detail.json()["lock_message"] == PROBLEM_DISCUSSION_LOCKED_MESSAGE
            assert mod_client.get(thread_asset["url"]).status_code == 200
            assert mod_client.get(reply_asset["url"]).status_code == 200

        st_b = stu_b.get(f"/api/v1/problems/{prob_code}/discussion-status")
        assert st_b.status_code == 200
        assert st_b.json()["locked_by_active_contest"] is False
        assert stu_b.get(f"/api/v1/discussions/{p_thread_b_id}").status_code == 200
        assert (
            stu_b.post(
                f"/api/v1/discussions/{p_thread_b_id}/replies",
                json={"content": "Org B still active!"},
            ).status_code
            == 201
        )
    finally:
        with session_factory() as db:
            db.execute(
                update(Contest)
                .where(Contest.id == contest_id)
                .values(status="ended", end_at=now - dt.timedelta(seconds=1))
            )
            db.commit()

    for stu_client in (stu_a1, stu_a2):
        st_after = stu_client.get(f"/api/v1/problems/{prob_code}/discussion-status")
        assert st_after.status_code == 200
        assert st_after.json()["locked_by_active_contest"] is False
        assert stu_client.get(f"/api/v1/discussions/{p_thread_a_id}").status_code == 200
        assert stu_client.get(thread_asset["url"]).status_code == 200
        assert stu_client.get(reply_asset["url"]).status_code == 200
        feed_after = stu_client.get("/api/v1/discussions")
        assert any(item["id"] == p_thread_a_id for item in feed_after.json()["items"])


def test_cross_org_404_and_exam_mode_403_before_role_checks(db_ctx, seeded_env) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    adm_a: httpx.Client = seeded_env["clients"]["adm_a"]
    stu_b: httpx.Client = seeded_env["clients"]["stu_b"]
    tch_b: httpx.Client = seeded_env["clients"]["tch_b"]
    adm_b: httpx.Client = seeded_env["clients"]["adm_b"]
    sa_client: httpx.Client = seeded_env["clients"]["super_admin"]

    asset_a = _upload_png(stu_a1)
    created = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "qa",
            "title": "Org A Isolation Thread",
            "content": f"Private to Org A\n\n![a]({asset_a['url']})",
        },
    )
    assert created.status_code == 201
    thread_id = created.json()["id"]

    rep = stu_a2.post(
        f"/api/v1/discussions/{thread_id}/replies",
        json={"content": "Org A reply"},
    )
    assert rep.status_code == 201
    reply_id = rep.json()["id"]

    for b_client in (stu_b, tch_b, adm_b):
        assert b_client.get(f"/api/v1/discussions/{thread_id}").status_code == 404
        assert b_client.patch(f"/api/v1/discussions/{thread_id}", json={"title": "x"}).status_code == 404
        assert b_client.delete(f"/api/v1/discussions/{thread_id}").status_code == 404
        assert b_client.get(f"/api/v1/discussions/{thread_id}/replies").status_code == 404
        assert (
            b_client.post(f"/api/v1/discussions/{thread_id}/replies", json={"content": "x"}).status_code
            == 404
        )
        assert b_client.post(f"/api/v1/discussions/{thread_id}/upvote").status_code == 404
        assert b_client.get(asset_a["url"]).status_code == 404
        assert (
            b_client.get(
                f"/api/v1/problems/{seeded_env['prob_org_a_code']}/discussion-status"
            ).status_code
            == 404
        )

    assert adm_b.post(f"/api/v1/discussions/{thread_id}/pin", json={"is_pinned": True}).status_code == 404
    assert adm_b.post(f"/api/v1/discussions/{thread_id}/lock", json={"is_locked": True}).status_code == 404
    assert adm_b.post(f"/api/v1/discussions/{thread_id}/restore", json={}).status_code == 404
    assert (
        sa_client.get(
            f"/api/v1/discussions/{thread_id}",
            headers={"X-Acting-Org-Id": str(seeded_env["org_b_id"])},
        ).status_code
        == 404
    )

    susp_resp = sa_client.post(
        "/api/v1/discussions",
        headers={"X-Acting-Org-Id": str(seeded_env["org_c_id"])},
        json={
            "scope_type": "org_forum",
            "category": "qa",
            "title": "Blocked in suspended org",
            "content": "Body",
        },
    )
    assert susp_resp.status_code == 403
    assert susp_resp.json()["code"] == "ORG_INACTIVE"

    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    with session_factory() as db:
        exam = Contest(
            org_id=seeded_env["org_a_id"],
            title=f"Org A Exam {seeded_env['suffix']}",
            created_by=seeded_env["tch_a"][0],
            scoring_mode="oi",
            enrollment_mode="classes",
            status="running",
            start_at=now - dt.timedelta(minutes=5),
            end_at=now + dt.timedelta(hours=1),
            is_exam_mode=True,
            lock_workspace_tree=True,
            single_device_lock=False,
        )
        db.add(exam)
        db.flush()
        db.add(
            ContestTargetClass(
                contest_id=exam.id,
                class_id=seeded_env["cls_a_id"],
                org_id=seeded_env["org_a_id"],
            )
        )
        db.commit()
        exam_id = exam.id

    try:
        for resp in (
            stu_a1.get("/api/v1/home/activity?live=true"),
            stu_a1.get("/api/v1/home/activity?community=true"),
            stu_a1.get("/api/v1/discussions"),
            stu_a1.get("/api/v1/discussions/classes"),
            stu_a1.get(f"/api/v1/discussions/{thread_id}"),
            stu_a1.post(
                "/api/v1/discussions",
                json={"scope_type": "org_forum", "category": "qa", "title": "x", "content": "y"},
            ),
            stu_a1.post(f"/api/v1/discussions/{thread_id}/pin", json={"is_pinned": True}),
            stu_a1.post(f"/api/v1/discussions/{thread_id}/lock", json={"is_locked": True}),
            stu_a1.post(f"/api/v1/discussions/{thread_id}/restore", json={}),
            stu_a1.post(f"/api/v1/discussions/{thread_id}/replies/{reply_id}/restore", json={}),
            stu_a1.get(f"/api/v1/problems/{seeded_env['prob_pub_code']}/discussion-status"),
            stu_a1.get(asset_a["url"]),
            stu_a1.post("/api/v1/assets", files={"file": ("x.png", MINIMAL_PNG, "image/png")}),
        ):
            assert resp.status_code == 403, f"expected 403 EXAM_MODE_ACTIVE, got {resp.status_code} {resp.text}"
            assert resp.json()["code"] == "EXAM_MODE_ACTIVE"

        assert stu_a2.get(f"/api/v1/discussions/{thread_id}").status_code == 200
        assert tch_a.get(f"/api/v1/discussions/{thread_id}").status_code == 200
        assert adm_a.get(f"/api/v1/discussions/{thread_id}").status_code == 200
    finally:
        with session_factory() as db:
            db.execute(
                update(Contest)
                .where(Contest.id == exam_id)
                .values(status="ended", end_at=now - dt.timedelta(seconds=1))
            )
            db.commit()


def test_mysql_ngram_fulltext_search_chinese_and_english(seeded_env) -> None:
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_b: httpx.Client = seeded_env["clients"]["stu_b"]

    t_zh = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "share",
            "title": "线段树区间更新技巧",
            "content": "使用懒标记优化区间加法查询，时间复杂度 O(log n)。",
        },
    )
    assert t_zh.status_code == 201
    t_zh_id = t_zh.json()["id"]

    t_en = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "solution",
            "title": "Dijkstra Priority Queue Notes",
            "content": "Avoid stale entries in binary heap when relaxing shortest path edges.",
        },
    )
    assert t_en.status_code == 201
    t_en_id = t_en.json()["id"]

    t_b = stu_b.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "share",
            "title": "线段树 Org B 私有讨论",
            "content": "Org B only.",
        },
    )
    assert t_b.status_code == 201
    t_b_id = t_b.json()["id"]

    res_zh = stu_a1.get("/api/v1/discussions", params={"q": "线段树"})
    assert res_zh.status_code == 200
    zh_ids = {item["id"] for item in res_zh.json()["items"]}
    assert t_zh_id in zh_ids
    assert t_b_id not in zh_ids

    res_content = stu_a1.get("/api/v1/discussions", params={"q": "懒标记"})
    assert res_content.status_code == 200
    assert any(item["id"] == t_zh_id for item in res_content.json()["items"])

    res_en = stu_a1.get("/api/v1/discussions", params={"q": "Dijkstra"})
    assert res_en.status_code == 200
    assert any(item["id"] == t_en_id for item in res_en.json()["items"])

    res_one = stu_a1.get("/api/v1/discussions", params={"q": "树"})
    assert res_one.status_code == 200
    assert any(item["id"] == t_zh_id for item in res_one.json()["items"])


def test_two_level_replies_lock_tombstone_restore_accepted_answer_and_moderation_logs(
    db_ctx, seeded_env
) -> None:
    settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    adm_a: httpx.Client = seeded_env["clients"]["adm_a"]
    adm_b: httpx.Client = seeded_env["clients"]["adm_b"]

    with session_factory() as db:
        audit_before = int(db.execute(select(func.count(AuditLog.id))).scalar_one())

    assert (
        stu_a1.post(
            "/api/v1/discussions",
            json={
                "scope_type": "org_forum",
                "category": "announcement",
                "title": "Unauthorized",
                "content": "Nope",
            },
        ).status_code
        == 403
    )

    ann = tch_a.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "class_id": seeded_env["cls_a_id"],
            "category": "announcement",
            "title": "Weekly Training Announcement",
            "content": "Practice starts at 19:00.",
        },
    )
    assert ann.status_code == 201
    ann_id = ann.json()["id"]

    asset = _upload_png(stu_a1)
    qa = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "qa",
            "title": "Indented code & Q&A test",
            "content": f"    int mid = (l + r) >> 1;\n\n![fig]({asset['url']})",
        },
    )
    assert qa.status_code == 201
    qa_data = qa.json()
    qa_id = qa_data["id"]
    assert qa_data["content"].startswith("    int mid = (l + r) >> 1;")

    pin_res = tch_a.post(
        f"/api/v1/discussions/{ann_id}/pin",
        json={"is_pinned": True, "reason": "Important notice"},
    )
    assert pin_res.status_code == 200
    assert pin_res.json()["is_pinned"] is True
    feed_items = stu_a1.get("/api/v1/discussions", params={"scope_type": "org_forum"}).json()["items"]
    assert feed_items[0]["id"] == ann_id

    r1 = stu_a2.post(
        f"/api/v1/discussions/{qa_id}/replies",
        json={"content": "    return mid;\nRoot reply with indent"},
    )
    assert r1.status_code == 201
    r1_id = r1.json()["id"]
    assert r1.json()["content"].startswith("    return mid;")

    r2 = stu_a1.post(
        f"/api/v1/discussions/{qa_id}/replies",
        json={"content": "Follow-up on root", "parent_reply_id": r1_id},
    )
    assert r2.status_code == 201
    r2_id = r2.json()["id"]
    assert r2.json()["root_reply_id"] == r1_id
    assert r2.json()["reply_to_user"]["id"] == seeded_env["stu_a2"][0]

    r3 = tch_a.post(
        f"/api/v1/discussions/{qa_id}/replies",
        json={"content": "Replying to 2nd level normalizes to root", "parent_reply_id": r2_id},
    )
    assert r3.status_code == 201
    assert r3.json()["root_reply_id"] == r1_id
    assert r3.json()["reply_to_user"]["id"] == seeded_env["stu_a1"][0]

    assert tch_a.post(f"/api/v1/discussions/{ann_id}/accept-reply/{r1_id}").status_code == 422
    acc = stu_a1.post(f"/api/v1/discussions/{qa_id}/accept-reply/{r1_id}")
    assert acc.status_code == 200
    assert acc.json()["accepted_reply_id"] == r1_id

    u1 = stu_a2.post(f"/api/v1/discussions/{qa_id}/upvote")
    assert u1.status_code == 200 and u1.json()["upvote_count"] == 1
    u2 = stu_a2.post(f"/api/v1/discussions/{qa_id}/upvote")
    assert u2.status_code == 200 and u2.json()["upvote_count"] == 1
    ru1 = stu_a1.post(f"/api/v1/discussions/{qa_id}/replies/{r1_id}/upvote")
    assert ru1.status_code == 200 and ru1.json()["upvote_count"] == 1

    lock_res = tch_a.post(
        f"/api/v1/discussions/{qa_id}/lock",
        json={"is_locked": True, "reason": "Locked for review"},
    )
    assert lock_res.status_code == 200 and lock_res.json()["is_locked"] is True
    for client in (stu_a1, tch_a, adm_a):
        blocked = client.post(
            f"/api/v1/discussions/{qa_id}/replies",
            json={"content": "Blocked while locked"},
        )
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "THREAD_LOCKED"
    edit_blocked = stu_a2.patch(
        f"/api/v1/discussions/{qa_id}/replies/{r1_id}",
        json={"content": "Blocked edit"},
    )
    assert edit_blocked.status_code == 403 and edit_blocked.json()["code"] == "THREAD_LOCKED"

    unlock_res = tch_a.post(
        f"/api/v1/discussions/{qa_id}/lock",
        json={"is_locked": False, "reason": "Reopened"},
    )
    assert unlock_res.status_code == 200 and unlock_res.json()["is_locked"] is False

    del_r1 = tch_a.request(
        "DELETE",
        f"/api/v1/discussions/{qa_id}/replies/{r1_id}",
        json={"reason": "Outdated answer"},
    )
    assert del_r1.status_code == 200
    assert del_r1.json()["reply_count"] == 2
    assert stu_a1.get(f"/api/v1/discussions/{qa_id}").json()["accepted_reply_id"] is None

    tree = stu_a1.get(f"/api/v1/discussions/{qa_id}/replies").json()
    assert len(tree["items"]) == 1
    assert tree["items"][0]["is_deleted"] is True
    assert tree["items"][0]["content"] == "[Deleted]"
    assert len(tree["items"][0]["replies"]) == 2

    rest_r1 = adm_a.post(
        f"/api/v1/discussions/{qa_id}/replies/{r1_id}/restore",
        json={"reason": "Restored after review"},
    )
    assert rest_r1.status_code == 200
    assert rest_r1.json()["is_deleted"] is False
    assert stu_a1.get(f"/api/v1/discussions/{qa_id}").json()["reply_count"] == 3

    del_t = tch_a.request(
        "DELETE",
        f"/api/v1/discussions/{qa_id}",
        json={"reason": "Temporary hide"},
    )
    assert del_t.status_code == 200
    assert stu_a1.get(f"/api/v1/discussions/{qa_id}").status_code == 404
    assert stu_a1.get(asset["url"]).status_code == 404
    assert adm_a.get(asset["url"]).status_code == 200

    with session_factory() as db:
        swept = sweep_orphan_pending_assets(
            db,
            AssetStorage(settings.assets_dir),
            now=dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(hours=48),
        )
        assert swept >= 0
        asset_row = db.execute(
            select(MediaAsset).where(MediaAsset.public_id == asset["public_id"])
        ).scalar_one()
        assert asset_row.status == "attached"
        assert asset_row.attached_target_type == "discussion_thread"

    rest_t = adm_a.post(f"/api/v1/discussions/{qa_id}/restore", json={"reason": "Restore Q&A"})
    assert rest_t.status_code == 200
    assert stu_a1.get(f"/api/v1/discussions/{qa_id}").status_code == 200
    assert stu_a1.get(asset["url"]).status_code == 200

    assert stu_a1.get("/api/v1/moderation/logs").status_code == 403
    assert tch_a.get("/api/v1/moderation/logs").status_code == 200
    assert tch_a.get(
        "/api/v1/moderation/logs", params={"actor_user_id": seeded_env["tch_a"][0]}
    ).status_code == 403
    logs = adm_a.get(
        "/api/v1/moderation/logs",
        params={"actor_user_id": seeded_env["tch_a"][0], "page_size": 50},
    )
    assert logs.status_code == 200
    actions = {row["action"] for row in logs.json()["items"]}
    assert {"pin_thread", "lock_thread", "unlock_thread", "delete_reply", "delete_thread"}.issubset(
        actions
    )
    assert all(row["actor_user_id"] == seeded_env["tch_a"][0] for row in logs.json()["items"])

    logs_b = adm_b.get("/api/v1/moderation/logs", params={"target_id": qa_id})
    assert logs_b.status_code == 200
    assert logs_b.json()["total"] == 0

    with session_factory() as db:
        audit_after = int(db.execute(select(func.count(AuditLog.id))).scalar_one())
        assert audit_after == audit_before


def test_ugc_xss_external_image_svg_and_quota_rejections(db_ctx, seeded_env) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]

    bad_payloads = [
        "<script>alert(1)</script>",
        '<img src="x" onerror="alert(1)" />',
        "<custom-tag attr=1>hi</custom-tag>",
        "![hotlink](https://evil.example/pic.png)",
        "[click](javascript:alert(1))",
        "![svg](data:image/svg+xml;base64,PHN2Zz4=)",
    ]
    for bad in bad_payloads:
        resp = stu_a1.post(
            "/api/v1/discussions",
            json={
                "scope_type": "org_forum",
                "category": "qa",
                "title": "Bad UGC",
                "content": bad,
            },
        )
        assert resp.status_code == 422, f"expected 422 for {bad!r}, got {resp.status_code} {resp.text}"

    eleven_imgs = "\n".join(f"![i{i}](/api/v1/assets/{uuid.uuid4()})" for i in range(11))
    too_many = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "share",
            "title": "Eleven images",
            "content": eleven_imgs,
        },
    )
    assert too_many.status_code == 422
    assert too_many.json()["code"] == "UGC_TOO_MANY_IMAGES"

    svg_resp = stu_a1.post(
        "/api/v1/assets",
        files={"file": ("evil.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml")},
    )
    assert svg_resp.status_code == 400
    assert svg_resp.json()["code"] == "INVALID_IMAGE_FORMAT"

    with session_factory() as db:
        org = db.get(Organization, seeded_env["org_a_id"])
        assert org is not None
        orig_quota = org.max_storage_bytes
        org.max_storage_bytes = int(org.storage_used_bytes) + 10
        db.commit()

    try:
        quota_resp = stu_a1.post(
            "/api/v1/assets",
            files={"file": ("over.png", MINIMAL_PNG, "image/png")},
        )
        assert quota_resp.status_code == 422
        assert quota_resp.json()["code"] == "STORAGE_QUOTA_EXCEEDED"
    finally:
        with session_factory() as db:
            org = db.get(Organization, seeded_env["org_a_id"])
            assert org is not None
            org.max_storage_bytes = orig_quota
            db.commit()


def test_concurrent_same_org_asset_attaching_writes_zero_deadlocks(seeded_env) -> None:
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]

    base_thread = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "qa",
            "title": "Concurrency Target Thread",
            "content": "Target for concurrent asset-attaching replies",
        },
    )
    assert base_thread.status_code == 201
    target_thread_id = base_thread.json()["id"]

    workers = 8
    assets = [_upload_png(stu_a1) for _ in range(workers)]
    barrier = threading.Barrier(workers)

    def run_worker(idx: int) -> int:
        barrier.wait(timeout=15)
        if idx % 2 == 0:
            r = stu_a1.post(
                "/api/v1/discussions",
                json={
                    "scope_type": "org_forum",
                    "category": "share",
                    "title": f"Concurrent Thread {idx}",
                    "content": f"Worker {idx}\n\n![w]({assets[idx]['url']})",
                },
            )
            return r.status_code
        r = stu_a1.post(
            f"/api/v1/discussions/{target_thread_id}/replies",
            json={"content": f"Concurrent Reply {idx}\n\n![w]({assets[idx]['url']})"},
        )
        return r.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        statuses = list(pool.map(run_worker, range(workers)))

    assert statuses == [201] * workers, f"unexpected concurrent statuses: {statuses}"
    detail = stu_a1.get(f"/api/v1/discussions/{target_thread_id}").json()
    assert detail["reply_count"] == workers // 2


def test_reconcile_platform_counters_heals_all_five_community_counters_mysql(
    db_ctx, seeded_env
) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]

    t = stu_a1.post(
        "/api/v1/discussions",
        json={
            "scope_type": "org_forum",
            "category": "qa",
            "title": "Reconcile Community Counters Thread",
            "content": "Counter self-healing verification",
        },
    )
    assert t.status_code == 201
    thread_id = t.json()["id"]

    r = stu_a2.post(
        f"/api/v1/discussions/{thread_id}/replies",
        json={"content": "Reply for counter reconcile"},
    )
    assert r.status_code == 201
    reply_id = r.json()["id"]
    assert stu_a2.post(f"/api/v1/discussions/{thread_id}/upvote").status_code == 200
    assert stu_a1.post(f"/api/v1/discussions/{thread_id}/replies/{reply_id}/upvote").status_code == 200

    tpl = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Reconcile Template",
            "language": "cpp20",
            "code": "int main() { return 0; }",
            "topic_tag_ids": [seeded_env["tag_ids"][0]],
            "visibility": "org_shared",
        },
    )
    assert tpl.status_code == 201
    template_id = tpl.json()["id"]
    cmt = stu_a2.post(
        f"/api/v1/templates/{template_id}/comments",
        json={"content": "Template comment for reconcile"},
    )
    assert cmt.status_code == 201
    comment_id = cmt.json()["id"]
    assert stu_a2.post(f"/api/v1/templates/{template_id}/upvote").status_code == 200
    assert (
        stu_a1.post(f"/api/v1/templates/{template_id}/comments/{comment_id}/upvote").status_code
        == 200
    )

    with session_factory() as db:
        db.execute(
            text(
                "UPDATE discussion_threads SET reply_count = 42, upvote_count = 99 WHERE id = :id"
            ),
            {"id": thread_id},
        )
        db.execute(
            text("UPDATE discussion_replies SET upvote_count = 88 WHERE id = :id"),
            {"id": reply_id},
        )
        db.execute(
            text("UPDATE code_templates SET upvote_count = 77 WHERE id = :id"),
            {"id": template_id},
        )
        db.execute(
            text("UPDATE template_comments SET upvote_count = 66 WHERE id = :id"),
            {"id": comment_id},
        )
        db.commit()

        report1 = reconcile_platform_counters(db)
        assert report1.discussion_threads_reply_count_updated >= 1
        assert report1.discussion_threads_upvote_count_updated >= 1
        assert report1.discussion_replies_upvote_count_updated >= 1
        assert report1.code_templates_upvote_count_updated >= 1
        assert report1.template_comments_upvote_count_updated >= 1

        assert db.get(DiscussionThread, thread_id).reply_count == 1  # type: ignore[union-attr]
        assert db.get(DiscussionThread, thread_id).upvote_count == 1  # type: ignore[union-attr]
        assert db.get(DiscussionReply, reply_id).upvote_count == 1  # type: ignore[union-attr]
        assert db.get(CodeTemplate, template_id).upvote_count == 1  # type: ignore[union-attr]
        assert db.get(TemplateComment, comment_id).upvote_count == 1  # type: ignore[union-attr]

        report2 = reconcile_platform_counters(db)
        assert report2.discussion_threads_reply_count_updated == 0
        assert report2.discussion_threads_upvote_count_updated == 0
        assert report2.discussion_replies_upvote_count_updated == 0
        assert report2.code_templates_upvote_count_updated == 0
        assert report2.template_comments_upvote_count_updated == 0


def test_private_upsolving_discussion_visibility(db_ctx, seeded_env) -> None:
    _, _, sessions = db_ctx
    org = seeded_env["org_a_id"]
    teacher = seeded_env["tch_a"][0]
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    code = f"UP{seeded_env['suffix'].upper()}"
    with sessions() as db:
        problem = Problem(problem_code=code, visibility="private", status="published",
                          difficulty="medium", created_by=teacher, origin_org_id=org)
        contest = Contest(org_id=org, created_by=teacher, title="Class practice",
                          scoring_mode="icpc", enrollment_mode="classes", status="ended",
                          start_at=now - dt.timedelta(hours=2), end_at=now - dt.timedelta(hours=1),
                          upsolving_enabled=True)
        db.add_all([problem, contest])
        db.flush()
        db.add(ContestProblem(contest_id=contest.id, org_id=org, problem_id=problem.id,
                              label="A", sort_order=0))
        db.add(ContestTargetClass(contest_id=contest.id, org_id=org, class_id=seeded_env["cls_a_id"]))
        db.commit()

    clients = seeded_env["clients"]
    title = "Postmatch recurrence"
    path = "/api/v1/discussions"
    response = clients["stu_a1"].post(path, json={
        "scope_type": "problem", "problem_code": code, "category": "qa",
        "title": title, "content": "Can the state be smaller?",
    })
    assert response.status_code == 201, response.text
    thread_id = response.json()["id"]
    for role in ("stu_a1", "stu_a2", "stu_b"):
        client = clients[role]
        eligible = role == "stu_a1"
        assert client.get(f"{path}/{thread_id}").status_code == (200 if eligible else 404)
        home = client.get("/api/v1/home/activity?community=true")
        assert home.status_code == 200, home.text
        assert any(item["id"] == thread_id for item in home.json()["community"]["discussions"]) == eligible
        for params in ({}, {"q": title}, {"problem_code": code}):
            result = client.get(path, params=params)
            if "problem_code" in params and not eligible:
                assert result.status_code == 404
                continue
            assert result.status_code == 200
            assert any(item["id"] == thread_id for item in result.json()["items"]) == eligible


@pytest.mark.parametrize("target", ["discussion_thread", "discussion_reply"])
def test_image_edit_replaces_only_current_target(db_ctx, seeded_env, target) -> None:
    _, _, sessions = db_ctx
    author = seeded_env["clients"]["stu_a2"]
    reader = seeded_env["clients"]["stu_a1"]
    path = "/api/v1/discussions"
    thread = author.post(path, json={"scope_type": "org_forum", "category": "qa",
                                     "title": "Illustrated solution", "content": "Initial content"})
    assert thread.status_code == 201
    path += f"/{thread.json()['id']}"
    if target == "discussion_reply":
        reply = author.post(f"{path}/replies", json={"content": "Initial answer"})
        assert reply.status_code == 201
        path += f"/replies/{reply.json()['id']}"
    first, second = [_upload_png(author)["url"] for _ in range(2)]
    foreign = _upload_png(reader)["url"]

    def edit(url):
        return author.patch(path, json={"content": f"![figure]({url})"})

    assert edit(first).status_code == 200
    assert edit(foreign).status_code == 404
    assert reader.get(first).status_code == 200
    assert edit(second).status_code == 200
    assert reader.get(first).status_code == 404
    assert reader.get(second).status_code == 200
    # Two unconditional edits can both commit. Only the final content owns an image.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        assert all(r.status_code == 200 for r in pool.map(edit, (first, second)))
    with sessions() as db:
        target_id = int(path.split("/")[-1])
        row = db.get(DiscussionThread if target == "discussion_thread" else DiscussionReply, target_id)
        attached = db.scalars(select(MediaAsset.public_id).where(
            MediaAsset.attached_target_type == target, MediaAsset.attached_target_id == target_id,
        )).all()
        assert len(attached) == 1
        assert row.content == f"![figure](/api/v1/assets/{attached[0]})"
    assert author.patch(path, json={"content": "Text only"}).status_code == 200
    with sessions() as db:
        for url in (first, second, foreign):
            asset = db.scalar(select(MediaAsset).where(MediaAsset.public_id == url.split("/")[-1]))
            assert (asset.status, asset.attached_target_type, asset.attached_target_id) == ("pending", None, None)


def test_role_home_activity(db_ctx, seeded_env) -> None:
    clients = seeded_env["clients"]
    admin = clients["adm_a"]
    class_id = seeded_env["cls_a_id"]
    _, _, sessions = db_ctx
    with sessions() as db:
        db.add(ClassTeacher(org_id=seeded_env["org_a_id"], class_id=class_id,
                            teacher_id=seeded_env["tch_a"][0]))
        db.commit()

    live = admin.post("/api/v1/live-sessions", json={"class_id": class_id, "title": "Class practice"})
    assert live.status_code == 201, live.text
    session_id = live.json()["public_id"]
    for visibility in ("org_shared", "private"):
        template = clients["stu_a1"].post("/api/v1/templates", json={
            "title": f"{visibility} recurrence", "visibility": visibility,
            "code": "int dp[10];", "language": "cpp20", "topic_tag_ids": seeded_env["tag_ids"][:1],
        })
        assert template.status_code == 201, template.text
        if visibility == "org_shared":
            verified = admin.post(f"/api/v1/templates/{template.json()['id']}/verify")
            assert verified.status_code == 200, verified.text

    for role in ("stu_a1", "stu_a2", "tch_a", "adm_a", "adm_b"):
        result = clients[role].get("/api/v1/home/activity?live=true&community=true&moderation=true")
        assert result.status_code == 200, result.text
        activity = result.json()
        sessions_visible = [item["public_id"] for item in activity["live_classes"]]
        assert (session_id in sessions_visible) == (role in {"stu_a1", "tch_a", "adm_a"})
        feed = activity["community"]
        titles = [item["title"] for item in feed["templates"]]
        assert "private recurrence" not in titles
        assert ("org_shared recurrence" in titles) == (role != "adm_b")
        if role == "adm_a":
            assert feed["moderation_count"] >= 1
        if role.startswith("adm_"):
            assert feed["moderation_count"] == clients[role].get("/api/v1/moderation/logs").json()["total"]
        else:
            assert feed["moderation_count"] is None

    assert admin.get("/api/v1/home/activity?live=true").json()["community"] is None
    assert admin.get("/api/v1/home/activity?community=true").json()["live_classes"] is None
    assert clients["super_admin"].get("/api/v1/home/activity?live=true").status_code == 400
    with sessions() as db:
        db.get(Classroom, class_id).status = "archived"
        db.commit()
    assert admin.get("/api/v1/home/activity?live=true").json()["live_classes"] == []
    with sessions() as db:
        db.get(Classroom, class_id).status = "active"
        db.commit()
    assert admin.post(f"/api/v1/live-sessions/{session_id}/end", json={}).status_code == 200
    assert admin.get("/api/v1/home/activity?live=true").json()["live_classes"] == []
