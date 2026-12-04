from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.redis_clients import create_redis_clients
from app.models import Organization, Problem, ProblemStatement, User
from app.modules.auth.passwords import hash_password
from app.modules.testcase_gen.executor import load_original_prompt_context
from app.modules.translation.store import translation_lock_key

pytestmark = pytest.mark.integration

API_URL = os.environ.get("INTEGRATION_API_URL", "http://api:8000").rstrip("/")
MOCK_LLM_URL = os.environ.get("INTEGRATION_MOCK_LLM_URL", "http://mock-llm:18080").rstrip("/")

PNG_1X1_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


@contextmanager
def _login(cookie_name: str, username: str, password: str) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=API_URL, timeout=30.0) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, resp.text
        assert cookie_name in client.cookies
        yield client


def _clear_mock_requests() -> None:
    resp = httpx.delete(f"{MOCK_LLM_URL}/requests", timeout=10.0)
    assert resp.status_code == 200, resp.text


def _get_mock_requests() -> list[dict[str, Any]]:
    resp = httpx.get(f"{MOCK_LLM_URL}/requests", timeout=10.0)
    assert resp.status_code == 200, resp.text
    return list(resp.json()["requests"])


def _wait_for_translation_terminal(
    client: httpx.Client,
    status_path: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    terminal = {"succeeded", "warning_draft", "failed"}
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(status_path, headers=headers)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] in terminal:
            return last
        time.sleep(0.3)
    raise AssertionError(f"Timed out waiting for translation status at {status_path}; last={last}")


def _upload_png(client: httpx.Client) -> str:
    resp = client.post(
        "/api/v1/assets",
        files={"file": ("diagram.png", PNG_1X1_BYTES, "image/png")},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["url"])


def _create_teach_problem(
    client: httpx.Client,
    *,
    lang: str = "en",
    title: str,
    description_md: str,
    samples: list[dict[str, Any]] | None = None,
    visibility: str = "org_only",
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/teach/problems",
        json={
            "visibility": visibility,
            "difficulty": "easy",
            "source_platform": "local",
            "time_limit_ms": 1000,
            "memory_limit_kb": 262144,
            "statements": [
                {
                    "lang": lang,
                    "is_original": True,
                    "title": title,
                    "description_md": description_md,
                    "input_format_md": "Two integers $a$ and $b$.",
                    "output_format_md": "Single integer $a + b$.",
                    "constraints_and_hints_md": "$1 \\le a, b \\le 10^9$.",
                    "samples": samples or [{"input": "1 2\n", "output": "3\n"}],
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture(scope="module")
def tr_env() -> Iterator[dict[str, Any]]:
    settings = Settings()
    engine = create_db_engine(settings)
    redis_clients = create_redis_clients(settings)
    suffix = uuid.uuid4().hex[:8]
    password = f"TrPass#{suffix}!"
    pw_hash = hash_password(password)

    with Session(engine) as db:
        org_a = Organization(
            name=f"Tr Org A {suffix}",
            slug=f"tr-org-a-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        org_b = Organization(
            name=f"Tr Org B {suffix}",
            slug=f"tr-org-b-{suffix}",
            timezone="Asia/Shanghai",
            status="active",
        )
        db.add_all([org_a, org_b])
        db.flush()

        def _add_user(org_id: int | None, username: str, role: str) -> User:
            user = User(
                org_id=org_id,
                username=username,
                display_name=username,
                password_hash=pw_hash,
                role=role,
                status="active",
                must_change_password=False,
            )
            db.add(user)
            db.flush()
            return user

        admin = _add_user(None, f"tr_admin_{suffix}", "super_admin")
        org_admin_a = _add_user(org_a.id, f"tr_orgadmin_a_{suffix}", "org_admin")
        teacher_a = _add_user(org_a.id, f"tr_teacher_a_{suffix}", "teacher")
        student_a = _add_user(org_a.id, f"tr_student_a_{suffix}", "student")
        teacher_b = _add_user(org_b.id, f"tr_teacher_b_{suffix}", "teacher")
        db.commit()

        env = {
            "settings": settings,
            "engine": engine,
            "redis_clients": redis_clients,
            "suffix": suffix,
            "password": password,
            "org_a_id": org_a.id,
            "org_b_id": org_b.id,
            "admin_username": admin.username,
            "org_admin_a_username": org_admin_a.username,
            "teacher_a_id": teacher_a.id,
            "teacher_a_username": teacher_a.username,
            "student_a_username": student_a.username,
            "teacher_b_username": teacher_b.username,
        }

    try:
        yield env
    finally:
        redis_clients.close()
        engine.dispose()


def test_translation_rbac_cross_org_404_and_already_zh_422(tr_env: dict[str, Any]) -> None:
    cookie_name = tr_env["settings"].session_cookie_name
    password = tr_env["password"]

    with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
        en_prob = _create_teach_problem(
            teacher_a,
            lang="en",
            title=f"RBAC English Problem {tr_env['suffix']}",
            description_md="Find $a + b$.",
        )
        zh_prob = _create_teach_problem(
            teacher_a,
            lang="zh",
            title=f"中文原题 {tr_env['suffix']}",
            description_md="计算 $a + b$。",
        )
        en_code = en_prob["problem_code"]
        zh_code = zh_prob["problem_code"]

        r_zh = teacher_a.post(f"/api/v1/teach/problems/{zh_code}/translate")
        assert r_zh.status_code == 422, r_zh.text
        assert r_zh.json()["code"] == "ORIGINAL_STATEMENT_ALREADY_ZH"

    with _login(cookie_name, tr_env["student_a_username"], password) as student_a:
        assert student_a.post(f"/api/v1/teach/problems/{en_code}/translate").status_code == 403
        assert student_a.get(f"/api/v1/teach/problems/{en_code}/translate/status").status_code == 403
        assert student_a.post(f"/api/v1/admin/problems/{en_code}/translate").status_code == 403
        assert student_a.get(f"/api/v1/admin/problems/{en_code}/translate/status").status_code == 403

    with _login(cookie_name, tr_env["teacher_b_username"], password) as teacher_b:
        assert teacher_b.post(f"/api/v1/teach/problems/{en_code}/translate").status_code == 404
        assert teacher_b.get(f"/api/v1/teach/problems/{en_code}/translate/status").status_code == 404

    with _login(cookie_name, tr_env["admin_username"], password) as admin:
        pub_resp = admin.post(
            "/api/v1/admin/problems",
            json={
                "visibility": "platform_public",
                "difficulty": "easy",
                "source_platform": "local",
                "time_limit_ms": 1000,
                "memory_limit_kb": 262144,
                "statements": [
                    {
                        "lang": "en",
                        "is_original": True,
                        "title": f"Public English Problem {tr_env['suffix']}",
                        "description_md": "Public problem statement $a + b$.",
                        "input_format_md": "Two integers.",
                        "output_format_md": "Sum.",
                        "constraints_and_hints_md": "$1 \\le a, b \\le 10^9$.",
                        "samples": [{"input": "1 1\n", "output": "2\n"}],
                    }
                ],
            },
        )
        assert pub_resp.status_code == 201, pub_resp.text
        pub_code = pub_resp.json()["problem_code"]

        with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
            assert teacher_a.post(f"/api/v1/admin/problems/{pub_code}/translate").status_code == 403
            r_teach_pub = teacher_a.post(f"/api/v1/teach/problems/{pub_code}/translate")
            assert r_teach_pub.status_code in (403, 404)

        r_admin_tr = admin.post(f"/api/v1/admin/problems/{pub_code}/translate")
        assert r_admin_tr.status_code == 202, r_admin_tr.text
        final_pub = _wait_for_translation_terminal(
            admin, f"/api/v1/admin/problems/{pub_code}/translate/status"
        )
        assert final_pub["status"] == "succeeded"
        assert final_pub["has_zh_translation"] is True


def test_frozen_sample_io_and_mock_llm_payload_inspection(tr_env: dict[str, Any]) -> None:
    cookie_name = tr_env["settings"].session_cookie_name
    password = tr_env["password"]

    with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
        asset_url = _upload_png(teacher_a)
        sample_in_canary = f"FROZEN_SAMPLE_INPUT_CANARY_{tr_env['suffix']}\n10 20\n"
        sample_out_canary = f"FROZEN_SAMPLE_OUTPUT_CANARY_{tr_env['suffix']}\n30\n"
        prob = _create_teach_problem(
            teacher_a,
            lang="en",
            title=f"Frozen Sample IO Problem {tr_env['suffix']}",
            description_md=(
                f"Compute $a + b$. Diagram: ![fig]({asset_url}) and ![rel](assets/cf_frozen/fig.png)."
            ),
            samples=[
                {
                    "input": sample_in_canary,
                    "output": sample_out_canary,
                    "explanation": "Adding $10$ and $20$ yields $30$.",
                }
            ],
        )
        code = prob["problem_code"]

        _clear_mock_requests()
        trigger = teacher_a.post(f"/api/v1/teach/problems/{code}/translate")
        assert trigger.status_code == 202, trigger.text
        assert trigger.json()["status"] in ("queued", "running")

        final = _wait_for_translation_terminal(
            teacher_a, f"/api/v1/teach/problems/{code}/translate/status"
        )
        assert final["status"] == "succeeded", final
        assert final["retry_used"] is False
        assert final["translation_warnings"] == []
        assert final["has_zh_translation"] is True
        assert final["zh_translation_source"] == "ai_deepseek"
        assert final["zh_is_stale"] is False

        recorded = _get_mock_requests()
        assert len(recorded) == 1
        assert recorded[0]["model"] == "mock-deepseek-translate"
        joined_sent = "\n".join(str(m.get("content", "")) for m in recorded[0]["messages"])
        assert sample_in_canary.strip() not in joined_sent
        assert sample_out_canary.strip() not in joined_sent
        assert "FROZEN_SAMPLE_INPUT_CANARY_" not in joined_sent
        assert "FROZEN_SAMPLE_OUTPUT_CANARY_" not in joined_sent
        assert "Adding $10$ and $20$ yields $30$." in joined_sent

        detail_resp = teacher_a.get(f"/api/v1/teach/problems/{code}")
        assert detail_resp.status_code == 200, detail_resp.text
        stmts = {s["lang"]: s for s in detail_resp.json()["statements"]}
        assert stmts["en"]["is_original"] is True
        assert stmts["zh"]["is_original"] is False
        assert stmts["zh"]["is_stale"] is False
        assert stmts["zh"]["translation_source"] == "ai_deepseek"
        assert stmts["zh"]["translated_by"] == tr_env["teacher_a_id"]
        assert asset_url in stmts["zh"]["description_md"]
        assert "assets/cf_frozen/fig.png" in stmts["zh"]["description_md"]
        assert stmts["zh"]["samples"][0]["input"] == sample_in_canary
        assert stmts["zh"]["samples"][0]["output"] == sample_out_canary
        assert "中文样例说明" in (stmts["zh"]["samples"][0]["explanation"] or "")


def test_per_problem_redis_concurrency_lock_prevents_duplicate_billing(
    tr_env: dict[str, Any],
) -> None:
    cookie_name = tr_env["settings"].session_cookie_name
    password = tr_env["password"]
    redis_cache = tr_env["redis_clients"].cache

    with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
        prob = _create_teach_problem(
            teacher_a,
            lang="en",
            title=f"[SCENARIO:TR_SLOW_LOCK] Slow Lock Problem {tr_env['suffix']}",
            description_md="Slow translation concurrency lock test $a + b$.",
        )
        problem_id = int(prob["id"])
        code = prob["problem_code"]
        lock_key = translation_lock_key(problem_id)

        _clear_mock_requests()
        first = teacher_a.post(f"/api/v1/teach/problems/{code}/translate")
        assert first.status_code == 202, first.text

        ttl = redis_cache.ttl(lock_key)
        assert 0 < ttl <= 180, f"expected lock key {lock_key} with TTL <= 180, got {ttl}"

        second = teacher_a.post(f"/api/v1/teach/problems/{code}/translate")
        assert second.status_code == 409, second.text
        assert second.json()["code"] == "TRANSLATION_IN_PROGRESS"

        final = _wait_for_translation_terminal(
            teacher_a, f"/api/v1/teach/problems/{code}/translate/status"
        )
        assert final["status"] == "succeeded", final
        assert redis_cache.exists(lock_key) == 0

        recorded = _get_mock_requests()
        assert len(recorded) == 1


def test_deterministic_post_validator_retry_pass_and_warning_draft(tr_env: dict[str, Any]) -> None:
    cookie_name = tr_env["settings"].session_cookie_name
    password = tr_env["password"]

    with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
        asset_url = _upload_png(teacher_a)
        retry_prob = _create_teach_problem(
            teacher_a,
            lang="en",
            title=f"[SCENARIO:TR_RETRY_PASS] Retry Pass Problem {tr_env['suffix']}",
            description_md=f"Solve $a + b$ with ![img]({asset_url}) and ![rel](assets/retry/fig.png).",
            samples=[{"input": "RETRY_IN_1\n", "output": "RETRY_OUT_1\n"}],
        )
        retry_code = retry_prob["problem_code"]

        _clear_mock_requests()
        r1 = teacher_a.post(f"/api/v1/teach/problems/{retry_code}/translate")
        assert r1.status_code == 202, r1.text
        final_retry = _wait_for_translation_terminal(
            teacher_a, f"/api/v1/teach/problems/{retry_code}/translate/status"
        )
        assert final_retry["status"] == "succeeded", final_retry
        assert final_retry["retry_used"] is True
        assert final_retry["translation_warnings"] == []

        retry_calls = _get_mock_requests()
        assert len(retry_calls) == 2
        second_prompt = "\n".join(str(m.get("content", "")) for m in retry_calls[1]["messages"])
        assert "[TASK:TRANSLATE_STATEMENT_RETRY]" in second_prompt
        assert "unbalanced inline LaTeX" in second_prompt
        assert asset_url in second_prompt
        assert "assets/retry/fig.png" in second_prompt

        retry_detail = teacher_a.get(f"/api/v1/teach/problems/{retry_code}").json()
        retry_stmts = {s["lang"]: s for s in retry_detail["statements"]}
        assert asset_url in retry_stmts["zh"]["description_md"]
        assert "assets/retry/fig.png" in retry_stmts["zh"]["description_md"]
        assert retry_stmts["zh"]["samples"][0]["input"] == "RETRY_IN_1\n"
        assert retry_stmts["zh"]["samples"][0]["output"] == "RETRY_OUT_1\n"

        warn_prob = _create_teach_problem(
            teacher_a,
            lang="en",
            title=f"[SCENARIO:TR_WARNING_DRAFT] Warning Draft Problem {tr_env['suffix']}",
            description_md="Problem whose AI translation always fails validation $x + y$.",
            samples=[{"input": "WARN_IN_2\n", "output": "WARN_OUT_2\n"}],
        )
        warn_code = warn_prob["problem_code"]

        _clear_mock_requests()
        r2 = teacher_a.post(f"/api/v1/teach/problems/{warn_code}/translate")
        assert r2.status_code == 202, r2.text
        final_warn = _wait_for_translation_terminal(
            teacher_a, f"/api/v1/teach/problems/{warn_code}/translate/status"
        )
        assert final_warn["status"] == "warning_draft", final_warn
        assert final_warn["retry_used"] is True
        assert len(final_warn["translation_warnings"]) >= 2

        warn_calls = _get_mock_requests()
        assert len(warn_calls) == 2

        warn_detail = teacher_a.get(f"/api/v1/teach/problems/{warn_code}").json()
        warn_stmts = {s["lang"]: s for s in warn_detail["statements"]}
        assert warn_stmts["en"]["is_original"] is True
        assert warn_stmts["zh"]["is_original"] is False
        assert warn_stmts["zh"]["translation_source"] == "ai_deepseek"
        assert warn_stmts["zh"]["samples"][0]["input"] == "WARN_IN_2\n"
        assert warn_stmts["zh"]["samples"][0]["output"] == "WARN_OUT_2\n"


def test_auto_translate_background_queue_and_update_statement_preserves_manual_zh(
    tr_env: dict[str, Any],
) -> None:
    cookie_name = tr_env["settings"].session_cookie_name
    password = tr_env["password"]

    with _login(cookie_name, tr_env["org_admin_a_username"], password) as org_admin_a:
        tok_resp = org_admin_a.post(
            "/api/v1/org/import-tokens",
            json={"name": f"tr-auto-token-{tr_env['suffix']}", "default_visibility": "org_only"},
        )
        assert tok_resp.status_code == 201, tok_resp.text
        plaintext_token = tok_resp.json()["token"]

    ext_id = f"CF_AUTO_{tr_env['suffix']}"
    auto_in = f"AUTO_SAMPLE_IN_{tr_env['suffix']}\n7 8\n"
    auto_out = f"AUTO_SAMPLE_OUT_{tr_env['suffix']}\n15\n"

    _clear_mock_requests()
    with httpx.Client(base_url=API_URL, timeout=30.0) as raw_client:
        imp_resp = raw_client.post(
            "/api/v1/import/problems",
            headers={"Authorization": f"Bearer {plaintext_token}"},
            json={
                "schema_version": "1.0",
                "auto_generate_tests": False,
                "auto_translate": True,
                "problems": [
                    {
                        "source_platform": "codeforces",
                        "external_id": ext_id,
                        "statement_language": "en",
                        "title": f"Auto Translate Import {tr_env['suffix']}",
                        "difficulty": "easy",
                        "time_limit_ms": 1000,
                        "memory_limit_kb": 262144,
                        "statement": {
                            "description": "Original English statement v1 with $a + b$.",
                            "input_format": "Two integers $a, b$.",
                            "output_format": "Sum $a + b$.",
                            "constraints_and_hints": "$1 \\le a, b \\le 10^9$.",
                        },
                        "samples": [
                            {
                                "input": auto_in,
                                "output": auto_out,
                                "explanation": "Sum of 7 and 8.",
                            }
                        ],
                    }
                ],
            },
        )
        assert imp_resp.status_code == 200, imp_resp.text
        rep = imp_resp.json()
        assert rep["created"] == 1
        assert rep["items"][0]["auto_translate"] is True
        problem_id = int(rep["items"][0]["problem_id"])
        problem_code = str(rep["items"][0]["problem_code"])

    with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
        auto_final = _wait_for_translation_terminal(
            teacher_a, f"/api/v1/teach/problems/{problem_code}/translate/status"
        )
        assert auto_final["status"] == "succeeded", auto_final
        assert auto_final["trigger"] == "auto_import"
        assert auto_final["has_zh_translation"] is True
        assert auto_final["zh_translation_source"] == "ai_deepseek"

        recorded = _get_mock_requests()
        assert len(recorded) == 1
        sent = "\n".join(str(m.get("content", "")) for m in recorded[0]["messages"])
        assert "AUTO_SAMPLE_IN_" not in sent
        assert "AUTO_SAMPLE_OUT_" not in sent

        detail_before = teacher_a.get(f"/api/v1/teach/problems/{problem_code}").json()
        stmts_before = {s["lang"]: s for s in detail_before["statements"]}
        assert stmts_before["zh"]["samples"][0]["input"] == auto_in
        assert stmts_before["zh"]["samples"][0]["output"] == auto_out

        patch_resp = teacher_a.patch(
            f"/api/v1/teach/problems/{problem_code}",
            json={
                "statements": [
                    {
                        "lang": "en",
                        "is_original": True,
                        "title": stmts_before["en"]["title"],
                        "description_md": stmts_before["en"]["description_md"],
                        "input_format_md": stmts_before["en"]["input_format_md"],
                        "output_format_md": stmts_before["en"]["output_format_md"],
                        "constraints_and_hints_md": stmts_before["en"]["constraints_and_hints_md"],
                        "samples": stmts_before["en"]["samples"],
                    },
                    {
                        "lang": "zh",
                        "title": "教师手工精修中文标题",
                        "description_md": "教师精修后的中文描述，重导入不得覆盖。",
                        "input_format_md": "输入 $a, b$。",
                        "output_format_md": "输出 $a + b$。",
                        "constraints_and_hints_md": "$1 \\le a, b \\le 10^9$。",
                        "samples": stmts_before["zh"]["samples"],
                    },
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        stmts_manual = {s["lang"]: s for s in patch_resp.json()["statements"]}
        assert stmts_manual["zh"]["translation_source"] == "manual"
        assert stmts_manual["zh"]["is_stale"] is False
        assert stmts_manual["zh"]["translated_by"] == tr_env["teacher_a_id"]

    with httpx.Client(base_url=API_URL, timeout=30.0) as raw_client:
        upd_resp = raw_client.post(
            "/api/v1/import/problems?on_conflict=update_statement",
            headers={"Authorization": f"Bearer {plaintext_token}"},
            json={
                "schema_version": "1.0",
                "auto_generate_tests": False,
                "auto_translate": False,
                "problems": [
                    {
                        "source_platform": "codeforces",
                        "external_id": ext_id,
                        "statement_language": "en",
                        "title": f"Auto Translate Import v2 {tr_env['suffix']}",
                        "difficulty": "easy",
                        "time_limit_ms": 1000,
                        "memory_limit_kb": 262144,
                        "statement": {
                            "description": "Updated authoritative English statement v2 with $n \\le 10^6$.",
                            "input_format": "Two integers $a, b$ (v2).",
                            "output_format": "Sum $a + b$.",
                            "constraints_and_hints": "$1 \\le a, b \\le 10^9$.",
                        },
                        "samples": [{"input": auto_in, "output": auto_out}],
                    }
                ],
            },
        )
        assert upd_resp.status_code == 200, upd_resp.text
        upd_rep = upd_resp.json()
        assert upd_rep["updated"] == 1
        assert upd_rep["items"][0]["translation_stale"] is True

    with _login(cookie_name, tr_env["teacher_a_username"], password) as teacher_a:
        after_upd = teacher_a.get(f"/api/v1/teach/problems/{problem_code}").json()
        stmts_upd = {s["lang"]: s for s in after_upd["statements"]}
        assert stmts_upd["en"]["is_original"] is True
        assert stmts_upd["en"]["is_stale"] is False
        assert "Updated authoritative English statement v2" in stmts_upd["en"]["description_md"]

        assert stmts_upd["zh"]["is_original"] is False
        assert stmts_upd["zh"]["is_stale"] is True
        assert stmts_upd["zh"]["translation_source"] == "manual"
        assert stmts_upd["zh"]["title"] == "教师手工精修中文标题"
        assert "教师精修后的中文描述" in stmts_upd["zh"]["description_md"]
        assert after_upd["translation_stale"] is True

        clear_stale = teacher_a.patch(
            f"/api/v1/teach/problems/{problem_code}",
            json={
                "statements": [
                    {
                        "lang": "en",
                        "is_original": True,
                        "title": stmts_upd["en"]["title"],
                        "description_md": stmts_upd["en"]["description_md"],
                        "input_format_md": stmts_upd["en"]["input_format_md"],
                        "output_format_md": stmts_upd["en"]["output_format_md"],
                        "constraints_and_hints_md": stmts_upd["en"]["constraints_and_hints_md"],
                        "samples": stmts_upd["en"]["samples"],
                    },
                    {
                        "lang": "zh",
                        "title": "教师手工精修中文标题 v2",
                        "description_md": "已同步最新英文原题面要求。",
                        "input_format_md": "输入 $a, b$。",
                        "output_format_md": "输出 $a + b$。",
                        "constraints_and_hints_md": "$1 \\le a, b \\le 10^9$。",
                        "samples": stmts_upd["zh"]["samples"],
                    },
                ]
            },
        )
        assert clear_stale.status_code == 200, clear_stale.text
        stmts_cleared = {s["lang"]: s for s in clear_stale.json()["statements"]}
        assert stmts_cleared["zh"]["is_stale"] is False
        assert stmts_cleared["zh"]["translation_source"] == "manual"

    with Session(tr_env["engine"]) as db:
        prob_row = db.get(Problem, problem_id)
        assert prob_row is not None
        prompt_ctx = load_original_prompt_context(db, prob_row)
        assert prompt_ctx.statement_lang == "en"
        assert "Updated authoritative English statement v2" in prompt_ctx.description_md
        rows = db.execute(
            select(ProblemStatement).where(ProblemStatement.problem_id == problem_id)
        ).scalars().all()
        assert sum(1 for r in rows if r.is_original) == 1
