from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.core.logging import Redactor


@dataclass(frozen=True)
class DependencyStatus:
    status: Literal["ok", "error"]
    latency_ms: int | None = None
    error: str | None = None
    age_ms: int | None = None
    max_age_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": self.status}
        if self.latency_ms is not None:
            payload["latency_ms"] = self.latency_ms
        if self.age_ms is not None:
            payload["age_ms"] = self.age_ms
        if self.max_age_ms is not None:
            payload["max_age_ms"] = self.max_age_ms
        if self.error is not None:
            payload["error"] = self.error
        return payload


@dataclass(frozen=True)
class ReadinessReport:
    status: Literal["ready", "not_ready"]
    dependencies: dict[str, DependencyStatus]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "dependencies": {name: dep.to_dict() for name, dep in self.dependencies.items()},
        }


def run_probe(probe: Callable[[], None], redactor: Redactor) -> DependencyStatus:
    started = time.monotonic()
    try:
        probe()
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        summary = redactor.redact_text(f"{type(exc).__name__}: {exc}")
        return DependencyStatus(status="error", latency_ms=elapsed_ms, error=summary)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return DependencyStatus(status="ok", latency_ms=elapsed_ms)


def evaluate_readiness(
    probes: Mapping[str, Callable[[], None]],
    redactor: Redactor,
    extra_checks: Mapping[str, Callable[[], DependencyStatus]] | None = None,
) -> tuple[int, ReadinessReport]:
    results: dict[str, DependencyStatus] = {}
    ready = True

    for name, probe in probes.items():
        dep = run_probe(probe, redactor)
        results[name] = dep
        if dep.status != "ok":
            ready = False

    if extra_checks:
        for name, check_fn in extra_checks.items():
            try:
                dep = check_fn()
            except Exception as exc:
                dep = DependencyStatus(
                    status="error",
                    error=redactor.redact_text(f"{type(exc).__name__}: {exc}"),
                )
            if dep.error is not None:
                dep = DependencyStatus(
                    status=dep.status,
                    latency_ms=dep.latency_ms,
                    error=redactor.redact_text(dep.error),
                    age_ms=dep.age_ms,
                    max_age_ms=dep.max_age_ms,
                )
            results[name] = dep
            if dep.status != "ok":
                ready = False

    if ready:
        return 200, ReadinessReport(status="ready", dependencies=results)
    return 503, ReadinessReport(status="not_ready", dependencies=results)
