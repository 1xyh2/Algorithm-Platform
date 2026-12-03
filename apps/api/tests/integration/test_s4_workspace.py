from __future__ import annotations

import datetime as dt
import os
import secrets
from collections.abc import Iterator
from http.cookies import SimpleCookie

import httpx
import pytest
from sqlalchemy import event, inspect, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.cli import run_seed
from app.core.config import Settings
from app.core.db import create_db_engine
from app.models import (
    Organization,
    Problem,
    ProblemStatement,
    TestBundle,
    User,
    WorkspaceFileContent,
    WorkspaceNode,
)
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.workspace.domain import MAX_FILE_BYTES, MAX_FILES_PER_USER, MAX_TOTAL_BYTES
from app.modules.workspace.service import get_workspace_tree
from app.modules.workspace.trash_gc import purge_expired_trash_nodes

pytestmark = pytest.mark.integration


def _api_base_url() -> str:
    return os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")


class _SessionClient:
    def __init__(self, cookie_name: str) -> None:
        self._cookie_name = cookie_name
        self._client = httpx.Client(timeout=20.0, follow_redirects=False)
        self.session_id: str | None = None

    def __enter__(self) -> _SessionClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self._client.close()

    def _sync_cookie(self, response: httpx.Response) -> None:
        for header_val in response.headers.get_list("set-cookie"):
            parsed = SimpleCookie()
            parsed.load(header_val)
            morsel = parsed.get(self._cookie_name)
            if morsel is None:
                continue
            max_age = morsel["max-age"]
            if morsel.value == "" or (max_age and str(max_age).strip() == "0"):
                self.session_id = None
            else:
                self.session_id = morsel.value

    def request(
        self,
        method: str,
        path: str,
        *,
        json: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if self.session_id:
            req_headers["Cookie"] = f"{self._cookie_name}={self.session_id}"
        response = self._client.request(
            method,
            f"{_api_base_url()}{path}",
            json=json,
            headers=req_headers,
        )
        self._sync_cookie(response)
        return response

    def login(self, username: str, password: str) -> httpx.Response:
        return self.request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )


@pytest.fixture(scope="module")
def integration_settings() -> Settings:
    return Settings()


@pytest.fixture(scope="module")
def db_engine(integration_settings: Settings) -> Iterator[Engine]:
    engine = create_db_engine(integration_settings)
    run_seed(engine, integration_settings)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def fixtures(db_engine: Engine) -> dict[str, object]:
    suffix = secrets.token_hex(4)
    password = f"WsPass#{suffix}"
    pw_hash = hash_password(password)

    with Session(db_engine) as session:
        org_a = Organization(
            name=f"WS Org Alpha {suffix}",
            slug=f"ws-alpha-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"WS Org Beta {suffix}",
            slug=f"ws-beta-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        session.add_all([org_a, org_b])
        session.flush()

        def mk_user(org_id: int | None, uname: str, role: str) -> User:
            u = User(
                org_id=org_id,
                username=uname,
                display_name=uname,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            session.add(u)
            session.flush()
            return u

        student_a1 = mk_user(org_a.id, f"ws_stu_a1_{suffix}", "student")
        student_a2 = mk_user(org_a.id, f"ws_stu_a2_{suffix}", "student")
        student_quota = mk_user(org_a.id, f"ws_quota_{suffix}", "student")
        student_bytes = mk_user(org_a.id, f"ws_bytes_{suffix}", "student")
        org_admin_a = mk_user(org_a.id, f"ws_admin_a_{suffix}", "org_admin")
        teacher_b = mk_user(org_b.id, f"ws_tch_b_{suffix}", "teacher")
        student_b = mk_user(org_b.id, f"ws_stu_b_{suffix}", "student")
        super_admin = mk_user(None, f"ws_super_{suffix}", "super_admin")

        def mk_problem(
            ext_id: str,
            visibility: str,
            origin_org_id: int | None,
            creator_id: int,
            status_val: str = "published",
            title: str = "Sample Problem",
        ) -> Problem:
            p = Problem(
                problem_code=f"__ws_{ext_id}",
                visibility=visibility,
                status="draft",
                origin_org_id=origin_org_id,
                created_by=creator_id,
                source_platform="local",
                external_id=ext_id,
                difficulty="medium",
            )
            session.add(p)
            session.flush()
            p.problem_code = f"P{1000 + p.id}"
            session.add(
                ProblemStatement(
                    problem_id=p.id,
                    lang="en",
                    title=title,
                    description_md="Solve $a + b$.",
                    input_format_md="Two integers.",
                    output_format_md="One integer.",
                    constraints_and_hints_md="",
                    samples_json=[{"input": "1 2\n", "output": "3\n"}],
                )
            )
            bundle = TestBundle(
                problem_id=p.id,
                bundle_id=f"ws-b-{ext_id}",
                version=1,
                checker_type="standard",
                testcase_count=1,
                total_size_bytes=64,
                manifest_sha256="a" * 64,
                storage_path=f"ws-b-{ext_id}/1",
                uploaded_by=creator_id,
            )
            session.add(bundle)
            session.flush()
            p.active_test_bundle_id = bundle.id
            p.status = status_val
            return p

        pub_problem = mk_problem(
            f"pub_{suffix}",
            "platform_public",
            None,
            super_admin.id,
            "published",
            f"Public A+B {suffix}",
        )
        beta_problem = mk_problem(
            f"beta_{suffix}",
            "org_only",
            org_b.id,
            teacher_b.id,
            "published",
            f"Beta Private {suffix}",
        )
        session.commit()

        return {
            "password": password,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "student_a1": (student_a1.id, student_a1.username),
            "student_a2": (student_a2.id, student_a2.username),
            "student_quota": (student_quota.id, student_quota.username),
            "student_bytes": (student_bytes.id, student_bytes.username),
            "org_admin_a": (org_admin_a.id, org_admin_a.username),
            "student_b": (student_b.id, student_b.username),
            "super_admin": (super_admin.id, super_admin.username),
            "pub_problem": (pub_problem.id, pub_problem.problem_code),
            "beta_problem": (beta_problem.id, beta_problem.problem_code),
        }


def test_schema_and_split_table_tree_query_never_joins_file_contents(
    db_engine: Engine,
    fixtures: dict[str, object],
) -> None:
    insp = inspect(db_engine)
    assert insp.has_table("workspace_nodes")
    assert insp.has_table("workspace_file_contents")

    cols = {c["name"]: c for c in insp.get_columns("workspace_nodes")}
    assert cols["parent_key"].get("computed") is not None
    assert cols["active_flag"].get("computed") is not None
    assert cols["org_id"]["nullable"] is True

    uqs = {uq["name"] for uq in insp.get_unique_constraints("workspace_nodes")}
    assert "uq_workspace_nodes_active_name" in uqs

    ixs = {ix["name"] for ix in insp.get_indexes("workspace_nodes")}
    assert "ix_workspace_nodes_deleted_at" in ixs

    fks = insp.get_foreign_keys("workspace_file_contents")
    assert any(
        fk["referred_table"] == "workspace_nodes"
        and fk.get("options", {}).get("ondelete") == "CASCADE"
        for fk in fks
    )

    user_id, username = fixtures["student_a1"]  # type: ignore[misc]
    org_a_id = fixtures["org_a_id"]  # type: ignore[assignment]
    ctx = AuthContext(
        actor_user=ActorUser(
            id=user_id,
            org_id=org_a_id,
            org_name="Alpha",
            username=username,
            display_name=username,
            role=Role.STUDENT,
            status=UserStatus.ACTIVE,
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp20",
            bio=None,
        ),
        effective_org_id=org_a_id,
        is_acting_org=False,
        session_id="test",
        acting_org=None,
    )

    executed_sql: list[str] = []

    def _capture(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        executed_sql.append(statement.lower())

    event.listen(db_engine, "before_cursor_execute", _capture)
    try:
        with Session(db_engine) as session:
            get_workspace_tree(session, ctx)
    finally:
        event.remove(db_engine, "before_cursor_execute", _capture)

    assert executed_sql, "expected at least one SQL query for workspace tree"
    assert all("workspace_file_contents" not in sql for sql in executed_sql), executed_sql


def test_folder_depth_limit_5_vs_6_and_cycle_guards(
    integration_settings: Settings,
    fixtures: dict[str, object],
) -> None:
    _uid, username = fixtures["student_a1"]  # type: ignore[misc]
    password = str(fixtures["password"])

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(username, password).status_code == 200

        parent_id: int | None = None
        folder_ids: list[int] = []
        for depth in range(1, 6):
            res = client.request(
                "POST",
                "/api/v1/workspace/folders",
                json={"name": f"L{depth}", "parent_id": parent_id},
            )
            assert res.status_code == 201, res.text
            parent_id = res.json()["id"]
            folder_ids.append(parent_id)

        depth6 = client.request(
            "POST",
            "/api/v1/workspace/folders",
            json={"name": "L6", "parent_id": folder_ids[-1]},
        )
        assert depth6.status_code == 422
        assert depth6.json()["code"] == "WORKSPACE_MAX_DEPTH_EXCEEDED"

        leaf_file = client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "deep.cpp", "parent_id": folder_ids[-1]},
        )
        assert leaf_file.status_code == 201, leaf_file.text
        assert leaf_file.json()["node"]["path"] == "L1/L2/L3/L4/L5/deep.cpp"

        cycle = client.request(
            "PATCH",
            f"/api/v1/workspace/nodes/{folder_ids[0]}",
            json={"parent_id": folder_ids[2]},
        )
        assert cycle.status_code == 422
        assert cycle.json()["code"] == "WORKSPACE_CYCLE_DETECTED"

        sub_root = client.request(
            "POST",
            "/api/v1/workspace/folders",
            json={"name": "SubA"},
        ).json()["id"]
        client.request(
            "POST",
            "/api/v1/workspace/folders",
            json={"name": "SubB", "parent_id": sub_root},
        )
        too_deep_move = client.request(
            "PATCH",
            f"/api/v1/workspace/nodes/{sub_root}",
            json={"parent_id": folder_ids[3]},
        )
        assert too_deep_move.status_code == 422
        assert too_deep_move.json()["code"] == "WORKSPACE_MAX_DEPTH_EXCEEDED"


def test_active_name_uniqueness_vs_trash_duplicates_and_restore_conflict(
    integration_settings: Settings,
    fixtures: dict[str, object],
) -> None:
    _uid, username = fixtures["student_a1"]  # type: ignore[misc]
    password = str(fixtures["password"])

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(username, password).status_code == 200

        f1 = client.request("POST", "/api/v1/workspace/files", json={"name": "dup_test.cpp"})
        assert f1.status_code == 201
        f1_id = f1.json()["node"]["id"]

        dup_active = client.request("POST", "/api/v1/workspace/files", json={"name": "dup_test.cpp"})
        assert dup_active.status_code == 409
        assert dup_active.json()["code"] == "WORKSPACE_NAME_CONFLICT"

        assert client.request("DELETE", f"/api/v1/workspace/nodes/{f1_id}").status_code == 200
        f2 = client.request("POST", "/api/v1/workspace/files", json={"name": "dup_test.cpp"})
        assert f2.status_code == 201
        f2_id = f2.json()["node"]["id"]
        assert client.request("DELETE", f"/api/v1/workspace/nodes/{f2_id}").status_code == 200

        tree = client.request("GET", "/api/v1/workspace/tree").json()
        trashed_dups = [n for n in tree["trash"] if n["name"] == "dup_test.cpp"]
        assert len(trashed_dups) == 2

        f3 = client.request("POST", "/api/v1/workspace/files", json={"name": "dup_test.cpp"})
        assert f3.status_code == 201

        conflict = client.request("POST", f"/api/v1/workspace/nodes/{f1_id}/restore", json={})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "WORKSPACE_RESTORE_NAME_CONFLICT"
        suggested = conflict.json()["suggested_name"]
        assert suggested.endswith(".cpp") and suggested != "dup_test.cpp"

        restored = client.request(
            "POST",
            f"/api/v1/workspace/nodes/{f1_id}/restore",
            json={"name": suggested},
        )
        assert restored.status_code == 200
        assert restored.json()["node"]["name"] == suggested


def test_optimistic_lock_409_force_overwrite_duplicate_and_problem_binding(
    integration_settings: Settings,
    fixtures: dict[str, object],
) -> None:
    _uid, username = fixtures["student_a1"]  # type: ignore[misc]
    password = str(fixtures["password"])
    pub_id, pub_code = fixtures["pub_problem"]  # type: ignore[misc]
    beta_id, beta_code = fixtures["beta_problem"]  # type: ignore[misc]

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(username, password).status_code == 200

        assert client.request("GET", f"/api/v1/problems/{pub_code}").status_code == 200
        tree_before = client.request("GET", "/api/v1/workspace/tree").json()
        assert not [n for n in tree_before["nodes"] if n["problem_id"] == pub_id]

        assert (
            client.request(
                "POST",
                f"/api/v1/workspace/problems/{beta_code}/ensure-file",
                json={"language": "cpp20"},
            ).status_code
            == 404
        )
        assert (
            client.request(
                "POST",
                "/api/v1/workspace/files",
                json={"name": "x.cpp", "problem_id": beta_id},
            ).status_code
            == 404
        )

        ensured = client.request(
            "POST",
            f"/api/v1/workspace/problems/{pub_code}/ensure-file",
            json={"language": "cpp20", "content": "// v1\nint main() { return 0; }\n"},
        )
        assert ensured.status_code == 201, ensured.text
        ensured_data = ensured.json()
        node_id = ensured_data["node"]["id"]
        assert ensured_data["node"]["path"] == f"Problems/{pub_code}_solution.cpp"
        assert ensured_data["node"]["problem_id"] == pub_id
        assert ensured_data["version"] == 1

        v2 = client.request(
            "PUT",
            f"/api/v1/workspace/files/{node_id}",
            json={"content": "// v2 from tab1\n", "expected_version": 1},
        )
        assert v2.status_code == 200
        assert v2.json()["version"] == 2

        conflict = client.request(
            "PUT",
            f"/api/v1/workspace/files/{node_id}",
            json={"content": "// stale tab2 edit\n", "expected_version": 1},
        )
        assert conflict.status_code == 409
        cdata = conflict.json()
        assert cdata["code"] == "WORKSPACE_VERSION_CONFLICT"
        assert cdata["version"] == 2
        assert cdata["content"] == "// v2 from tab1\n"
        assert cdata["node"]["id"] == node_id
        assert len(cdata["sha256"]) == 64

        copy_res = client.request(
            "POST",
            f"/api/v1/workspace/files/{node_id}/duplicate",
            json={"content": "// stale tab2 edit\n"},
        )
        assert copy_res.status_code == 201
        assert copy_res.json()["node"]["problem_id"] == pub_id
        assert copy_res.json()["content"] == "// stale tab2 edit\n"

        forced = client.request(
            "PUT",
            f"/api/v1/workspace/files/{node_id}",
            json={
                "content": "// forced v3\n",
                "expected_version": 2,
                "force_overwrite": True,
            },
        )
        assert forced.status_code == 200
        assert forced.json()["version"] == 3

        bad_switch = client.request(
            "PATCH",
            f"/api/v1/workspace/nodes/{node_id}",
            json={"language": "python3"},
        )
        assert bad_switch.status_code == 422
        assert bad_switch.json()["code"] == "EXTENSION_LANGUAGE_MISMATCH"

        cpp17_switch = client.request(
            "PATCH",
            f"/api/v1/workspace/nodes/{node_id}",
            json={"language": "cpp17"},
        )
        assert cpp17_switch.status_code == 200
        assert cpp17_switch.json()["language"] == "cpp17"

        moved_renamed = client.request(
            "PATCH",
            f"/api/v1/workspace/nodes/{node_id}",
            json={"name": "moved_solution.py", "language": "python3", "parent_id": None},
        )
        assert moved_renamed.status_code == 200
        assert moved_renamed.json()["path"] == "moved_solution.py"
        assert moved_renamed.json()["language"] == "python3"
        assert moved_renamed.json()["problem_id"] == pub_id


def test_quotas_300_files_128kib_per_file_and_10mib_total_including_trash(
    integration_settings: Settings,
    db_engine: Engine,
    fixtures: dict[str, object],
) -> None:
    password = str(fixtures["password"])
    quota_uid, quota_username = fixtures["student_quota"]  # type: ignore[misc]
    bytes_uid, bytes_username = fixtures["student_bytes"]  # type: ignore[misc]
    org_a_id = fixtures["org_a_id"]  # type: ignore[assignment]

    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    with Session(db_engine) as session:
        nodes = []
        for idx in range(MAX_FILES_PER_USER):
            node = WorkspaceNode(
                org_id=org_a_id,
                user_id=quota_uid,
                parent_id=None,
                node_type="file",
                name=f"q_{idx:03d}.cpp",
                language="cpp20",
                version=1,
                size_bytes=4,
                deleted_at=now if idx == 0 else None,
                created_at=now,
                updated_at=now,
            )
            session.add(node)
            nodes.append(node)
        session.flush()
        trashed_id = nodes[0].id
        for node in nodes:
            session.add(
                WorkspaceFileContent(
                    node_id=node.id,
                    content="//ok",
                    size_bytes=4,
                    sha256="0" * 64,
                    updated_at=now,
                )
            )
        session.commit()

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(quota_username, password).status_code == 200

        blocked = client.request("POST", "/api/v1/workspace/files", json={"name": "over300.cpp"})
        assert blocked.status_code == 422
        assert blocked.json()["code"] == "WORKSPACE_FILE_LIMIT_EXCEEDED"

        assert client.request("DELETE", f"/api/v1/workspace/nodes/{trashed_id}/purge").status_code == 200
        ok_after_purge = client.request("POST", "/api/v1/workspace/files", json={"name": "fits300.cpp"})
        assert ok_after_purge.status_code == 201

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(bytes_username, password).status_code == 200

        too_big = client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "huge.cpp", "content": "x" * (MAX_FILE_BYTES + 1)},
        )
        assert too_big.status_code == 422
        assert too_big.json()["code"] == "WORKSPACE_FILE_TOO_LARGE"

    with Session(db_engine) as session:
        full_chunks = MAX_TOTAL_BYTES // MAX_FILE_BYTES
        assert full_chunks == 80
        chunk_nodes = []
        for idx in range(full_chunks):
            node = WorkspaceNode(
                org_id=org_a_id,
                user_id=bytes_uid,
                parent_id=None,
                node_type="file",
                name=f"big_{idx:02d}.cpp",
                language="cpp20",
                version=1,
                size_bytes=MAX_FILE_BYTES,
                deleted_at=now if idx == 0 else None,
                created_at=now,
                updated_at=now,
            )
            session.add(node)
            chunk_nodes.append(node)
        session.flush()
        trashed_big_id = chunk_nodes[0].id
        for node in chunk_nodes:
            session.add(
                WorkspaceFileContent(
                    node_id=node.id,
                    content="a",
                    size_bytes=MAX_FILE_BYTES,
                    sha256="1" * 64,
                    updated_at=now,
                )
            )
        session.commit()

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(bytes_username, password).status_code == 200

        over_total = client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "one_more.cpp", "content": "x"},
        )
        assert over_total.status_code == 422
        assert over_total.json()["code"] == "WORKSPACE_STORAGE_QUOTA_EXCEEDED"

        assert client.request("DELETE", f"/api/v1/workspace/nodes/{trashed_big_id}/purge").status_code == 200
        fits_now = client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "one_more.cpp", "content": "x" * MAX_FILE_BYTES},
        )
        assert fits_now.status_code == 201


def test_30_day_trash_gc_purges_nested_expired_folders_bottom_up(
    integration_settings: Settings,
    db_engine: Engine,
    fixtures: dict[str, object],
) -> None:
    _uid, username = fixtures["student_a2"]  # type: ignore[misc]
    password = str(fixtures["password"])

    with _SessionClient(integration_settings.session_cookie_name) as client:
        assert client.login(username, password).status_code == 200

        old_root = client.request("POST", "/api/v1/workspace/folders", json={"name": "old_root"}).json()["id"]
        old_sub = client.request(
            "POST",
            "/api/v1/workspace/folders",
            json={"name": "old_sub", "parent_id": old_root},
        ).json()["id"]
        old_file = client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "expired.cpp", "parent_id": old_sub, "content": "// expire me"},
        ).json()["node"]["id"]

        recent_root = client.request("POST", "/api/v1/workspace/folders", json={"name": "recent_root"}).json()["id"]
        recent_file = client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "keep.cpp", "parent_id": recent_root, "content": "// keep me"},
        ).json()["node"]["id"]

        assert client.request("DELETE", f"/api/v1/workspace/nodes/{old_root}").status_code == 200
        assert client.request("DELETE", f"/api/v1/workspace/nodes/{recent_root}").status_code == 200

    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    expired_ts = now - dt.timedelta(days=31)
    recent_ts = now - dt.timedelta(days=10)

    with Session(db_engine) as session:
        session.execute(
            update(WorkspaceNode)
            .where(WorkspaceNode.id.in_([old_root, old_sub, old_file]))
            .values(deleted_at=expired_ts)
        )
        session.execute(
            update(WorkspaceNode)
            .where(WorkspaceNode.id.in_([recent_root, recent_file]))
            .values(deleted_at=recent_ts)
        )
        session.commit()

        purged_1 = purge_expired_trash_nodes(session, now=now, retention_days=30, batch_size=2)
        purged_2 = purge_expired_trash_nodes(session, now=now, retention_days=30, batch_size=2)
        purged_3 = purge_expired_trash_nodes(session, now=now, retention_days=30, batch_size=2)

        assert purged_1 == 2
        assert purged_2 == 1
        assert purged_3 == 0

        remaining_old = session.execute(
            select(WorkspaceNode.id).where(WorkspaceNode.id.in_([old_root, old_sub, old_file]))
        ).scalars().all()
        assert remaining_old == []
        assert session.get(WorkspaceFileContent, old_file) is None

        remaining_recent = session.execute(
            select(WorkspaceNode.id).where(WorkspaceNode.id.in_([recent_root, recent_file]))
        ).scalars().all()
        assert set(remaining_recent) == {recent_root, recent_file}
        assert session.get(WorkspaceFileContent, recent_file) is not None


def test_strict_owner_and_cross_org_404_isolation_and_super_admin_workspace(
    integration_settings: Settings,
    fixtures: dict[str, object],
) -> None:
    password = str(fixtures["password"])
    _a1_id, a1_user = fixtures["student_a1"]  # type: ignore[misc]
    _a2_id, a2_user = fixtures["student_a2"]  # type: ignore[misc]
    _adm_id, adm_user = fixtures["org_admin_a"]  # type: ignore[misc]
    _b_id, b_user = fixtures["student_b"]  # type: ignore[misc]
    _sa_id, sa_user = fixtures["super_admin"]  # type: ignore[misc]

    with _SessionClient(integration_settings.session_cookie_name) as owner:
        assert owner.login(a1_user, password).status_code == 200
        folder = owner.request("POST", "/api/v1/workspace/folders", json={"name": "PrivateDir"}).json()
        file_res = owner.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "secret.cpp", "parent_id": folder["id"], "content": "// secret"},
        ).json()
        secret_file_id = file_res["node"]["id"]
        secret_folder_id = folder["id"]

        trashed_res = owner.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "secret_trash.cpp", "content": "// trashed secret"},
        ).json()
        secret_trash_id = trashed_res["node"]["id"]
        assert owner.request("DELETE", f"/api/v1/workspace/nodes/{secret_trash_id}").status_code == 200

    for other_username in (a2_user, adm_user, b_user, sa_user):
        with _SessionClient(integration_settings.session_cookie_name) as intruder:
            assert intruder.login(other_username, password).status_code == 200

            assert intruder.request("GET", f"/api/v1/workspace/files/{secret_file_id}").status_code == 404
            assert (
                intruder.request(
                    "PUT",
                    f"/api/v1/workspace/files/{secret_file_id}",
                    json={"content": "// pwned", "expected_version": 1},
                ).status_code
                == 404
            )
            assert (
                intruder.request(
                    "PATCH",
                    f"/api/v1/workspace/nodes/{secret_file_id}",
                    json={"name": "pwned.cpp"},
                ).status_code
                == 404
            )
            assert (
                intruder.request(
                    "POST",
                    f"/api/v1/workspace/files/{secret_file_id}/duplicate",
                    json={},
                ).status_code
                == 404
            )
            assert (
                intruder.request("DELETE", f"/api/v1/workspace/nodes/{secret_file_id}").status_code
                == 404
            )
            assert (
                intruder.request(
                    "POST",
                    f"/api/v1/workspace/nodes/{secret_trash_id}/restore",
                    json={},
                ).status_code
                == 404
            )
            assert (
                intruder.request(
                    "DELETE",
                    f"/api/v1/workspace/nodes/{secret_trash_id}/purge",
                ).status_code
                == 404
            )
            assert (
                intruder.request(
                    "POST",
                    "/api/v1/workspace/files",
                    json={"name": "inject.cpp", "parent_id": secret_folder_id},
                ).status_code
                == 404
            )

    with _SessionClient(integration_settings.session_cookie_name) as sa_client:
        assert sa_client.login(sa_user, password).status_code == 200
        sa_file = sa_client.request(
            "POST",
            "/api/v1/workspace/files",
            json={"name": "admin_tool.py", "content": "print(42)\n"},
        )
        assert sa_file.status_code == 201
        sa_file_id = sa_file.json()["node"]["id"]
        assert sa_client.request("DELETE", f"/api/v1/workspace/nodes/{sa_file_id}").status_code == 200
        assert sa_client.request("DELETE", f"/api/v1/workspace/nodes/{sa_file_id}/purge").status_code == 200
