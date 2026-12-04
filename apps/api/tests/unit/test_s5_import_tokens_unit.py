from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.core.logging import REDACTED, Redactor
from app.models import (
    Base,
    ImportApiToken,
    MediaAsset,
    Organization,
    Problem,
    ProblemStatement,
    User,
)
from app.models.org_user import utc_now
from app.modules.auth.errors import ApiError
from app.modules.auth.passwords import hash_password
from app.modules.auth.types import ActorUser, AuthContext, Role, UserStatus
from app.modules.import_tokens.auth import extract_bearer_token
from app.modules.import_tokens.crypto import (
    IMPORT_TOKEN_MAGIC_PREFIX,
    IMPORT_TOKEN_PREFIX_LEN,
    constant_time_hash_equals,
    generate_import_token,
    hash_import_token,
    is_well_formed_import_token,
)
from app.modules.import_tokens.service import (
    authenticate_import_token,
    compute_token_status,
    create_import_token,
    resolve_machine_import_visibility,
    revoke_import_token,
)
from app.modules.importer.bundles import (
    build_validated_bundle_from_files,
    create_test_bundle_for_problem,
    verify_test_bundle_for_problem,
)
from app.modules.importer.service import (
    ImportItemValidationError,
    execute_problem_import,
    parse_import_item,
    parse_import_json_bytes,
)
from app.modules.problems.asset_storage import AssetStorage
from app.modules.problems.schemas import (
    ProblemSamplePayload,
    ProblemStatementPayload,
    ProblemUpdateRequest,
)
from app.modules.problems.service import (
    create_or_update_problem,
    test_bundle_to_summary as _bundle_to_summary,
)


def _make_request(headers: dict[str, str] | None = None) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    return Request({"type": "http", "method": "POST", "path": "/api/v1/import/problems", "headers": raw_headers})


def _make_auth_ctx(user: User, org_name: str | None = None) -> AuthContext:
    return AuthContext(
        actor_user=ActorUser(
            id=user.id,
            org_id=user.org_id,
            org_name=org_name,
            username=user.username,
            display_name=user.display_name,
            role=Role(user.role),
            status=UserStatus(user.status),
            must_change_password=False,
            avatar_url=None,
            preferred_language="cpp20",
            bio=None,
        ),
        effective_org_id=user.org_id,
        is_acting_org=False,
        session_id="unit-test-session",
    )


def test_token_crypto_entropy_prefix_hashing_and_log_redaction() -> None:
    tok1, prefix1 = generate_import_token()
    tok2, prefix2 = generate_import_token()

    assert tok1 != tok2
    assert tok1.startswith(IMPORT_TOKEN_MAGIC_PREFIX)
    assert len(tok1) >= len(IMPORT_TOKEN_MAGIC_PREFIX) + 43
    assert len(prefix1) == IMPORT_TOKEN_PREFIX_LEN
    assert tok1.startswith(prefix1)
    assert prefix1 != tok1
    assert is_well_formed_import_token(tok1)
    assert not is_well_formed_import_token(prefix1)
    assert not is_well_formed_import_token("not_a_valid_token")

    h1 = hash_import_token(tok1, "salt-alpha")
    h1_same = hash_import_token(tok1, "salt-alpha")
    h1_other_salt = hash_import_token(tok1, "salt-beta")
    h2 = hash_import_token(tok2, "salt-alpha")

    assert len(h1) == 64
    assert constant_time_hash_equals(h1, h1_same)
    assert not constant_time_hash_equals(h1, h1_other_salt)
    assert not constant_time_hash_equals(h1, h2)

    redactor = Redactor()
    msg = f"created token prefix={prefix1} secret={tok1}"
    redacted = redactor.redact_text(msg)
    assert tok1 not in redacted
    assert prefix1 in redacted
    assert REDACTED in redacted


def test_extract_bearer_token_strict_isolation() -> None:
    with pytest.raises(ApiError) as missing_exc:
        extract_bearer_token(_make_request({"Cookie": "algo_session=valid_cookie_value"}))
    assert missing_exc.value.status_code == 401
    assert missing_exc.value.headers == {"WWW-Authenticate": "Bearer"}

    with pytest.raises(ApiError) as wrong_scheme:
        extract_bearer_token(_make_request({"Authorization": "Basic dXNlcjpwYXNz"}))
    assert wrong_scheme.value.status_code == 401

    with pytest.raises(ApiError) as extra_parts:
        extract_bearer_token(_make_request({"Authorization": "Bearer tok1 tok2"}))
    assert extra_parts.value.status_code == 401

    tok, _ = generate_import_token()
    assert extract_bearer_token(_make_request({"Authorization": f"bearer {tok}"})) == tok


def test_token_lifecycle_auth_revocation_expiry_and_org_guards() -> None:
    engine = create_engine("sqlite:///:memory:")
    salt = "unit-test-session-salt"
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            org_a = Organization(name="Org A", slug="org-a", status="active")
            org_b = Organization(name="Org B", slug="org-b", status="active")
            db.add_all([org_a, org_b])
            db.flush()

            super_admin = User(
                org_id=None,
                username="root_admin",
                display_name="Root Admin",
                password_hash=hash_password("Pass#123456"),
                role="super_admin",
                status="active",
            )
            org_admin_a = User(
                org_id=org_a.id,
                username="admin_a",
                display_name="Admin A",
                password_hash=hash_password("Pass#123456"),
                role="org_admin",
                status="active",
            )
            db.add_all([super_admin, org_admin_a])
            db.commit()

            with pytest.raises(ApiError) as past_exp:
                create_import_token(
                    db,
                    org_id=None,
                    created_by=super_admin.id,
                    name="Past Token",
                    default_visibility=None,
                    expires_at=utc_now() - dt.timedelta(minutes=1),
                    secret_salt=salt,
                )
            assert past_exp.value.status_code == 422
            assert past_exp.value.code == "INVALID_EXPIRES_AT"

            with pytest.raises(ApiError) as bad_admin_vis:
                create_import_token(
                    db,
                    org_id=None,
                    created_by=super_admin.id,
                    name="Bad Admin Vis",
                    default_visibility="org_only",
                    expires_at=None,
                    secret_salt=salt,
                )
            assert bad_admin_vis.value.status_code == 422
            assert bad_admin_vis.value.code == "INVALID_VISIBILITY"

            with pytest.raises(ApiError) as bad_org_vis:
                create_import_token(
                    db,
                    org_id=org_a.id,
                    created_by=org_admin_a.id,
                    name="Bad Org Vis",
                    default_visibility="platform_public",
                    expires_at=None,
                    secret_salt=salt,
                )
            assert bad_org_vis.value.status_code == 422
            assert bad_org_vis.value.code == "INVALID_VISIBILITY"

            admin_rec, admin_plain = create_import_token(
                db,
                org_id=None,
                created_by=super_admin.id,
                name="Platform Crawler",
                default_visibility=None,
                expires_at=utc_now() + dt.timedelta(days=7),
                secret_salt=salt,
            )
            assert admin_rec.default_visibility == "platform_public"
            assert admin_rec.token_hash != admin_plain
            assert compute_token_status(admin_rec) == "active"

            org_rec, org_plain = create_import_token(
                db,
                org_id=org_a.id,
                created_by=org_admin_a.id,
                name="Org A Crawler",
                default_visibility="private",
                expires_at=None,
                secret_salt=salt,
            )
            assert org_rec.default_visibility == "private"

            admin_auth = authenticate_import_token(db, raw_token=admin_plain, secret_salt=salt)
            assert admin_auth.org_id is None
            assert admin_auth.token.last_used_at is not None
            assert resolve_machine_import_visibility(admin_auth, None) == "platform_public"
            with pytest.raises(ApiError) as admin_org_vis:
                resolve_machine_import_visibility(admin_auth, "org_only")
            assert admin_org_vis.value.status_code == 422

            org_auth = authenticate_import_token(db, raw_token=org_plain, secret_salt=salt)
            assert org_auth.org_id == org_a.id
            assert resolve_machine_import_visibility(org_auth, None) == "private"
            with pytest.raises(ApiError) as priv_esc:
                resolve_machine_import_visibility(org_auth, "org_only")
            assert priv_esc.value.status_code == 403
            with pytest.raises(ApiError) as pub_esc:
                resolve_machine_import_visibility(org_auth, "platform_public")
            assert pub_esc.value.status_code == 403

            with pytest.raises(ApiError) as cross_org_revoke:
                revoke_import_token(
                    db,
                    token_id=org_rec.id,
                    org_id=org_b.id,
                    revoked_by=super_admin.id,
                )
            assert cross_org_revoke.value.status_code == 404

            org_a.status = "suspended"
            db.commit()
            with pytest.raises(ApiError) as suspended_exc:
                authenticate_import_token(db, raw_token=org_plain, secret_salt=salt)
            assert suspended_exc.value.status_code == 401
            assert suspended_exc.value.code == "ORG_INACTIVE"

            org_a.status = "active"
            org_admin_a.status = "disabled"
            db.commit()
            with pytest.raises(ApiError) as disabled_exc:
                authenticate_import_token(db, raw_token=org_plain, secret_salt=salt)
            assert disabled_exc.value.status_code == 401
            assert disabled_exc.value.code == "IMPORT_TOKEN_ISSUER_INACTIVE"

            org_admin_a.status = "active"
            db.commit()
            revoked_rec, newly_revoked = revoke_import_token(
                db,
                token_id=org_rec.id,
                org_id=org_a.id,
                revoked_by=org_admin_a.id,
            )
            assert newly_revoked is True
            assert compute_token_status(revoked_rec) == "revoked"
            _, second_revoke = revoke_import_token(
                db,
                token_id=org_rec.id,
                org_id=org_a.id,
                revoked_by=org_admin_a.id,
            )
            assert second_revoke is False

            with pytest.raises(ApiError) as revoked_exc:
                authenticate_import_token(db, raw_token=org_plain, secret_salt=salt)
            assert revoked_exc.value.status_code == 401
            assert revoked_exc.value.code == "IMPORT_TOKEN_REVOKED"

            db_admin = db.get(ImportApiToken, admin_rec.id)
            assert db_admin is not None
            db_admin.expires_at = utc_now() - dt.timedelta(seconds=5)
            db.commit()
            assert compute_token_status(db_admin) == "expired"
            with pytest.raises(ApiError) as expired_exc:
                authenticate_import_token(db, raw_token=admin_plain, secret_salt=salt)
            assert expired_exc.value.status_code == 401
            assert expired_exc.value.code == "IMPORT_TOKEN_EXPIRED"
    finally:
        engine.dispose()


def test_bilingual_import_update_statement_preserves_manual_zh_and_marks_stale(
    tmp_path: Path,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    storage = AssetStorage(tmp_path / "assets")
    testcases_dir = tmp_path / "testcases"

    with pytest.raises(ImportItemValidationError) as bad_lang:
        parse_import_item(
            {
                "source_platform": "codeforces",
                "external_id": "2000A",
                "title": "Invalid Lang",
                "statement_language": "fr",
                "time_limit_ms": 1000,
                "memory_limit_kb": 262144,
                "statement": {
                    "description": "Test",
                    "input_format": "In",
                    "output_format": "Out",
                    "constraints_and_hints": "Hints",
                },
                "samples": [{"input": "1\n", "output": "1\n"}],
            }
        )
    assert bad_lang.value.code == "INVALID_STATEMENT_LANGUAGE"

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            org = Organization(name="Alpha OI", slug="alpha-oi", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id,
                username="teacher_bilingual",
                display_name="Teacher Bi",
                password_hash=hash_password("Pass#123456"),
                role="teacher",
                status="active",
            )
            db.add(teacher)
            db.commit()
            ctx = _make_auth_ctx(teacher, org.name)

            gen_hooks: list[int] = []
            tr_hooks: list[int] = []

            initial_payload = {
                "schema_version": "1.0",
                "source_platform": "atcoder",
                "external_id": "abc350_a",
                "statement_language": "ja",
                "auto_generate_tests": True,
                "auto_translate": True,
                "title": "Past ABCs",
                "time_limit_ms": 2000,
                "memory_limit_kb": 262144,
                "difficulty": "easy",
                "statement": {
                    "description": "Original Japanese description v1.",
                    "input_format": "One string S.",
                    "output_format": "Yes or No.",
                    "constraints_and_hints": "|S| = 6.",
                },
                "samples": [{"input": "ABC349\n", "output": "Yes\n"}],
            }
            rep1 = execute_problem_import(
                db,
                ctx=ctx,
                package=parse_import_json_bytes(json.dumps(initial_payload).encode("utf-8")),
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="skip",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
                on_auto_generate_tests=lambda _db, p, _ctx: gen_hooks.append(p.id),
                on_auto_translate=lambda _db, p, _ctx: tr_hooks.append(p.id),
            )
            assert rep1.created == 1
            assert rep1.items[0].statement_language == "ja"
            assert rep1.items[0].auto_generate_tests is True
            assert rep1.items[0].auto_translate is True
            assert rep1.items[0].translation_stale is False
            assert len(gen_hooks) == 1
            assert len(tr_hooks) == 1

            prob = db.get(Problem, rep1.items[0].problem_id)
            assert prob is not None
            stmts = db.execute(
                select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
            ).scalars().all()
            assert len(stmts) == 1
            assert stmts[0].lang == "ja"
            assert stmts[0].is_original is True
            assert stmts[0].is_stale is False

            patch_req = ProblemUpdateRequest(
                statements=[
                    ProblemStatementPayload(
                        lang="ja",
                        title="Past ABCs",
                        description_md="Original Japanese description v1.",
                        input_format_md="One string S.",
                        output_format_md="Yes or No.",
                        constraints_and_hints_md="|S| = 6.",
                        samples=[ProblemSamplePayload(input="ABC349\n", output="Yes\n")],
                    ),
                    ProblemStatementPayload(
                        lang="zh",
                        title="历史 ABC 场次（教师手工精修）",
                        description_md="教师手工编辑的中文题面，重新导入时不可覆盖。",
                        input_format_md="输入一个长度为 6 的字符串 S。",
                        output_format_md="输出 Yes 或 No。",
                        constraints_and_hints_md="保证格式合法。",
                        samples=[ProblemSamplePayload(input="ABC349\n", output="Yes\n")],
                    ),
                ]
            )
            create_or_update_problem(db, ctx=ctx, payload=patch_req, problem=prob)

            stmts_after_patch = {
                s.lang: s
                for s in db.execute(
                    select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
                ).scalars().all()
            }
            assert stmts_after_patch["ja"].is_original is True
            assert stmts_after_patch["zh"].is_original is False
            assert stmts_after_patch["zh"].is_stale is False
            assert stmts_after_patch["zh"].translation_source == "manual"
            assert stmts_after_patch["zh"].translated_by == teacher.id

            update_payload = {
                "schema_version": "1.0",
                "source_platform": "atcoder",
                "external_id": "abc350_a",
                "statement_language": "ja",
                "time_limit_ms": 2000,
                "memory_limit_kb": 262144,
                "difficulty": "easy",
                "statements": [
                    {
                        "lang": "ja",
                        "title": "Past ABCs (Updated Original)",
                        "description": "Updated Japanese description v2.",
                        "input_format": "One string S (v2).",
                        "output_format": "Yes or No.",
                        "constraints_and_hints": "|S| = 6.",
                        "samples": [{"input": "ABC349\n", "output": "Yes\n"}],
                    },
                    {
                        "lang": "zh",
                        "title": "THIS MUST NOT OVERWRITE MANUAL ZH",
                        "description": "SHOULD BE IGNORED",
                        "input_format": "IGNORED",
                        "output_format": "IGNORED",
                        "constraints_and_hints": "IGNORED",
                        "samples": [{"input": "ABC349\n", "output": "Yes\n"}],
                    },
                ],
            }
            rep2 = execute_problem_import(
                db,
                ctx=ctx,
                package=parse_import_json_bytes(json.dumps(update_payload).encode("utf-8")),
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="update_statement",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )
            assert rep2.updated == 1
            assert rep2.items[0].translation_stale is True
            assert any("translation_stale" in w for w in rep2.items[0].warnings)

            stmts_after_update = {
                s.lang: s
                for s in db.execute(
                    select(ProblemStatement).where(ProblemStatement.problem_id == prob.id)
                ).scalars().all()
            }
            assert stmts_after_update["ja"].is_original is True
            assert stmts_after_update["ja"].is_stale is False
            assert stmts_after_update["ja"].title == "Past ABCs (Updated Original)"
            assert stmts_after_update["ja"].description_md == "Updated Japanese description v2."

            assert stmts_after_update["zh"].is_original is False
            assert stmts_after_update["zh"].is_stale is True
            assert stmts_after_update["zh"].title == "历史 ABC 场次（教师手工精修）"
            assert (
                stmts_after_update["zh"].description_md
                == "教师手工编辑的中文题面，重新导入时不可覆盖。"
            )
            assert stmts_after_update["zh"].translation_source == "manual"
            assert stmts_after_update["zh"].translated_by == teacher.id

            pending_assets = db.execute(
                select(MediaAsset).where(MediaAsset.status == "pending")
            ).scalars().all()
            assert pending_assets == []
    finally:
        engine.dispose()


def test_verify_test_bundle_records_metadata_idempotently(tmp_path: Path) -> None:
    engine = create_engine("sqlite:///:memory:")
    testcases_dir = tmp_path / "testcases"
    try:
        Base.metadata.create_all(engine)
        with Session(engine, expire_on_commit=False) as db:
            org = Organization(name="Verify Org", slug="verify-org", status="active")
            db.add(org)
            db.flush()
            teacher_1 = User(
                org_id=org.id,
                username="verifier_one",
                display_name="Verifier One",
                password_hash=hash_password("Pass#123456"),
                role="teacher",
                status="active",
            )
            teacher_2 = User(
                org_id=org.id,
                username="verifier_two",
                display_name="Verifier Two",
                password_hash=hash_password("Pass#123456"),
                role="teacher",
                status="active",
            )
            db.add_all([teacher_1, teacher_2])
            db.flush()

            prob = Problem(
                problem_code="P9999",
                visibility="org_only",
                status="draft",
                origin_org_id=org.id,
                created_by=teacher_1.id,
            )
            db.add(prob)
            db.commit()

            spec = build_validated_bundle_from_files(
                [("1.in", b"1 2\n"), ("1.out", b"3\n")]
            )
            bundle, _ = create_test_bundle_for_problem(
                db,
                problem=prob,
                uploaded_by=teacher_1.id,
                provenance="imported",
                spec=spec,
                testcases_dir=testcases_dir,
                commit=True,
            )
            assert bundle.verified_by is None
            assert bundle.verified_at is None

            verified, newly = verify_test_bundle_for_problem(
                db,
                problem=prob,
                bundle_id=bundle.id,
                verified_by=teacher_1.id,
            )
            assert newly is True
            assert verified.verified_by == teacher_1.id
            assert verified.verified_at is not None
            first_ts = verified.verified_at
            summary = _bundle_to_summary(verified)
            assert summary.verified_by == teacher_1.id
            assert summary.verified_by_username == "verifier_one"
            assert summary.verified_at == first_ts

            verified_again, newly_again = verify_test_bundle_for_problem(
                db,
                problem=prob,
                bundle_id=bundle.id,
                verified_by=teacher_2.id,
            )
            assert newly_again is False
            assert verified_again.verified_by == teacher_1.id
            assert verified_again.verified_at == first_ts

            with pytest.raises(ApiError) as missing_exc:
                verify_test_bundle_for_problem(
                    db,
                    problem=prob,
                    bundle_id=999999,
                    verified_by=teacher_1.id,
                )
            assert missing_exc.value.status_code == 404
    finally:
        engine.dispose()


def test_update_statement_from_zh_only_to_bilingual_en_zh_preserves_incoming_zh(
    tmp_path: Path,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    storage = AssetStorage(tmp_path / "assets")
    testcases_dir = tmp_path / "testcases"
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            org = Organization(name="Org Bilingual", slug="org-bilingual", status="active")
            db.add(org)
            db.flush()
            teacher = User(
                org_id=org.id,
                username="bilingual_teacher",
                display_name="Bilingual Teacher",
                password_hash=hash_password("Pass#123456"),
                role="teacher",
                status="active",
            )
            db.add(teacher)
            db.commit()

            ctx = _make_auth_ctx(teacher, org.name)

            initial_payload = {
                "schema_version": "1.0",
                "source_platform": "codeforces",
                "external_id": "1900A",
                "title": "旧中文标题",
                "time_limit_ms": 1000,
                "memory_limit_kb": 262144,
                "difficulty": "easy",
                "statement": {
                    "description": "旧中文描述。",
                    "input_format": "输入整数 n。",
                    "output_format": "输出答案。",
                    "constraints_and_hints": "1 <= n <= 100。",
                },
                "samples": [{"input": "1\n", "output": "1\n"}],
            }
            rep1 = execute_problem_import(
                db,
                ctx=ctx,
                package=parse_import_json_bytes(json.dumps(initial_payload).encode("utf-8")),
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="skip",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )
            assert rep1.created == 1
            prob_id = rep1.items[0].problem_id
            assert prob_id is not None

            bilingual_update_payload = {
                "schema_version": "1.0",
                "source_platform": "codeforces",
                "external_id": "1900A",
                "statement_language": "en",
                "time_limit_ms": 1000,
                "memory_limit_kb": 262144,
                "difficulty": "easy",
                "statements": [
                    {
                        "lang": "en",
                        "is_original": True,
                        "title": "English Title",
                        "description": "Original English statement.",
                        "input_format": "One integer n.",
                        "output_format": "One integer.",
                        "constraints_and_hints": "1 <= n <= 100.",
                        "samples": [{"input": "1\n", "output": "1\n"}],
                    },
                    {
                        "lang": "zh",
                        "title": "中文标题 v2",
                        "description": "随包提供的中文题面。",
                        "input_format": "输入整数 n。",
                        "output_format": "输出答案。",
                        "constraints_and_hints": "1 <= n <= 100。",
                        "samples": [{"input": "1\n", "output": "1\n"}],
                    },
                ],
            }
            rep2 = execute_problem_import(
                db,
                ctx=ctx,
                package=parse_import_json_bytes(
                    json.dumps(bilingual_update_payload).encode("utf-8")
                ),
                visibility="org_only",
                origin_org_id=org.id,
                on_conflict="update_statement",
                asset_storage=storage,
                testcases_dir=testcases_dir,
                max_asset_bytes=5 * 1024 * 1024,
                require_org_id=org.id,
            )
            assert rep2.updated == 1
            assert rep2.items[0].translation_stale is False

            stmts = {
                s.lang: s
                for s in db.execute(
                    select(ProblemStatement).where(ProblemStatement.problem_id == prob_id)
                ).scalars().all()
            }
            assert set(stmts.keys()) == {"en", "zh"}
            assert stmts["en"].is_original is True
            assert stmts["en"].title == "English Title"
            assert stmts["zh"].is_original is False
            assert stmts["zh"].title == "中文标题 v2"
            assert stmts["zh"].is_stale is False
    finally:
        engine.dispose()
