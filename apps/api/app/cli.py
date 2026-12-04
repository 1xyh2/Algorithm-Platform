from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.logging import configure_logging
from app.core.redis_clients import create_redis_clients
from app.models.org_user import User
from app.modules.auth.passwords import hash_password, validate_password_policy
from app.modules.ops.dr import reconcile_after_restore
from app.modules.problems.topic_tags_seed import seed_topic_tags

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SeedHookResult:
    name: str
    status: Literal["applied", "unchanged"]
    detail: str


@dataclass(frozen=True)
class SeedHook:
    name: str
    run: Callable[[Session, Settings], SeedHookResult]


def _verify_alembic_baseline(session: Session, _settings: Settings) -> SeedHookResult:
    revision = session.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
    if not revision:
        raise RuntimeError("alembic_version table is empty; run 'alembic upgrade head' first")
    return SeedHookResult(
        name="alembic_baseline_check",
        status="unchanged",
        detail=f"schema at revision {revision}",
    )


def _seed_bootstrap_super_admin(session: Session, settings: Settings) -> SeedHookResult:
    username = settings.bootstrap_super_admin_username.strip()
    if not username:
        raise RuntimeError("BOOTSTRAP_SUPER_ADMIN_USERNAME must not be blank")

    existing = session.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if existing is not None:
        if existing.role != "super_admin" or existing.org_id is not None:
            raise RuntimeError(
                f"bootstrap username {username!r} is already taken by a non-super_admin account"
            )
        return SeedHookResult(
            name="bootstrap_super_admin",
            status="unchanged",
            detail=f"super_admin '{username}' already exists",
        )

    raw_password = (
        settings.bootstrap_super_admin_password.get_secret_value()
        if settings.bootstrap_super_admin_password is not None
        else ""
    )
    if not raw_password.strip():
        raise RuntimeError(
            "BOOTSTRAP_SUPER_ADMIN_PASSWORD is required to create the initial super_admin user"
        )
    validate_password_policy(raw_password)

    display_name = settings.bootstrap_super_admin_display_name.strip() or username
    user = User(
        org_id=None,
        username=username,
        display_name=display_name,
        password_hash=hash_password(raw_password),
        role="super_admin",
        status="active",
        must_change_password=settings.bootstrap_super_admin_must_change_password,
        preferred_language="cpp20",
    )
    try:
        with session.begin_nested():
            session.add(user)
            session.flush()
    except IntegrityError:
        concurrent = session.execute(
            select(User).where(User.username == username)
        ).scalar_one_or_none()
        if concurrent is not None and concurrent.role == "super_admin" and concurrent.org_id is None:
            return SeedHookResult(
                name="bootstrap_super_admin",
                status="unchanged",
                detail=f"super_admin '{username}' already exists",
            )
        raise

    return SeedHookResult(
        name="bootstrap_super_admin",
        status="applied",
        detail=f"created super_admin '{username}'",
    )


def _seed_topic_tags(session: Session, settings: Settings) -> SeedHookResult:
    status, detail = seed_topic_tags(session, settings)
    return SeedHookResult(
        name="topic_tags",
        status="applied" if status == "applied" else "unchanged",
        detail=detail,
    )


_SEED_HOOKS: list[SeedHook] = [
    SeedHook(name="alembic_baseline_check", run=_verify_alembic_baseline),
    SeedHook(name="bootstrap_super_admin", run=_seed_bootstrap_super_admin),
    SeedHook(name="topic_tags", run=_seed_topic_tags),
]


def register_seed_hook(hook: SeedHook) -> None:
    for idx, existing in enumerate(_SEED_HOOKS):
        if existing.name == hook.name:
            _SEED_HOOKS[idx] = hook
            return
    _SEED_HOOKS.append(hook)


def get_seed_hooks() -> tuple[SeedHook, ...]:
    return tuple(_SEED_HOOKS)


def run_seed(
    engine: Engine,
    settings: Settings,
    hooks: Sequence[SeedHook] | None = None,
) -> list[SeedHookResult]:
    if not inspect(engine).has_table("alembic_version"):
        raise RuntimeError(
            "alembic_version table not found; run 'alembic upgrade head' before seeding"
        )

    selected_hooks = list(hooks) if hooks is not None else list(get_seed_hooks())
    session_factory = create_session_factory(engine)
    results: list[SeedHookResult] = []

    for hook in selected_hooks:
        with session_factory() as session:
            with session.begin():
                result = hook.run(session, settings)
        results.append(result)
        logger.info(
            "seed hook completed",
            extra={
                "seed_hook": result.name,
                "seed_status": result.status,
                "detail": result.detail,
            },
        )

    return results


def _non_negative_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected integer, got {raw!r}") from exc
    if value < 0:
        raise argparse.ArgumentTypeError("value must be >= 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("seed", help="Idempotently seed baseline platform data")
    reconcile_parser = subparsers.add_parser(
        "reconcile-after-restore",
        help="Idempotently reconcile stale non-terminal submissions and in-progress jobs after DR restore",
    )
    reconcile_parser.add_argument(
        "--stale-minutes",
        type=_non_negative_int,
        default=5,
        help="Minimum age in minutes before a non-terminal submission or running job is reconciled (default: 5)",
    )
    reconcile_parser.add_argument(
        "--mode",
        choices=("mark_se", "requeue"),
        default="mark_se",
        help="Resolution mode for stale non-terminal submissions: mark_se (default) or requeue",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(
        service_name="api-cli",
        level=settings.api_log_level,
        secrets=settings.secret_values(),
    )

    if args.command == "seed":
        engine = create_db_engine(settings)
        try:
            results = run_seed(engine, settings)
            logger.info(
                "seed command completed",
                extra={
                    "hooks_total": len(results),
                    "hooks_applied": sum(1 for r in results if r.status == "applied"),
                    "hooks_unchanged": sum(1 for r in results if r.status == "unchanged"),
                },
            )
            return 0
        finally:
            engine.dispose()

    if args.command == "reconcile-after-restore":
        engine = create_db_engine(settings)
        redis_clients = create_redis_clients(settings) if args.mode == "requeue" else None
        try:
            report = reconcile_after_restore(
                engine,
                settings,
                stale_minutes=args.stale_minutes,
                mode=args.mode,
                redis_mq=redis_clients.mq if redis_clients is not None else None,
                redis_cache=redis_clients.cache if redis_clients is not None else None,
            )
            logger.info(
                "reconcile-after-restore completed",
                extra=report.to_dict(),
            )
            return 0
        finally:
            if redis_clients is not None:
                redis_clients.close()
            engine.dispose()

    parser.error(f"unsupported command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
