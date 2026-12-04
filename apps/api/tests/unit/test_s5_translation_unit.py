from __future__ import annotations

import json
from typing import Any, cast

import httpx
import pytest
from redis import Redis
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.db import Base
from app.core.redis_clients import RedisClients
from app.models import MediaAsset, Organization, Problem, ProblemStatement, User
from app.modules.auth.audit import AuditEvent
from app.modules.auth.errors import ApiError
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.llm.client import OpenAICompatibleLlmClient
from app.modules.problems.schemas import (
    ProblemSamplePayload,
    ProblemStatementPayload,
    ProblemUpdateRequest,
)
from app.modules.problems.service import create_or_update_problem
from app.modules.testcase_gen.executor import load_original_prompt_context
from app.modules.translation.domain import (
    TASK_TAG_TRANSLATE,
    TASK_TAG_TRANSLATE_RETRY,
    OriginalSample,
    OriginalStatementSource,
    TranslatedStatementDraft,
    build_translation_messages,
    extract_translatable_input,
    merge_frozen_samples,
    parse_translation_response,
    validate_translated_draft,
)
from app.modules.translation.service import (
    enqueue_auto_translation_for_problem,
    execute_translation_job,
    get_translation_status,
    trigger_problem_translation,
)
from app.modules.translation.store import (
    acquire_translation_lock,
    claim_or_refresh_translation_lock,
    is_translation_locked,
    pop_translation_job,
    release_translation_lock,
    translation_lock_key,
)


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.lists: dict[str, list[str]] = {}

    def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def exists(self, key: str) -> int:
        return 1 if key in self.kv else 0

    def delete(self, key: str) -> int:
        existed = key in self.kv
        self.kv.pop(key, None)
        self.ttls.pop(key, None)
        return 1 if existed else 0

    def rpush(self, key: str, value: str) -> int:
        bucket = self.lists.setdefault(key, [])
        bucket.append(value)
        return len(bucket)

    def lpop(self, key: str) -> str | None:
        bucket = self.lists.get(key)
        if not bucket:
            return None
        return bucket.pop(0)

    def eval(self, script: str, numkeys: int, *args: str) -> int:
        assert numkeys == 1
        key = args[0]
        token = args[1]
        if "DEL" in script:
            if self.kv.get(key) == token:
                self.delete(key)
                return 1
            return 0
        if "EXPIRE" in script:
            ttl = int(args[2])
            current = self.kv.get(key)
            if current is None:
                self.kv[key] = token
                self.ttls[key] = ttl
                return 1
            if current == token:
                self.ttls[key] = ttl
                return 1
            return 0
        raise NotImplementedError(script)


class _RecordingAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


def _make_teacher_ctx(teacher: User, org_id: int) -> AuthContext:
    return AuthContext(
        actor_user=ActorUser(
            id=teacher.id,
            org_id=org_id,
            org_name="Alpha",
            username=teacher.username,
            display_name=teacher.display_name,
            role=Role.TEACHER,
            status=UserStatus.ACTIVE,
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp17",
            bio=None,
        ),
        effective_org_id=org_id,
        is_acting_org=False,
        session_id="unit-test-session",
    )


def _test_settings(*, configured: bool = True) -> Settings:
    return Settings(
        mysql_password="test-mysql-password",
        redis_cache_password="test-redis-cache-password",
        redis_mq_password="test-redis-mq-password",
        session_secret_salt="test-session-secret-salt-value-1234",
        fortune_secret_salt="test-fortune-secret-salt-value-1234",
        llm_base_url="https://mock-llm.local/v1" if configured else None,
        llm_api_key="sk-unit-test-key" if configured else None,
        llm_translate_model="mock-deepseek-translate",
        llm_max_retries=0,
    )


def _make_sample_source() -> OriginalStatementSource:
    return OriginalStatementSource(
        problem_id=42,
        problem_code="P1042",
        lang="en",
        title="Grid Path Sum",
        description_md=(
            "Given a grid with $1 \\le n \\le 10^5$ and diagram:\n"
            "![diagram](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000)\n"
            "And legacy ref ![extra](assets/1000A/fig1.png).\n"
            "Cost is \\$5 per move."
        ),
        input_format_md="First line contains $n$ ($1 \\le n \\le 10^5$).",
        output_format_md="Print a single integer.\n$$\n\\sum_{i=1}^{n} a_i\n$$",
        constraints_and_hints_md="```cpp\n// <b>ok inside code fence</b> $unbalanced\n```",
        samples=(
            OriginalSample(
                input_text="FROZEN_SAMPLE_INPUT_ALPHA_998877\n1 2 3\n",
                output_text="FROZEN_SAMPLE_OUTPUT_OMEGA_665544\n6\n",
                explanation="Because $1 + 2 + 3 = 6$.",
            ),
            OriginalSample(
                input_text="FROZEN_SECOND_INPUT_XYZ\n",
                output_text="FROZEN_SECOND_OUTPUT_UVW\n",
                explanation=None,
            ),
        ),
    )


def _setup_sqlite_db() -> tuple[Any, sessionmaker[Session], int, int, int]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with factory() as db:
        org = Organization(name="Alpha", slug="alpha", timezone="Asia/Shanghai", status="active")
        db.add(org)
        db.flush()
        teacher = User(
            org_id=org.id,
            username="teacher_tr",
            display_name="Teacher TR",
            password_hash="x",
            role="teacher",
            status="active",
        )
        db.add(teacher)
        db.flush()
        problem = Problem(
            problem_code="P1042",
            visibility="org_only",
            status="draft",
            origin_org_id=org.id,
            created_by=teacher.id,
            source_platform="codeforces",
            external_id="1999A",
            difficulty="easy",
            time_limit_ms=1000,
            memory_limit_kb=262144,
        )
        db.add(problem)
        db.flush()
        db.add(
            MediaAsset(
                public_id="123e4567-e89b-12d3-a456-426614174000",
                org_id=org.id,
                uploaded_by=teacher.id,
                problem_id=problem.id,
                mime_type="image/png",
                size_bytes=64,
                sha256="a" * 64,
                storage_rel_path="12/123e4567-e89b-12d3-a456-426614174000.png",
                status="attached",
            )
        )
        db.add(
            ProblemStatement(
                problem_id=problem.id,
                lang="en",
                is_original=True,
                is_stale=False,
                title="Grid Path Sum",
                description_md=(
                    "Compute $a + b$ with diagram "
                    "![fig](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
                    "and ![rel](assets/1999A/chart.png)."
                ),
                input_format_md="Two integers $a$ and $b$.",
                output_format_md="One integer $a + b$.",
                constraints_and_hints_md="$1 \\le a, b \\le 10^9$.",
                samples_json=[
                    {
                        "input": "NEVER_SEND_INPUT_TOKEN_111\n2 3\n",
                        "output": "NEVER_SEND_OUTPUT_TOKEN_222\n5\n",
                        "explanation": "Sum of $2$ and $3$ is $5$.",
                    }
                ],
            )
        )
        db.commit()
        return engine, factory, org.id, teacher.id, problem.id


def test_prompt_builder_strictly_omits_sample_inputs_and_outputs() -> None:
    source = _make_sample_source()
    translatable = extract_translatable_input(source)
    messages = build_translation_messages(translatable)

    serialized = json.dumps([m.to_dict() for m in messages], ensure_ascii=False)
    assert TASK_TAG_TRANSLATE in serialized
    assert "Grid Path Sum" in serialized
    assert "Because $1 + 2 + 3 = 6$." in serialized
    assert "/api/v1/assets/123e4567-e89b-12d3-a456-426614174000" in serialized
    assert "assets/1000A/fig1.png" in serialized

    assert "FROZEN_SAMPLE_INPUT_ALPHA_998877" not in serialized
    assert "FROZEN_SAMPLE_OUTPUT_OMEGA_665544" not in serialized
    assert "FROZEN_SECOND_INPUT_XYZ" not in serialized
    assert "FROZEN_SECOND_OUTPUT_UVW" not in serialized

    merged = merge_frozen_samples(source.samples, ("因为 $1 + 2 + 3 = 6$。", None))
    assert merged == [
        {
            "input": "FROZEN_SAMPLE_INPUT_ALPHA_998877\n1 2 3\n",
            "output": "FROZEN_SAMPLE_OUTPUT_OMEGA_665544\n6\n",
            "explanation": "因为 $1 + 2 + 3 = 6$。",
        },
        {
            "input": "FROZEN_SECOND_INPUT_XYZ\n",
            "output": "FROZEN_SECOND_OUTPUT_UVW\n",
        },
    ]


def test_post_validator_accepts_valid_markdown_latex_code_and_assets() -> None:
    source = _make_sample_source()
    draft = TranslatedStatementDraft(
        title="网格路径和",
        description_md=(
            "给定一个满足 $1 \\le n < 10^5$ 的网格，见图示：\n"
            "![图示](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000)\n"
            "以及补充图 ![附图](assets/1000A/fig1.png)。\n"
            "每次移动花费 \\$5，参见 <https://example.com>，行内代码 `<b>$unclosed` 允许。"
        ),
        input_format_md="第一行包含整数 $n$（$1 \\le n \\le 10^5$）。",
        output_format_md="输出一个整数：\n$$\n\\begin{aligned} x &= 1 \\\\ y &= 2 \\end{aligned}\n$$",
        constraints_and_hints_md="```cpp\n// <div>$unclosed</div>\n```\n~~~text\n<script>ok</script>\n~~~",
        sample_explanations=("因为 $1 + 2 + 3 = 6$。", None),
    )

    result = validate_translated_draft(source, draft)
    assert result.ok is True
    assert result.errors == ()


def test_post_validator_catches_all_four_invariants() -> None:
    source = _make_sample_source()

    bad_inline_latex = TranslatedStatementDraft(
        title="网格路径和",
        description_md=(
            "给定 $1 \\le n 缺少闭合，见 ![图](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
            "和 ![图2](assets/1000A/fig1.png)。"
        ),
        input_format_md="",
        output_format_md="",
        constraints_and_hints_md="",
        sample_explanations=("有效说明", None),
    )
    res_inline = validate_translated_draft(source, bad_inline_latex)
    assert res_inline.ok is False
    assert any("inline LaTeX '$'" in err for err in res_inline.errors)

    bad_display_latex = TranslatedStatementDraft(
        title="网格路径和",
        description_md=(
            "$$\n\\sum a_i\n$\n"
            "![图](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
            "![图2](assets/1000A/fig1.png)"
        ),
        input_format_md="",
        output_format_md="",
        constraints_and_hints_md="",
        sample_explanations=("说明", None),
    )
    res_display = validate_translated_draft(source, bad_display_latex)
    assert res_display.ok is False
    assert any("display LaTeX '$$'" in err for err in res_display.errors)

    bad_fence = TranslatedStatementDraft(
        title="网格路径和",
        description_md=(
            "![图](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
            "![图2](assets/1000A/fig1.png)"
        ),
        input_format_md="",
        output_format_md="",
        constraints_and_hints_md="```cpp\nint x = 1;\n",
        sample_explanations=("说明", None),
    )
    res_fence = validate_translated_draft(source, bad_fence)
    assert res_fence.ok is False
    assert any("unbalanced fenced code block" in err for err in res_fence.errors)

    bad_html = TranslatedStatementDraft(
        title="网格路径和",
        description_md=(
            "包含 <b>粗体</b> 和 <script>alert(1)</script> "
            "![图](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
            "![图2](assets/1000A/fig1.png)"
        ),
        input_format_md="带有 <img src=\"/x.png\">",
        output_format_md="",
        constraints_and_hints_md="",
        sample_explanations=("说明", None),
    )
    res_html = validate_translated_draft(source, bad_html)
    assert res_html.ok is False
    assert any("raw HTML tag" in err for err in res_html.errors)

    missing_assets = TranslatedStatementDraft(
        title="网格路径和",
        description_md="图片链接被丢弃了。",
        input_format_md="",
        output_format_md="",
        constraints_and_hints_md="",
        sample_explanations=("说明", None),
    )
    res_assets = validate_translated_draft(source, missing_assets)
    assert res_assets.ok is False
    assert any("/api/v1/assets/123e4567-e89b-12d3-a456-426614174000" in err for err in res_assets.errors)
    assert any("assets/1000A/fig1.png" in err for err in res_assets.errors)


def test_redis_lock_conflict_and_owner_safe_release() -> None:
    fake_raw = _FakeRedis()
    fake_cache = cast(Redis, fake_raw)
    assert acquire_translation_lock(fake_cache, problem_id=99, owner_token="owner-a", ttl_seconds=180) is True
    assert fake_raw.ttls[translation_lock_key(99)] == 180
    assert acquire_translation_lock(fake_cache, problem_id=99, owner_token="owner-b", ttl_seconds=180) is False

    assert release_translation_lock(fake_cache, problem_id=99, owner_token="owner-b") is False
    assert is_translation_locked(fake_cache, 99) is True

    assert claim_or_refresh_translation_lock(fake_cache, problem_id=99, owner_token="owner-b", ttl_seconds=180) is False
    assert claim_or_refresh_translation_lock(fake_cache, problem_id=99, owner_token="owner-a", ttl_seconds=180) is True

    assert release_translation_lock(fake_cache, problem_id=99, owner_token="owner-a") is True
    assert is_translation_locked(fake_cache, 99) is False


def test_execute_translation_job_retries_once_and_passes_on_retry() -> None:
    engine, factory, org_id, teacher_id, problem_id = _setup_sqlite_db()
    try:
        fake_cache = cast(Redis, _FakeRedis())
        fake_mq = cast(Redis, _FakeRedis())
        redis_clients = RedisClients(cache=fake_cache, mq=fake_mq)
        settings = _test_settings()
        audit = _RecordingAudit()

        with factory() as db:
            teacher = db.get(User, teacher_id)
            problem = db.get(Problem, problem_id)
            assert teacher is not None and problem is not None
            ctx = _make_teacher_ctx(teacher, org_id)
            queued = trigger_problem_translation(
                db,
                problem=problem,
                ctx=ctx,
                redis_clients=redis_clients,
                settings=settings,
            )
            assert queued.status == "queued"

            with pytest.raises(ApiError) as conflict_exc:
                trigger_problem_translation(
                    db,
                    problem=problem,
                    ctx=ctx,
                    redis_clients=redis_clients,
                    settings=settings,
                )
            assert conflict_exc.value.status_code == 409
            assert conflict_exc.value.code == "TRANSLATION_IN_PROGRESS"

        job = pop_translation_job(fake_mq)
        assert job is not None

        seen_payloads: list[dict[str, Any]] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_payloads.append(body)
            joined = "\n".join(m["content"] for m in body["messages"])
            assert "NEVER_SEND_INPUT_TOKEN_111" not in joined
            assert "NEVER_SEND_OUTPUT_TOKEN_222" not in joined

            if len(seen_payloads) == 1:
                assert TASK_TAG_TRANSLATE in joined
                reply = {
                    "title": "两数之和",
                    "description_md": "计算 $a + b 坏公式，还漏了图片。",
                    "input_format_md": "两个整数 $a$ 和 $b$。",
                    "output_format_md": "一个整数 $a + b$。",
                    "constraints_and_hints_md": "$1 \\le a, b \\le 10^9$。",
                    "sample_explanations": [{"index": 0, "explanation": "$2$ 加 $3$ 等于 $5$。"}],
                }
            else:
                assert TASK_TAG_TRANSLATE_RETRY in joined
                assert "unbalanced inline LaTeX" in joined
                assert "/api/v1/assets/123e4567-e89b-12d3-a456-426614174000" in joined
                assert "assets/1999A/chart.png" in joined
                reply = {
                    "title": "两数之和",
                    "description_md": (
                        "计算 $a + b$，图示 ![图](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
                        "和 ![图表](assets/1999A/chart.png)。"
                    ),
                    "input_format_md": "两个整数 $a$ 和 $b$。",
                    "output_format_md": "一个整数 $a + b$。",
                    "constraints_and_hints_md": "$1 \\le a, b \\le 10^9$。",
                    "sample_explanations": [{"index": 0, "explanation": "$2$ 加 $3$ 等于 $5$。"}],
                }

            return httpx.Response(
                200,
                json={
                    "model": "mock-deepseek-translate",
                    "choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}],
                },
            )

        llm = OpenAICompatibleLlmClient(
            base_url="https://mock-llm.local/v1",
            api_key="sk-unit-test-key",
            max_retries=0,
            sync_transport=httpx.MockTransport(_handler),
        )
        result = execute_translation_job(
            job,
            settings=settings,
            session_factory=factory,
            redis_cache=fake_cache,
            llm_client=llm,
            audit_recorder=audit,
        )

        assert len(seen_payloads) == 2
        assert result is not None
        assert result.status == "succeeded"
        assert result.retry_used is True
        assert result.translation_warnings == ()
        assert is_translation_locked(fake_cache, problem_id) is False
        assert len(audit.events) == 1
        assert audit.events[0].event_type == "problem.translated"

        with factory() as db:
            stmts = {
                s.lang: s
                for s in db.execute(
                    select(ProblemStatement).where(ProblemStatement.problem_id == problem_id)
                ).scalars().all()
            }
            assert stmts["en"].is_original is True
            assert stmts["en"].title == "Grid Path Sum"
            assert stmts["zh"].is_original is False
            assert stmts["zh"].is_stale is False
            assert stmts["zh"].translation_source == "ai_deepseek"
            assert stmts["zh"].translated_by == teacher_id
            assert stmts["zh"].samples_json[0]["input"] == "NEVER_SEND_INPUT_TOKEN_111\n2 3\n"
            assert stmts["zh"].samples_json[0]["output"] == "NEVER_SEND_OUTPUT_TOKEN_222\n5\n"
            assert stmts["zh"].samples_json[0]["explanation"] == "$2$ 加 $3$ 等于 $5$。"

            problem = db.get(Problem, problem_id)
            assert problem is not None
            prompt_ctx = load_original_prompt_context(db, problem)
            assert prompt_ctx.statement_lang == "en"
            assert prompt_ctx.title == "Grid Path Sum"

            status = get_translation_status(
                db,
                problem=problem,
                redis_cache=fake_cache,
                settings=settings,
            )
            assert status.status == "succeeded"
            assert status.has_zh_translation is True
            assert status.zh_translation_source == "ai_deepseek"
    finally:
        engine.dispose()


def test_execute_translation_job_persists_warning_draft_after_second_failure() -> None:
    engine, factory, org_id, teacher_id, problem_id = _setup_sqlite_db()
    try:
        fake_cache = cast(Redis, _FakeRedis())
        fake_mq = cast(Redis, _FakeRedis())
        redis_clients = RedisClients(cache=fake_cache, mq=fake_mq)
        settings = _test_settings()
        audit = _RecordingAudit()

        with factory() as db:
            teacher = db.get(User, teacher_id)
            problem = db.get(Problem, problem_id)
            assert teacher is not None and problem is not None
            ctx = _make_teacher_ctx(teacher, org_id)
            trigger_problem_translation(
                db,
                problem=problem,
                ctx=ctx,
                redis_clients=redis_clients,
                settings=settings,
            )

        job = pop_translation_job(fake_mq)
        assert job is not None

        calls = 0

        def _always_broken(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            reply = {
                "title": "草稿两数之和",
                "description_md": "仍然包含 <script>bad()</script> 和未闭合 $a + b",
                "input_format_md": "两个整数 $a, b$。",
                "output_format_md": "一个整数。",
                "constraints_and_hints_md": "",
                "sample_explanations": [{"index": 0, "explanation": "样例说明。"}],
            }
            return httpx.Response(
                200,
                json={
                    "model": "mock-deepseek-translate",
                    "choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}],
                },
            )

        llm = OpenAICompatibleLlmClient(
            base_url="https://mock-llm.local/v1",
            api_key="sk-unit-test-key",
            max_retries=0,
            sync_transport=httpx.MockTransport(_always_broken),
        )
        result = execute_translation_job(
            job,
            settings=settings,
            session_factory=factory,
            redis_cache=fake_cache,
            llm_client=llm,
            audit_recorder=audit,
        )

        assert calls == 2
        assert result is not None
        assert result.status == "warning_draft"
        assert result.retry_used is True
        assert len(result.translation_warnings) >= 3
        assert is_translation_locked(fake_cache, problem_id) is False

        with factory() as db:
            stmts = {
                s.lang: s
                for s in db.execute(
                    select(ProblemStatement).where(ProblemStatement.problem_id == problem_id)
                ).scalars().all()
            }
            assert stmts["en"].is_original is True
            assert stmts["zh"].title == "草稿两数之和"
            assert stmts["zh"].translation_source == "ai_deepseek"
            assert stmts["zh"].samples_json[0]["input"] == "NEVER_SEND_INPUT_TOKEN_111\n2 3\n"
            assert stmts["zh"].samples_json[0]["output"] == "NEVER_SEND_OUTPUT_TOKEN_222\n5\n"

            teacher = db.get(User, teacher_id)
            problem = db.get(Problem, problem_id)
            assert teacher is not None and problem is not None
            ctx = _make_teacher_ctx(teacher, org_id)
            create_or_update_problem(
                db,
                ctx=ctx,
                problem=problem,
                payload=ProblemUpdateRequest(
                    statements=[
                        ProblemStatementPayload(
                            lang="en",
                            is_original=True,
                            title=stmts["en"].title,
                            description_md=stmts["en"].description_md,
                            input_format_md=stmts["en"].input_format_md,
                            output_format_md=stmts["en"].output_format_md,
                            constraints_and_hints_md=stmts["en"].constraints_and_hints_md,
                            samples=[
                                ProblemSamplePayload(
                                    input="NEVER_SEND_INPUT_TOKEN_111\n2 3\n",
                                    output="NEVER_SEND_OUTPUT_TOKEN_222\n5\n",
                                    explanation="Sum of $2$ and $3$ is $5$.",
                                )
                            ],
                        ),
                        ProblemStatementPayload(
                            lang="zh",
                            title="教师精修两数之和",
                            translation_source="ai_deepseek",
                            description_md="人工精修后的安全题面。",
                            input_format_md="输入 $a, b$。",
                            output_format_md="输出 $a + b$。",
                            constraints_and_hints_md="",
                            samples=[
                                ProblemSamplePayload(
                                    input="NEVER_SEND_INPUT_TOKEN_111\n2 3\n",
                                    output="NEVER_SEND_OUTPUT_TOKEN_222\n5\n",
                                    explanation="手工说明。",
                                )
                            ],
                        ),
                    ]
                ),
            )
            zh_after = db.execute(
                select(ProblemStatement).where(
                    ProblemStatement.problem_id == problem_id,
                    ProblemStatement.lang == "zh",
                )
            ).scalar_one()
            assert zh_after.translation_source == "manual"
            assert zh_after.is_stale is False
            assert zh_after.translated_by == teacher_id

            enqueued_auto = enqueue_auto_translation_for_problem(
                db,
                problem=problem,
                ctx=ctx,
                redis_clients=redis_clients,
                settings=settings,
            )
            assert enqueued_auto is False
            assert pop_translation_job(fake_mq) is None
    finally:
        engine.dispose()


def test_trigger_rejects_unconfigured_llm_and_chinese_original() -> None:
    engine, factory, org_id, teacher_id, problem_id = _setup_sqlite_db()
    try:
        fake_cache = cast(Redis, _FakeRedis())
        fake_mq = cast(Redis, _FakeRedis())
        redis_clients = RedisClients(cache=fake_cache, mq=fake_mq)

        with factory() as db:
            teacher = db.get(User, teacher_id)
            problem = db.get(Problem, problem_id)
            assert teacher is not None and problem is not None
            ctx = _make_teacher_ctx(teacher, org_id)

            with pytest.raises(ApiError) as unconf_exc:
                trigger_problem_translation(
                    db,
                    problem=problem,
                    ctx=ctx,
                    redis_clients=redis_clients,
                    settings=_test_settings(configured=False),
                )
            assert unconf_exc.value.status_code == 503
            assert unconf_exc.value.code == "LLM_NOT_CONFIGURED"

            zh_prob = Problem(
                problem_code="P1043",
                visibility="org_only",
                status="draft",
                origin_org_id=org_id,
                created_by=teacher_id,
                source_platform="local",
                difficulty="easy",
                time_limit_ms=1000,
                memory_limit_kb=262144,
            )
            db.add(zh_prob)
            db.flush()
            db.add(
                ProblemStatement(
                    problem_id=zh_prob.id,
                    lang="zh",
                    is_original=True,
                    is_stale=False,
                    title="中文原题",
                    description_md="已经是中文原题。",
                    input_format_md="",
                    output_format_md="",
                    constraints_and_hints_md="",
                    samples_json=[{"input": "1\n", "output": "1\n"}],
                )
            )
            db.commit()

            with pytest.raises(ApiError) as zh_exc:
                trigger_problem_translation(
                    db,
                    problem=zh_prob,
                    ctx=ctx,
                    redis_clients=redis_clients,
                    settings=_test_settings(configured=True),
                )
            assert zh_exc.value.status_code == 422
            assert zh_exc.value.code == "ORIGINAL_STATEMENT_ALREADY_ZH"
    finally:
        engine.dispose()


def test_parse_translation_response_tolerates_aliases_and_preserves_sample_fallback() -> None:
    source = _make_sample_source()
    raw = json.dumps(
        {
            "title": "别名测试",
            "description": "描述 $x$",
            "input_format": "输入",
            "output_format": "输出",
            "constraints_and_hints": "范围",
            "sample_explanations": ["翻译后的解释"],
        },
        ensure_ascii=False,
    )
    draft = parse_translation_response(raw, source=source)
    assert draft.title == "别名测试"
    assert draft.description_md == "描述 $x$"
    assert draft.sample_explanations == ("翻译后的解释", None)


def test_get_translation_status_reads_redis_before_fresh_db_snapshot() -> None:
    from app.modules.translation import service as tr_service
    from app.modules.translation.store import TranslationStatusRecord, save_translation_status

    engine, factory, _org_id, _teacher_id, problem_id = _setup_sqlite_db()
    redis_cache = _FakeRedis()
    call_order: list[str] = []
    try:
        save_translation_status(
            cast(Any, redis_cache),
            TranslationStatusRecord(
                problem_id=problem_id,
                problem_code="P1042",
                job_id="tr_order_check",
                status="succeeded",
                source_lang="en",
                target_lang="zh",
                trigger="manual",
                model="deepseek-chat",
                updated_at="2026-12-04T05:00:00Z",
            ),
        )
        orig_load_status = tr_service.load_translation_status
        orig_load_stmts = tr_service._load_problem_statements

        def _spy_load_status(rc: Any, pid: int) -> Any:
            call_order.append("redis_status")
            return orig_load_status(rc, pid)

        def _spy_load_stmts(session: Any, pid: int) -> Any:
            call_order.append("db_statements")
            return orig_load_stmts(session, pid)

        with factory() as db:
            problem = db.get(Problem, problem_id)
            assert problem is not None
            orig_rollback = db.rollback

            def _spy_rollback() -> None:
                call_order.append("db_rollback")
                orig_rollback()

            db.rollback = _spy_rollback
            tr_service.load_translation_status = _spy_load_status
            tr_service._load_problem_statements = _spy_load_stmts
            try:
                status = tr_service.get_translation_status(
                    db,
                    problem=problem,
                    redis_cache=cast(Any, redis_cache),
                    settings=_test_settings(configured=True),
                )
            finally:
                tr_service.load_translation_status = orig_load_status
                tr_service._load_problem_statements = orig_load_stmts

            assert status.status == "succeeded"
            assert call_order == ["redis_status", "db_rollback", "db_statements"]
    finally:
        engine.dispose()


def test_blockquoted_unclosed_fence_emits_single_error() -> None:
    source = _make_sample_source()
    draft = TranslatedStatementDraft(
        title="网格路径和",
        description_md=(
            "> ```text\n> sample line\n```\n"
            "![图](/api/v1/assets/123e4567-e89b-12d3-a456-426614174000) "
            "![图2](assets/1000A/fig1.png)"
        ),
        input_format_md="",
        output_format_md="",
        constraints_and_hints_md="",
        sample_explanations=("说明", None),
    )
    res = validate_translated_draft(source, draft)
    assert res.ok is False
    fence_errors = [e for e in res.errors if "unbalanced fenced code block" in e]
    assert len(fence_errors) == 1
