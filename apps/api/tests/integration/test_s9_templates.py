from __future__ import annotations

import concurrent.futures
import datetime as dt
import os
import threading
import uuid

import httpx
import pytest
from sqlalchemy import func, inspect, select, text

from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.models import (
    AuditLog,
    Classroom,
    ClassStudent,
    Contest,
    ContestTargetClass,
    MediaAsset,
    ModerationLog,
    Organization,
    TopicTag,
    User,
)
from app.modules.auth.passwords import hash_password
from app.modules.problems.asset_gc import sweep_orphan_pending_assets
from app.modules.problems.asset_storage import AssetStorage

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
    pw = "S9TemplatesPass#2026"
    pw_hash = hash_password(pw)

    with session_factory() as db:
        tags = db.execute(select(TopicTag).order_by(TopicTag.id.asc()).limit(5)).scalars().all()
        assert len(tags) >= 4, "expected seeded topic_tags"
        tag_ids = [t.id for t in tags]

        org_a = Organization(name=f"S9 Org A {suffix}", slug=f"s9-org-a-{suffix}", status="active")
        org_b = Organization(name=f"S9 Org B {suffix}", slug=f"s9-org-b-{suffix}", status="active")
        org_c = Organization(
            name=f"S9 Suspended {suffix}",
            slug=f"s9-org-c-{suffix}",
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

        stu_a1 = mk_user(org_a.id, "s9_stu_a1", "Alice A1", "student")
        stu_a2 = mk_user(org_a.id, "s9_stu_a2", "Bob A2", "student")
        stu_a_dis = mk_user(org_a.id, "s9_stu_adis", "Disabled Dan", "student")
        tch_a = mk_user(org_a.id, "s9_tch_a", "Coach Chen", "teacher")
        adm_a = mk_user(org_a.id, "s9_adm_a", "Admin A", "org_admin")
        stu_b = mk_user(org_b.id, "s9_stu_b", "Carol B", "student")
        tch_b = mk_user(org_b.id, "s9_tch_b", "Teacher B", "teacher")
        adm_b = mk_user(org_b.id, "s9_adm_b", "Admin B", "org_admin")
        db.flush()

        cls_a = Classroom(org_id=org_a.id, name=f"S9 Class A {suffix}", status="active")
        db.add(cls_a)
        db.flush()
        db.add(ClassStudent(class_id=cls_a.id, student_id=stu_a1.id, org_id=org_a.id))
        db.commit()

        env = {
            "pw": pw,
            "tag_ids": tag_ids,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "org_c_id": org_c.id,
            "cls_a_id": cls_a.id,
            "stu_a1": (stu_a1.id, stu_a1.username),
            "stu_a2": (stu_a2.id, stu_a2.username),
            "stu_a_dis": (stu_a_dis.id, stu_a_dis.username),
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
        "stu_a_dis": _login(env["stu_a_dis"][1], pw),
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


def test_mysql_44_table_schema_triggers_and_fulltext_columns(db_ctx) -> None:
    _settings, engine, _session_factory = db_ctx
    insp = inspect(engine)
    tables = set(insp.get_table_names()) - {"alembic_version"}
    assert len(tables) == 44, f"expected exact 44 tables, got {len(tables)}: {sorted(tables)}"
    expected_s9 = {
        "code_templates",
        "code_template_topic_tags",
        "code_template_revisions",
        "template_comments",
        "discussion_threads",
        "discussion_replies",
        "content_upvotes",
        "moderation_logs",
    }
    assert expected_s9.issubset(tables)

    with engine.connect() as conn:
        head = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert head == "20261206_0016"
        triggers = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = DATABASE()"
            )
        ).scalar_one()
        assert triggers == 0

        ngram_size = conn.execute(text("SELECT @@ngram_token_size")).scalar_one()
        assert int(ngram_size) == 2

        ft_tpl_cols = conn.execute(
            text(
                "SELECT COLUMN_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'code_templates' "
                "AND INDEX_NAME = 'ft_code_templates_search' ORDER BY SEQ_IN_INDEX"
            )
        ).scalars().all()
        assert list(ft_tpl_cols) == ["title", "notes", "free_tags_text"]
        assert "code" not in ft_tpl_cols

        ft_disc_cols = conn.execute(
            text(
                "SELECT COLUMN_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'discussion_threads' "
                "AND INDEX_NAME = 'ft_discussion_threads_search' ORDER BY SEQ_IN_INDEX"
            )
        ).scalars().all()
        assert list(ft_disc_cols) == ["title", "content"]


def test_template_crud_validation_revisions_and_rollback(seeded_env) -> None:
    stu1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu2: httpx.Client = seeded_env["clients"]["stu_a2"]
    tch: httpx.Client = seeded_env["clients"]["tch_a"]
    t1, t2, t3, t4 = seeded_env["tag_ids"][:4]

    assert stu1.post(
        "/api/v1/templates",
        json={
            "title": "Bad Lang",
            "language": "rust",
            "code": "fn main() {}",
            "topic_tag_ids": [t1],
        },
    ).status_code == 422

    assert stu1.post(
        "/api/v1/templates",
        json={
            "title": "Too Big Code",
            "language": "cpp20",
            "code": "x" * (128 * 1024 + 1),
            "topic_tag_ids": [t1],
        },
    ).status_code == 422

    assert stu1.post(
        "/api/v1/templates",
        json={
            "title": "Too Many Tags",
            "language": "cpp20",
            "code": "int main() {}",
            "topic_tag_ids": [t1, t2, t3, t4],
        },
    ).status_code == 422

    assert stu1.post(
        "/api/v1/templates",
        json={
            "title": "Too Many Free Tags",
            "language": "cpp20",
            "code": "int main() {}",
            "topic_tag_ids": [t1],
            "free_tags": ["a", "b", "c", "d", "e", "f"],
        },
    ).status_code == 422

    r_create = stu1.post(
        "/api/v1/templates",
        json={
            "title": "Fast Power Mod",
            "language": "cpp20",
            "code": "long long qpow(long long a, long long b, long long m) { return 1; }",
            "notes": "Binary exponentiation in $O(\\log b)$.",
            "topic_tag_ids": [t1, t2],
            "free_tags": ["fast-pow", "FAST-POW", "math-helper"],
            "visibility": "org_shared",
            "change_note": "Initial binary exponentiation",
        },
    )
    assert r_create.status_code == 201, r_create.text
    tpl = r_create.json()
    tpl_id = tpl["id"]
    assert tpl["is_verified"] is False
    assert tpl["current_revision_no"] == 1
    assert tpl["revision_count"] == 1
    assert tpl["free_tags"] == ["fast-pow", "math-helper"]

    r_tch_shared = tch.post(
        "/api/v1/templates",
        json={
            "title": "Teacher Auto Verified Template",
            "language": "python3",
            "code": "def solve():\n    pass\n",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert r_tch_shared.status_code == 201, r_tch_shared.text
    assert r_tch_shared.json()["is_verified"] is True

    r_tch_priv = tch.post(
        "/api/v1/templates",
        json={
            "title": "Teacher Private Draft",
            "language": "go",
            "code": "package main\nfunc main() {}\n",
            "topic_tag_ids": [t1],
            "visibility": "private",
        },
    )
    assert r_tch_priv.status_code == 201
    assert r_tch_priv.json()["is_verified"] is False

    assert stu2.patch(f"/api/v1/templates/{tpl_id}", json={"title": "Hijack"}).status_code == 403

    r_edit = stu1.patch(
        f"/api/v1/templates/{tpl_id}",
        json={
            "code": "long long qpow(long long a, long long b, long long m) { long long r = 1; while (b) { if (b & 1) r = r * a % m; a = a * a % m; b >>= 1; } return r; }",
            "change_note": "Implement full loop",
        },
    )
    assert r_edit.status_code == 200, r_edit.text
    edited = r_edit.json()
    assert edited["current_revision_no"] == 2
    assert edited["revision_count"] == 2

    r_meta_only = stu1.patch(
        f"/api/v1/templates/{tpl_id}",
        json={"free_tags": ["fast-pow", "mod-math"]},
    )
    assert r_meta_only.status_code == 200
    assert r_meta_only.json()["current_revision_no"] == 2

    r_revs = stu2.get(f"/api/v1/templates/{tpl_id}/revisions")
    assert r_revs.status_code == 200
    revs = r_revs.json()["items"]
    assert [r["revision_no"] for r in revs] == [2, 1]
    assert revs[0]["change_note"] == "Implement full loop"
    assert revs[1]["change_note"] == "Initial binary exponentiation"

    assert stu2.post(f"/api/v1/templates/{tpl_id}/revisions/1/rollback").status_code == 403

    r_rb = stu1.post(f"/api/v1/templates/{tpl_id}/revisions/1/rollback")
    assert r_rb.status_code == 200, r_rb.text
    rb = r_rb.json()
    assert rb["current_revision_no"] == 3
    assert rb["revision_count"] == 3
    assert rb["code"] == tpl["code"]

    revs_after = stu1.get(f"/api/v1/templates/{tpl_id}/revisions").json()["items"]
    assert [r["revision_no"] for r in revs_after] == [3, 2, 1]
    assert revs_after[0]["change_note"] == "Rollback to r1"


def test_mysql_ngram_search_matches_metadata_and_excludes_code(seeded_env) -> None:
    tch: httpx.Client = seeded_env["clients"]["tch_a"]
    stu: httpx.Client = seeded_env["clients"]["stu_a1"]
    t1, t2, t3 = seeded_env["tag_ids"][:3]

    r1 = tch.post(
        "/api/v1/templates",
        json={
            "title": "可持久化线段树模板",
            "language": "cpp20",
            "code": "// UNIQUE_SEG_CODE_TOKEN_XYZZY_991\nstruct Node { int l, r, sum; };\n",
            "notes": "支持区间第 k 小查询，空间复杂度 $O(n \\log n)$。",
            "topic_tag_ids": [t1],
            "free_tags": ["chairman-tree", "可持久化"],
            "visibility": "org_shared",
        },
    )
    assert r1.status_code == 201, r1.text
    id1 = r1.json()["id"]

    r2 = stu.post(
        "/api/v1/templates",
        json={
            "title": "并查集按秩合并",
            "language": "cpp17",
            "code": "// ONLY_IN_DSU_CODE_TOKEN_882\nint find_root(int x) { return x; }\n",
            "notes": "路径压缩与按秩合并 DSU。",
            "topic_tag_ids": [t2],
            "free_tags": ["union-find", "连通性"],
            "visibility": "org_shared",
        },
    )
    assert r2.status_code == 201, r2.text
    id2 = r2.json()["id"]

    r3 = tch.post(
        "/api/v1/templates",
        json={
            "title": "Dijkstra Shortest Path",
            "language": "python3",
            "code": "# ONLY_IN_DIJKSTRA_CODE_TOKEN_773\nimport heapq\n",
            "notes": "优先队列堆优化单源最短路。",
            "topic_tag_ids": [t3],
            "free_tags": ["heap-dijkstra", "最短路"],
            "visibility": "org_shared",
        },
    )
    assert r3.status_code == 201, r3.text
    id3 = r3.json()["id"]

    ids_seg = [it["id"] for it in stu.get("/api/v1/templates", params={"q": "线段树"}).json()["items"]]
    assert id1 in ids_seg and id2 not in ids_seg

    ids_dsu = [it["id"] for it in stu.get("/api/v1/templates", params={"q": "并查集"}).json()["items"]]
    assert id2 in ids_dsu and id1 not in ids_dsu

    ids_dij = [it["id"] for it in stu.get("/api/v1/templates", params={"q": "Dijkstra"}).json()["items"]]
    assert id3 in ids_dij

    ids_ftag = [it["id"] for it in stu.get("/api/v1/templates", params={"q": "chairman-tree"}).json()["items"]]
    assert id1 in ids_ftag

    ids_one_char = [it["id"] for it in stu.get("/api/v1/templates", params={"q": "树"}).json()["items"]]
    assert id1 in ids_one_char

    ids_exact_ftag = [
        it["id"] for it in stu.get("/api/v1/templates", params={"free_tag": "HEAP-DIJKSTRA"}).json()["items"]
    ]
    assert ids_exact_ftag == [id3]

    ids_topic = [
        it["id"]
        for it in stu.get("/api/v1/templates", params={"topic_tag_id": t3, "language": "python3"}).json()["items"]
    ]
    assert id3 in ids_topic

    for code_only_token in (
        "UNIQUE_SEG_CODE_TOKEN_XYZZY_991",
        "ONLY_IN_DSU_CODE_TOKEN_882",
        "ONLY_IN_DIJKSTRA_CODE_TOKEN_773",
    ):
        resp = stu.get("/api/v1/templates", params={"q": code_only_token})
        assert resp.status_code == 200
        assert resp.json()["total"] == 0, f"code-only token {code_only_token} must NOT match search"


def test_cross_org_404_private_protection_and_exam_mode_403_matrix(seeded_env, db_ctx) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    adm_a: httpx.Client = seeded_env["clients"]["adm_a"]
    stu_b: httpx.Client = seeded_env["clients"]["stu_b"]
    tch_b: httpx.Client = seeded_env["clients"]["tch_b"]
    adm_b: httpx.Client = seeded_env["clients"]["adm_b"]
    sa: httpx.Client = seeded_env["clients"]["super_admin"]
    t1 = seeded_env["tag_ids"][0]
    org_a_id = seeded_env["org_a_id"]
    cls_a_id = seeded_env["cls_a_id"]

    priv_asset = _upload_png(stu_a1)
    shared_asset = _upload_png(stu_a1)

    r_priv = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Secret Private Template",
            "language": "cpp20",
            "code": "int secret() { return 42; }",
            "notes": f"Private diagram: ![secret]({priv_asset['url']})",
            "topic_tag_ids": [t1],
            "visibility": "private",
        },
    )
    assert r_priv.status_code == 201, r_priv.text
    priv_id = r_priv.json()["id"]

    r_shared = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Org A Shared Template",
            "language": "cpp20",
            "code": "int shared() { return 7; }",
            "notes": f"Shared diagram: ![shared]({shared_asset['url']})",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert r_shared.status_code == 201, r_shared.text
    shared_id = r_shared.json()["id"]

    for unauthorized in (stu_a2, tch_a):
        assert unauthorized.get(f"/api/v1/templates/{priv_id}").status_code == 404
        assert unauthorized.get(f"/api/v1/templates/{priv_id}/revisions").status_code == 404
        assert unauthorized.get(f"/api/v1/templates/{priv_id}/comments").status_code == 404
        assert unauthorized.post(f"/api/v1/templates/{priv_id}/upvote").status_code == 404
        assert unauthorized.get(priv_asset["url"]).status_code == 404
        listed_ids = [it["id"] for it in unauthorized.get("/api/v1/templates", params={"visibility": "all"}).json()["items"]]
        assert priv_id not in listed_ids
        priv_listed = [it["id"] for it in unauthorized.get("/api/v1/templates", params={"visibility": "private"}).json()["items"]]
        assert priv_id not in priv_listed

    assert stu_a1.get(priv_asset["url"]).status_code == 200
    assert adm_a.get(f"/api/v1/templates/{priv_id}").status_code == 200
    assert adm_a.get(priv_asset["url"]).status_code == 200
    assert sa.get(f"/api/v1/templates/{priv_id}", headers={"X-Acting-Org-Id": str(org_a_id)}).status_code == 200
    assert sa.get(priv_asset["url"], headers={"X-Acting-Org-Id": str(org_a_id)}).status_code == 200

    for cross_client in (stu_b, tch_b, adm_b):
        for tid in (shared_id, priv_id):
            assert cross_client.get(f"/api/v1/templates/{tid}").status_code == 404
            assert cross_client.get(f"/api/v1/templates/{tid}/revisions").status_code == 404
            assert cross_client.get(f"/api/v1/templates/{tid}/comments").status_code == 404
            assert cross_client.post(f"/api/v1/templates/{tid}/upvote").status_code == 404
        assert cross_client.get(shared_asset["url"]).status_code == 404
        assert cross_client.get(priv_asset["url"]).status_code == 404
        if cross_client in (tch_b, adm_b):
            assert cross_client.post(f"/api/v1/templates/{shared_id}/verify").status_code == 404
            assert cross_client.post(
                f"/api/v1/templates/{shared_id}/demote-private",
                json={"reason": "cross org"},
            ).status_code == 404

    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    with session_factory() as db:
        exam = Contest(
            org_id=org_a_id,
            title="S9 Exam Mode Lock Contest",
            scoring_mode="icpc",
            enrollment_mode="classes",
            start_at=now - dt.timedelta(minutes=10),
            end_at=now + dt.timedelta(minutes=50),
            status="running",
            is_exam_mode=True,
            lock_workspace_tree=True,
            created_by=seeded_env["tch_a"][0],
        )
        db.add(exam)
        db.flush()
        db.add(ContestTargetClass(contest_id=exam.id, class_id=cls_a_id, org_id=org_a_id))
        db.commit()
        exam_id = exam.id

    try:
        r_list = stu_a1.get("/api/v1/templates")
        assert r_list.status_code == 403 and r_list.json()["code"] == "EXAM_MODE_ACTIVE"
        for resp in (
            stu_a1.get(f"/api/v1/templates/{shared_id}"),
            stu_a1.post(
                "/api/v1/templates",
                json={"title": "Blocked", "language": "cpp20", "code": "int x;", "topic_tag_ids": [t1]},
            ),
            stu_a1.patch(f"/api/v1/templates/{shared_id}", json={"notes": "blocked"}),
            stu_a1.delete(f"/api/v1/templates/{shared_id}"),
            stu_a1.post(f"/api/v1/templates/{shared_id}/restore"),
            stu_a1.get(f"/api/v1/templates/{shared_id}/revisions"),
            stu_a1.post(f"/api/v1/templates/{shared_id}/revisions/1/rollback"),
            stu_a1.post(f"/api/v1/templates/{shared_id}/verify"),
            stu_a1.delete(f"/api/v1/templates/{shared_id}/verify"),
            stu_a1.post(
                f"/api/v1/templates/{shared_id}/demote-private",
                json={"reason": "student attempt during exam"},
            ),
            stu_a1.post(f"/api/v1/templates/{shared_id}/upvote"),
            stu_a1.get(f"/api/v1/templates/{shared_id}/comments"),
            stu_a1.post(f"/api/v1/templates/{shared_id}/comments/1/restore"),
            stu_a1.get(shared_asset["url"]),
            stu_a1.post(
                "/api/v1/assets",
                files={"file": ("blocked.png", MINIMAL_PNG, "image/png")},
            ),
        ):
            assert resp.status_code == 403, f"expected 403, got {resp.status_code} {resp.text}"
            assert resp.json()["code"] == "EXAM_MODE_ACTIVE", f"expected EXAM_MODE_ACTIVE, got {resp.text}"

        assert tch_a.get(f"/api/v1/templates/{shared_id}").status_code == 200
        assert tch_a.get(shared_asset["url"]).status_code == 200

        with session_factory() as db:
            row = db.get(Contest, exam_id)
            assert row is not None
            row.lock_workspace_tree = False
            db.commit()

        lock_resp = stu_a1.get("/api/v1/contests/active-exam-lock")
        assert lock_resp.status_code == 200, lock_resp.text
        assert lock_resp.json()["in_active_exam"] is True
        assert lock_resp.json()["is_locked"] is False

        for unlocked_resp in (
            stu_a1.get("/api/v1/templates"),
            stu_a1.post(f"/api/v1/templates/{shared_id}/verify"),
            stu_a1.post(
                f"/api/v1/templates/{shared_id}/demote-private",
                json={"reason": "unlocked workspace exam attempt"},
            ),
            stu_a1.post(f"/api/v1/templates/{shared_id}/restore"),
            stu_a1.post(f"/api/v1/templates/{shared_id}/comments/1/restore"),
        ):
            assert unlocked_resp.status_code == 403
            assert unlocked_resp.json()["code"] == "EXAM_MODE_ACTIVE"
    finally:
        with session_factory() as db:
            row = db.get(Contest, exam_id)
            if row is not None:
                row.status = "ended"
                row.end_at = now - dt.timedelta(minutes=1)
                db.commit()

    assert stu_a1.get(f"/api/v1/templates/{shared_id}").status_code == 200
    assert stu_a1.get(shared_asset["url"]).status_code == 200


def test_soft_governance_disabled_author_restore_moderation_logs_and_suspended_org(
    seeded_env, db_ctx
) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    stu_dis: httpx.Client = seeded_env["clients"]["stu_a_dis"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    adm_a: httpx.Client = seeded_env["clients"]["adm_a"]
    tch_b: httpx.Client = seeded_env["clients"]["tch_b"]
    sa: httpx.Client = seeded_env["clients"]["super_admin"]
    t1 = seeded_env["tag_ids"][0]
    org_a_id = seeded_env["org_a_id"]
    org_c_id = seeded_env["org_c_id"]

    with session_factory() as db:
        audit_count_before = int(db.execute(select(func.count(AuditLog.id))).scalar_one())

    asset = _upload_png(stu_a1)
    orig_code = "void fenwick_add(int i, int v) { for (; i <= n; i += i & -i) bit[i] += v; }"
    orig_notes = f"BIT diagram ![bit]({asset['url']})"

    created = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Fenwick Tree Governed",
            "language": "cpp20",
            "code": orig_code,
            "notes": orig_notes,
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    ).json()
    tpl_id = created["id"]

    assert stu_a2.post(f"/api/v1/templates/{tpl_id}/verify").status_code == 403

    v_resp = tch_a.post(f"/api/v1/templates/{tpl_id}/verify", json={"reason": "Clean implementation"})
    assert v_resp.status_code == 200 and v_resp.json()["is_verified"] is True

    uv_resp = tch_a.delete(f"/api/v1/templates/{tpl_id}/verify", params={"reason": "Needs edge check"})
    assert uv_resp.status_code == 200 and uv_resp.json()["is_verified"] is False

    assert tch_a.post(f"/api/v1/templates/{tpl_id}/demote-private", json={"reason": "   "}).status_code == 422

    dem_resp = tch_a.post(
        f"/api/v1/templates/{tpl_id}/demote-private",
        json={"reason": "Please add overflow note before sharing"},
    )
    assert dem_resp.status_code == 200, dem_resp.text
    dem = dem_resp.json()
    assert dem["visibility"] == "private"
    assert dem["is_verified"] is False
    assert dem["code"] == orig_code
    assert dem["notes"] == orig_notes
    assert dem["current_revision_no"] == 1

    assert tch_a.get(f"/api/v1/templates/{tpl_id}").status_code == 404
    assert stu_a1.get(f"/api/v1/templates/{tpl_id}").status_code == 200
    assert adm_a.get(f"/api/v1/templates/{tpl_id}").status_code == 200

    assert stu_a1.patch(f"/api/v1/templates/{tpl_id}", json={"visibility": "org_shared"}).status_code == 200

    del_resp = stu_a1.delete(f"/api/v1/templates/{tpl_id}", params={"reason": "Temporary removal"})
    assert del_resp.status_code == 200
    assert stu_a1.get(f"/api/v1/templates/{tpl_id}").status_code == 404
    assert tch_a.get(f"/api/v1/templates/{tpl_id}").status_code == 404
    assert stu_a1.get(asset["url"]).status_code == 404
    assert stu_a1.get("/api/v1/templates", params={"include_deleted": "true"}).status_code == 403
    assert adm_a.get(f"/api/v1/templates/{tpl_id}").status_code == 200
    assert adm_a.get(asset["url"]).status_code == 200
    admin_deleted_ids = [
        it["id"]
        for it in adm_a.get("/api/v1/templates", params={"include_deleted": "true"}).json()["items"]
    ]
    assert tpl_id in admin_deleted_ids

    assert tch_a.post(f"/api/v1/templates/{tpl_id}/restore").status_code == 403
    res_resp = adm_a.post(f"/api/v1/templates/{tpl_id}/restore", json={"reason": "Restored by admin"})
    assert res_resp.status_code == 200
    assert res_resp.json()["deleted_at"] is None
    assert stu_a2.get(f"/api/v1/templates/{tpl_id}").status_code == 200
    assert stu_a2.get(asset["url"]).status_code == 200

    dis_tpl = stu_dis.post(
        "/api/v1/templates",
        json={
            "title": "Disabled Author Shared Template",
            "language": "cpp20",
            "code": "int legacy() { return 1; }",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert dis_tpl.status_code == 201
    dis_tpl_id = dis_tpl.json()["id"]

    with session_factory() as db:
        u_dis = db.get(User, seeded_env["stu_a_dis"][0])
        assert u_dis is not None
        u_dis.status = "disabled"
        db.commit()

    dis_detail = stu_a2.get(f"/api/v1/templates/{dis_tpl_id}")
    assert dis_detail.status_code == 200
    assert dis_detail.json()["author"]["display_name"] == "Disabled Dan"
    assert dis_detail.json()["author"]["status"] == "disabled"

    mod_logs = tch_a.get(
        "/api/v1/moderation/logs",
        params={"target_type": "code_template", "target_id": tpl_id},
    )
    assert mod_logs.status_code == 200
    actions = [item["action"] for item in mod_logs.json()["items"]]
    assert set(actions) >= {
        "verify_template",
        "unverify_template",
        "demote_template_private",
        "delete_template",
        "restore_template",
    }

    cross_mod = tch_b.get(
        "/api/v1/moderation/logs",
        params={"target_type": "code_template", "target_id": tpl_id},
    )
    assert cross_mod.status_code == 200 and cross_mod.json()["total"] == 0

    with session_factory() as db:
        audit_count_after = int(db.execute(select(func.count(AuditLog.id))).scalar_one())
        assert audit_count_after == audit_count_before, "moderation actions must NOT write to audit_logs"
        mod_count = int(
            db.execute(
                select(func.count(ModerationLog.id)).where(
                    ModerationLog.org_id == org_a_id,
                    ModerationLog.target_type == "code_template",
                    ModerationLog.target_id == tpl_id,
                )
            ).scalar_one()
        )
        assert mod_count == 5

    susp_resp = sa.post(
        "/api/v1/templates",
        headers={"X-Acting-Org-Id": str(org_c_id)},
        json={
            "title": "Blocked Suspended Org Write",
            "language": "cpp20",
            "code": "int x;",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert susp_resp.status_code == 403 and susp_resp.json()["code"] == "ORG_INACTIVE"


def test_upvotes_and_two_level_comments_tombstoning_and_restore(seeded_env) -> None:
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    adm_a: httpx.Client = seeded_env["clients"]["adm_a"]
    t1 = seeded_env["tag_ids"][0]

    tpl_id = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Commenting Target Template",
            "language": "cpp20",
            "code": "int main() { return 0; }",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    ).json()["id"]

    assert stu_a1.post(f"/api/v1/templates/{tpl_id}/upvote").json()["upvote_count"] == 1
    assert stu_a1.post(f"/api/v1/templates/{tpl_id}/upvote").json()["upvote_count"] == 1
    assert stu_a2.post(f"/api/v1/templates/{tpl_id}/upvote").json()["upvote_count"] == 2
    assert stu_a1.delete(f"/api/v1/templates/{tpl_id}/upvote").json()["upvote_count"] == 1
    assert stu_a1.delete(f"/api/v1/templates/{tpl_id}/upvote").json()["upvote_count"] == 1

    cmt_asset = _upload_png(stu_a1)
    c1_resp = stu_a1.post(
        f"/api/v1/templates/{tpl_id}/comments",
        json={"content": f"Top comment with image ![c]({cmt_asset['url']})"},
    )
    assert c1_resp.status_code == 201, c1_resp.text
    c1_id = c1_resp.json()["id"]
    assert stu_a2.get(cmt_asset["url"]).status_code == 200

    r1_resp = stu_a2.post(
        f"/api/v1/templates/{tpl_id}/comments",
        json={"content": "Reply to top comment", "parent_comment_id": c1_id},
    )
    assert r1_resp.status_code == 201
    r1 = r1_resp.json()
    assert r1["root_comment_id"] == c1_id
    assert r1["reply_to_user"]["id"] == seeded_env["stu_a1"][0]

    r2_resp = tch_a.post(
        f"/api/v1/templates/{tpl_id}/comments",
        json={"content": "Reply to 2nd level reply", "parent_comment_id": r1["id"]},
    )
    assert r2_resp.status_code == 201
    r2 = r2_resp.json()
    assert r2["root_comment_id"] == c1_id
    assert r2["reply_to_user"]["id"] == seeded_env["stu_a2"][0]

    up_r1 = stu_a1.post(f"/api/v1/templates/{tpl_id}/comments/{r1['id']}/upvote")
    assert up_r1.status_code == 200 and up_r1.json()["upvote_count"] == 1
    dn_r1 = stu_a1.delete(f"/api/v1/templates/{tpl_id}/comments/{r1['id']}/upvote")
    assert dn_r1.status_code == 200 and dn_r1.json()["upvote_count"] == 0

    assert stu_a2.delete(f"/api/v1/templates/{tpl_id}/comments/{c1_id}").status_code == 403
    assert tch_a.delete(f"/api/v1/templates/{tpl_id}/comments/{c1_id}", params={"reason": "off-topic"}).status_code == 200

    assert stu_a2.get(cmt_asset["url"]).status_code == 404
    assert adm_a.get(cmt_asset["url"]).status_code == 200

    tree_stu = stu_a2.get(f"/api/v1/templates/{tpl_id}/comments").json()
    assert len(tree_stu["items"]) == 1
    assert tree_stu["items"][0]["is_deleted"] is True
    assert tree_stu["items"][0]["content"] == "[Deleted]"
    assert [r["id"] for r in tree_stu["items"][0]["replies"]] == [r1["id"], r2["id"]]

    restored = adm_a.post(f"/api/v1/templates/{tpl_id}/comments/{c1_id}/restore")
    assert restored.status_code == 200
    assert restored.json()["is_deleted"] is False
    assert stu_a2.get(cmt_asset["url"]).status_code == 200


def test_ugc_xss_external_image_svg_quota_and_orphan_gc(seeded_env, db_ctx) -> None:
    settings, _engine, session_factory = db_ctx
    stu_a2: httpx.Client = seeded_env["clients"]["stu_a2"]
    t1 = seeded_env["tag_ids"][0]
    org_a_id = seeded_env["org_a_id"]

    bad_payloads = [
        "<script>window.__xss=1</script>",
        '<img src="x" onerror="alert(1)" />',
        "[evil](javascript:alert(1))",
        "![tracker](https://evil.example/pixel.png)",
    ]
    for bad in bad_payloads:
        resp = stu_a2.post(
            "/api/v1/templates",
            json={
                "title": "Bad UGC",
                "language": "cpp20",
                "code": "int main() {}",
                "notes": bad,
                "topic_tag_ids": [t1],
                "visibility": "private",
            },
        )
        assert resp.status_code == 422, f"expected 422 for {bad!r}, got {resp.status_code}"

    svg_resp = stu_a2.post(
        "/api/v1/assets",
        files={"file": ("xss.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "image/svg+xml")},
    )
    assert svg_resp.status_code == 400 and svg_resp.json()["code"] == "INVALID_IMAGE_FORMAT"

    big_resp = stu_a2.post(
        "/api/v1/assets",
        files={"file": ("huge.png", MINIMAL_PNG + b"\x00" * (5 * 1024 * 1024), "image/png")},
    )
    assert big_resp.status_code == 413 and big_resp.json()["code"] == "ASSET_TOO_LARGE"

    uploaded_11 = [_upload_png(stu_a2) for _ in range(11)]
    too_many_md = "\n".join(f"![p{i}]({a['url']})" for i, a in enumerate(uploaded_11))
    r_11 = stu_a2.post(
        "/api/v1/templates",
        json={
            "title": "Eleven Images",
            "language": "cpp20",
            "code": "int main() {}",
            "notes": too_many_md,
            "topic_tag_ids": [t1],
            "visibility": "private",
        },
    )
    assert r_11.status_code == 422 and r_11.json()["code"] == "UGC_TOO_MANY_IMAGES"

    ok_10_md = "\n".join(f"![p{i}]({a['url']})" for i, a in enumerate(uploaded_11[:10]))
    r_10 = stu_a2.post(
        "/api/v1/templates",
        json={
            "title": "Ten Images OK",
            "language": "cpp20",
            "code": "int main() {}",
            "notes": ok_10_md,
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert r_10.status_code == 201, r_10.text
    tpl_10_id = r_10.json()["id"]

    bad_cmt = stu_a2.post(
        f"/api/v1/templates/{tpl_10_id}/comments",
        json={"content": "![ext](https://evil.example/a.png)"},
    )
    assert bad_cmt.status_code == 422

    orphan = uploaded_11[10]
    attached_sample = uploaded_11[0]
    old_ts = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(hours=30)
    with session_factory() as db:
        for pid in (orphan["public_id"], attached_sample["public_id"]):
            row = db.execute(select(MediaAsset).where(MediaAsset.public_id == pid)).scalar_one()
            row.created_at = old_ts
        db.commit()

        storage = AssetStorage(settings.assets_dir)
        swept = sweep_orphan_pending_assets(db, storage)
        assert swept >= 1

        orphan_row = db.execute(select(MediaAsset).where(MediaAsset.public_id == orphan["public_id"])).scalar_one()
        attached_row = db.execute(select(MediaAsset).where(MediaAsset.public_id == attached_sample["public_id"])).scalar_one()
        assert orphan_row.status == "deleted"
        assert attached_row.status == "attached"
        assert attached_row.attached_target_type == "code_template"
        assert attached_row.attached_target_id == tpl_10_id

    with session_factory() as db:
        org_row = db.get(Organization, org_a_id)
        assert org_row is not None
        prev_limit = org_row.max_storage_bytes
        org_row.max_storage_bytes = int(org_row.storage_used_bytes) + 10
        db.commit()

    try:
        quota_resp = stu_a2.post(
            "/api/v1/assets",
            files={"file": ("overquota.png", MINIMAL_PNG, "image/png")},
        )
        assert quota_resp.status_code == 422 and quota_resp.json()["code"] == "STORAGE_QUOTA_EXCEEDED"
    finally:
        with session_factory() as db:
            org_row = db.get(Organization, org_a_id)
            if org_row is not None:
                org_row.max_storage_bytes = prev_limit
                db.commit()


def test_stale_patch_conflict_preserves_teacher_demote_private(seeded_env) -> None:
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    tch_a: httpx.Client = seeded_env["clients"]["tch_a"]
    t1 = seeded_env["tag_ids"][0]

    r_create = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Optimistic Lock Demote Target",
            "language": "cpp20",
            "code": "int solve() { return 1; }",
            "notes": "Initial notes",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    tpl_id = created["id"]
    stale_updated_at = created["updated_at"]

    r_demote = tch_a.post(
        f"/api/v1/templates/{tpl_id}/demote-private",
        json={"reason": "Needs edge-case documentation before org sharing"},
    )
    assert r_demote.status_code == 200, r_demote.text
    demoted = r_demote.json()
    assert demoted["visibility"] == "private"
    assert demoted["updated_at"] != stale_updated_at

    r_stale = stu_a1.patch(
        f"/api/v1/templates/{tpl_id}",
        json={
            "notes": "Stale client edit",
            "visibility": "org_shared",
            "expected_updated_at": stale_updated_at,
        },
    )
    assert r_stale.status_code == 409, r_stale.text
    assert r_stale.json()["code"] == "TEMPLATE_CONFLICT"

    r_check = stu_a1.get(f"/api/v1/templates/{tpl_id}")
    assert r_check.status_code == 200
    assert r_check.json()["visibility"] == "private"
    assert r_check.json()["notes"] == "Initial notes"

    r_fresh = stu_a1.patch(
        f"/api/v1/templates/{tpl_id}",
        json={
            "notes": "Updated notes after reloading",
            "expected_updated_at": demoted["updated_at"],
        },
    )
    assert r_fresh.status_code == 200, r_fresh.text
    assert r_fresh.json()["visibility"] == "private"
    assert r_fresh.json()["notes"] == "Updated notes after reloading"


def test_concurrent_same_org_asset_attaching_writes_have_zero_deadlocks_and_exact_storage(
    seeded_env, db_ctx
) -> None:
    _settings, _engine, session_factory = db_ctx
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    t1 = seeded_env["tag_ids"][0]
    org_a_id = seeded_env["org_a_id"]
    pw = seeded_env["pw"]
    uname1 = seeded_env["stu_a1"][1]
    uname2 = seeded_env["stu_a2"][1]

    base_tpl_resp = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Concurrency Comment Target",
            "language": "cpp20",
            "code": "int main() { return 0; }",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    )
    assert base_tpl_resp.status_code == 201, base_tpl_resp.text
    base_tpl_id = base_tpl_resp.json()["id"]

    worker_count = 12
    clients = [
        _login(uname1 if idx % 2 == 0 else uname2, pw) for idx in range(worker_count)
    ]
    try:
        patch_targets: dict[int, int] = {}
        for idx in range(worker_count):
            if idx % 3 == 2:
                r_seed = clients[idx].post(
                    "/api/v1/templates",
                    json={
                        "title": f"Concurrent Patch Target {idx}",
                        "language": "cpp20",
                        "code": f"int p_{idx}() {{ return {idx}; }}",
                        "topic_tag_ids": [t1],
                        "visibility": "org_shared",
                    },
                )
                assert r_seed.status_code == 201, r_seed.text
                patch_targets[idx] = r_seed.json()["id"]

        uploaded = [_upload_png(clients[idx]) for idx in range(worker_count)]
        expected_delta = sum(int(item["size_bytes"]) for item in uploaded)
        assert expected_delta > 0

        with session_factory() as db:
            org_before = db.get(Organization, org_a_id)
            assert org_before is not None
            storage_before = int(org_before.storage_used_bytes)

        barrier = threading.Barrier(worker_count)

        def _worker(idx: int) -> tuple[int, int, str]:
            asset = uploaded[idx]
            client = clients[idx]
            barrier.wait(timeout=15)
            if idx % 3 == 0:
                resp = client.post(
                    "/api/v1/templates",
                    json={
                        "title": f"Concurrent Asset Template {idx}",
                        "language": "cpp20",
                        "code": f"int fn_{idx}() {{ return {idx}; }}",
                        "notes": f"Diagram ![img{idx}]({asset['url']})",
                        "topic_tag_ids": [t1],
                        "visibility": "org_shared",
                    },
                )
                return 201, resp.status_code, resp.text
            if idx % 3 == 1:
                resp = client.post(
                    f"/api/v1/templates/{base_tpl_id}/comments",
                    json={"content": f"Concurrent comment {idx} ![c{idx}]({asset['url']})"},
                )
                return 201, resp.status_code, resp.text
            resp = client.patch(
                f"/api/v1/templates/{patch_targets[idx]}",
                json={"notes": f"Patched diagram ![p{idx}]({asset['url']})"},
            )
            return 200, resp.status_code, resp.text

        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            results = list(pool.map(_worker, range(worker_count)))

        for idx, (expected_status, status_code, body_text) in enumerate(results):
            assert status_code == expected_status, (
                f"worker {idx} expected {expected_status}, got {status_code}: {body_text}"
            )

        with session_factory() as db:
            org_after = db.get(Organization, org_a_id)
            assert org_after is not None
            assert int(org_after.storage_used_bytes) == storage_before + expected_delta
            for item in uploaded:
                row = db.execute(
                    select(MediaAsset).where(MediaAsset.public_id == item["public_id"])
                ).scalar_one()
                assert row.status == "attached"
                assert row.attached_target_type in ("code_template", "template_comment")
    finally:
        for c in clients:
            c.close()


def test_concurrent_duplicate_upvotes_return_authoritative_count(seeded_env) -> None:
    stu_a1: httpx.Client = seeded_env["clients"]["stu_a1"]
    t1 = seeded_env["tag_ids"][0]
    pw = seeded_env["pw"]
    uname1 = seeded_env["stu_a1"][1]

    tpl_id = stu_a1.post(
        "/api/v1/templates",
        json={
            "title": "Concurrent Upvote Target",
            "language": "cpp20",
            "code": "int main() { return 0; }",
            "topic_tag_ids": [t1],
            "visibility": "org_shared",
        },
    ).json()["id"]

    worker_count = 6
    clients = [_login(uname1, pw) for _ in range(worker_count)]
    try:
        up_barrier = threading.Barrier(worker_count)

        def _up(idx: int) -> tuple[int, dict]:
            up_barrier.wait(timeout=15)
            resp = clients[idx].post(f"/api/v1/templates/{tpl_id}/upvote")
            return resp.status_code, resp.json()

        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            up_results = list(pool.map(_up, range(worker_count)))

        for status_code, data in up_results:
            assert status_code == 200
            assert data["upvoted"] is True
            assert data["upvote_count"] == 1

        down_barrier = threading.Barrier(worker_count)

        def _down(idx: int) -> tuple[int, dict]:
            down_barrier.wait(timeout=15)
            resp = clients[idx].delete(f"/api/v1/templates/{tpl_id}/upvote")
            return resp.status_code, resp.json()

        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            down_results = list(pool.map(_down, range(worker_count)))

        for status_code, data in down_results:
            assert status_code == 200
            assert data["upvoted"] is False
            assert data["upvote_count"] == 0
    finally:
        for c in clients:
            c.close()
