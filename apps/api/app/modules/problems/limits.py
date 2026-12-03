from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

SUPPORTED_LANGUAGES: tuple[str, ...] = ("cpp17", "cpp20", "go", "java21", "python3")

DEFAULT_LANGUAGE_MULTIPLIERS: dict[str, tuple[float, float]] = {
    "cpp17": (1.0, 1.0),
    "cpp20": (1.0, 1.0),
    "go": (1.5, 1.0),
    "java21": (2.0, 1.5),
    "python3": (3.0, 1.5),
}


@dataclass(frozen=True)
class EffectiveLimit:
    language: str
    time_limit_ms: int
    memory_limit_kb: int


def compute_effective_limits(
    *,
    time_limit_ms: int,
    memory_limit_kb: int,
    language: str,
    strict_limits: bool = False,
    language_limit_overrides: Mapping[str, Any] | None = None,
) -> EffectiveLimit:
    lang = language.strip().lower()
    if lang not in DEFAULT_LANGUAGE_MULTIPLIERS:
        raise ValueError(f"Unsupported language: {language!r}")
    if time_limit_ms <= 0 or memory_limit_kb <= 0:
        raise ValueError("Baseline limits must be positive integers")

    if strict_limits:
        return EffectiveLimit(
            language=lang,
            time_limit_ms=time_limit_ms,
            memory_limit_kb=memory_limit_kb,
        )

    time_mult, mem_mult = DEFAULT_LANGUAGE_MULTIPLIERS[lang]
    resolved_time = max(1, int(round(time_limit_ms * time_mult)))
    resolved_mem = max(1, int(round(memory_limit_kb * mem_mult)))

    if language_limit_overrides and lang in language_limit_overrides:
        override = language_limit_overrides[lang]
        if isinstance(override, Mapping):
            raw_time = override.get("time_limit_ms")
            raw_mem = override.get("memory_limit_kb")
            if raw_time is not None:
                if isinstance(raw_time, bool):
                    raise ValueError("Override time_limit_ms must be an integer")
                parsed_time = int(raw_time)
                if parsed_time <= 0:
                    raise ValueError("Override time_limit_ms must be positive")
                resolved_time = parsed_time
            if raw_mem is not None:
                if isinstance(raw_mem, bool):
                    raise ValueError("Override memory_limit_kb must be an integer")
                parsed_mem = int(raw_mem)
                if parsed_mem <= 0:
                    raise ValueError("Override memory_limit_kb must be positive")
                resolved_mem = parsed_mem

    return EffectiveLimit(
        language=lang,
        time_limit_ms=resolved_time,
        memory_limit_kb=resolved_mem,
    )


def compute_all_effective_limits(
    *,
    time_limit_ms: int,
    memory_limit_kb: int,
    strict_limits: bool = False,
    language_limit_overrides: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for lang in SUPPORTED_LANGUAGES:
        eff = compute_effective_limits(
            time_limit_ms=time_limit_ms,
            memory_limit_kb=memory_limit_kb,
            language=lang,
            strict_limits=strict_limits,
            language_limit_overrides=language_limit_overrides,
        )
        out[lang] = {
            "time_limit_ms": eff.time_limit_ms,
            "memory_limit_kb": eff.memory_limit_kb,
        }
    return out
