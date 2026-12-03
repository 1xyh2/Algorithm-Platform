from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.logging import configure_logging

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


_SEED_HOOKS: list[SeedHook] = [
    SeedHook(name="alembic_baseline_check", run=_verify_alembic_baseline),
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("seed", help="Idempotently seed baseline platform data")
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

    parser.error(f"unsupported command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
