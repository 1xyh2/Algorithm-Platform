from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any

from app.modules.homepages.schemas import JudgeEngineStatusResponse, JudgeLanguageSummary

DEFAULT_JUDGE_ENGINE_HTTP_URL = "http://judge-engine:8080"
DEFAULT_PROBE_TIMEOUT_SECONDS = 1.5
MAX_PROBE_RESPONSE_BYTES = 128 * 1024


def _redact_text(text: str, secrets: Sequence[str]) -> str:
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned[:240]


def _http_get_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    timeout_seconds: float,
) -> tuple[int, dict[str, Any] | None]:
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout_seconds) as resp:
            status_code = int(resp.status)
            raw = resp.read(MAX_PROBE_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        with exc:
            status_code = int(exc.code)
            raw = exc.read(MAX_PROBE_RESPONSE_BYTES)
    parsed: dict[str, Any] | None = None
    if raw:
        try:
            loaded = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(loaded, dict):
                parsed = loaded
        except ValueError:
            parsed = None
    return status_code, parsed


def _parse_dependencies(payload: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(payload, dict):
        return {}
    raw_deps = payload.get("dependencies")
    if not isinstance(raw_deps, dict):
        return {}
    result: dict[str, str] = {}
    for key, val in raw_deps.items():
        if isinstance(key, str) and isinstance(val, dict):
            dep_status = val.get("status")
            if isinstance(dep_status, str):
                result[key] = dep_status
    return result


def _parse_languages(payload: dict[str, Any] | None) -> list[JudgeLanguageSummary]:
    if not isinstance(payload, dict):
        return []
    raw_langs = payload.get("languages")
    if not isinstance(raw_langs, list):
        return []
    items: list[JudgeLanguageSummary] = []
    for entry in raw_langs:
        if not isinstance(entry, dict):
            continue
        lang_id = entry.get("id")
        name = entry.get("name")
        compiler = entry.get("compiler")
        source_file = entry.get("source_file")
        runtime = entry.get("runtime")
        if all(isinstance(v, str) and v for v in (lang_id, name, compiler, source_file)):
            items.append(
                JudgeLanguageSummary(
                    id=lang_id,
                    name=name,
                    compiler=compiler,
                    runtime=runtime if isinstance(runtime, str) and runtime else None,
                    source_file=source_file,
                )
            )
    return items


def probe_judge_engine(
    *,
    base_url: str | None = None,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    secrets_to_redact: Sequence[str] = (),
) -> JudgeEngineStatusResponse:
    resolved_base = (
        base_url
        or os.environ.get("JUDGE_ENGINE_HTTP_URL")
        or DEFAULT_JUDGE_ENGINE_HTTP_URL
    ).rstrip("/")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    started = time.monotonic()
    try:
        readyz_code, readyz_body = _http_get_json(
            opener,
            f"{resolved_base}/readyz",
            timeout_seconds,
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return JudgeEngineStatusResponse(
            status="unreachable",
            ready=False,
            readyz_http_status=None,
            latency_ms=elapsed_ms,
            dependencies={},
            languages=[],
            error=_redact_text(str(exc), secrets_to_redact) or "Judge Engine unreachable",
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    dependencies = _parse_dependencies(readyz_body)
    readyz_status = (
        readyz_body.get("status")
        if isinstance(readyz_body, dict) and isinstance(readyz_body.get("status"), str)
        else ("ready" if readyz_code == 200 else "not_ready")
    )
    is_ready = readyz_code == 200 and readyz_status == "ready"

    languages: list[JudgeLanguageSummary] = []
    lang_error: str | None = None
    try:
        lang_code, lang_body = _http_get_json(
            opener,
            f"{resolved_base}/v1/languages",
            timeout_seconds,
        )
        if lang_code == 200:
            languages = _parse_languages(lang_body)
        else:
            lang_error = f"/v1/languages returned HTTP {lang_code}"
    except Exception as exc:
        lang_error = _redact_text(str(exc), secrets_to_redact)

    error_message: str | None = None
    if not is_ready:
        error_message = f"/readyz returned HTTP {readyz_code} ({readyz_status})"
    elif lang_error is not None:
        error_message = lang_error

    return JudgeEngineStatusResponse(
        status="ready" if is_ready else "not_ready",
        ready=is_ready,
        readyz_http_status=readyz_code,
        latency_ms=elapsed_ms,
        dependencies=dependencies,
        languages=languages,
        error=error_message,
    )
