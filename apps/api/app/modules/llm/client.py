from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.modules.llm.errors import (
    LLM_HTTP_ERROR,
    LLM_INVALID_RESPONSE,
    LLM_NOT_CONFIGURED,
    LLM_TIMEOUT,
    LlmGatewayError,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_BASE_RETRY_DELAY_SECONDS = 0.5
_MAX_RETRY_DELAY_SECONDS = 4.0


@dataclass(frozen=True)
class LlmMessage:
    role: Literal["system", "user", "assistant"]
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class LlmCompletionResult:
    content: str
    model: str
    finish_reason: str | None = None
    usage: Mapping[str, int] | None = None


def _build_completions_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _safe_endpoint_host(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc or parsed.path or "unknown"


def _parse_completion_response(raw: Any, *, fallback_model: str) -> LlmCompletionResult:
    if not isinstance(raw, Mapping):
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM response body must be a JSON object")

    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM response missing non-empty choices")

    first = choices[0]
    if not isinstance(first, Mapping):
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM response choices[0] must be an object")

    message = first.get("message")
    if not isinstance(message, Mapping):
        raise LlmGatewayError(LLM_INVALID_RESPONSE, "LLM response missing choices[0].message")

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise LlmGatewayError(
            LLM_INVALID_RESPONSE,
            "LLM response choices[0].message.content must be a non-empty string",
        )

    raw_model = raw.get("model")
    model_name = (
        raw_model.strip()
        if isinstance(raw_model, str) and raw_model.strip()
        else fallback_model
    )
    raw_finish = first.get("finish_reason")
    finish_reason = raw_finish.strip() if isinstance(raw_finish, str) and raw_finish.strip() else None

    usage: dict[str, int] | None = None
    raw_usage = raw.get("usage")
    if isinstance(raw_usage, Mapping):
        parsed_usage: dict[str, int] = {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            val = raw_usage.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                parsed_usage[key] = val
        if parsed_usage:
            usage = parsed_usage

    return LlmCompletionResult(
        content=content,
        model=model_name,
        finish_reason=finish_reason,
        usage=usage,
    )


def _build_request_body(
    *,
    model: str,
    messages: Sequence[LlmMessage],
    temperature: float,
    max_tokens: int | None,
    response_format: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if not messages:
        raise ValueError("messages must be non-empty")
    body: dict[str, Any] = {
        "model": model,
        "messages": [msg.to_dict() for msg in messages],
        "temperature": temperature,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if response_format is not None:
        body["response_format"] = dict(response_format)
    return body


def _retry_delay_seconds(attempt: int) -> float:
    return min(_MAX_RETRY_DELAY_SECONDS, _BASE_RETRY_DELAY_SECONDS * (2**attempt))


class OpenAICompatibleLlmClient:
    def __init__(
        self,
        *,
        base_url: str | None,
        api_key: str | None,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        sync_transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = (base_url or "").strip()
        self._api_key = (api_key or "").strip()
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, int(max_retries))
        self._sync_transport = sync_transport
        self._async_transport = async_transport

    @classmethod
    def from_settings(cls, settings: Settings) -> OpenAICompatibleLlmClient:
        raw_key = (
            settings.llm_api_key.get_secret_value()
            if settings.llm_api_key is not None
            else None
        )
        return cls(
            base_url=settings.llm_base_url,
            api_key=raw_key,
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )

    @property
    def is_configured(self) -> bool:
        return bool(self._base_url and self._api_key)

    def _require_endpoint_and_headers(self) -> tuple[str, dict[str, str]]:
        if not self.is_configured:
            raise LlmGatewayError(
                LLM_NOT_CONFIGURED,
                "LLM gateway is not configured (set LLM_BASE_URL and LLM_API_KEY)",
            )
        url = _build_completions_url(self._base_url)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        return url, headers

    def chat_completion(
        self,
        *,
        model: str,
        messages: Sequence[LlmMessage],
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: Mapping[str, Any] | None = None,
        stop_event: threading.Event | None = None,
    ) -> LlmCompletionResult:
        url, headers = self._require_endpoint_and_headers()
        host = _safe_endpoint_host(url)
        payload = _build_request_body(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        timeout = httpx.Timeout(self._timeout_seconds)

        last_error: LlmGatewayError | None = None
        with httpx.Client(timeout=timeout, transport=self._sync_transport) as client:
            for attempt in range(self._max_retries + 1):
                if stop_event is not None and stop_event.is_set():
                    raise LlmGatewayError(LLM_TIMEOUT, "LLM request cancelled during shutdown")
                started = time.monotonic()
                try:
                    response = client.post(url, headers=headers, json=payload)
                except httpx.TimeoutException as exc:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    logger.warning(
                        "llm chat completion timed out",
                        extra={
                            "llm_host": host,
                            "model": model,
                            "attempt": attempt + 1,
                            "latency_ms": elapsed_ms,
                        },
                    )
                    last_error = LlmGatewayError(
                        LLM_TIMEOUT,
                        f"LLM request timed out after {self._timeout_seconds:.1f}s",
                        retryable=True,
                    )
                except httpx.HTTPError as exc:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    logger.warning(
                        "llm transport error",
                        extra={
                            "llm_host": host,
                            "model": model,
                            "attempt": attempt + 1,
                            "latency_ms": elapsed_ms,
                            "error_type": type(exc).__name__,
                        },
                    )
                    last_error = LlmGatewayError(
                        LLM_HTTP_ERROR,
                        f"LLM transport error ({type(exc).__name__})",
                        retryable=True,
                    )
                else:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    if response.status_code in _RETRYABLE_STATUS_CODES:
                        logger.warning(
                            "llm transient http status",
                            extra={
                                "llm_host": host,
                                "model": model,
                                "status_code": response.status_code,
                                "attempt": attempt + 1,
                                "latency_ms": elapsed_ms,
                            },
                        )
                        last_error = LlmGatewayError(
                            LLM_HTTP_ERROR,
                            f"LLM endpoint returned HTTP {response.status_code}",
                            status_code=response.status_code,
                            retryable=True,
                        )
                    elif response.status_code >= 400:
                        logger.warning(
                            "llm non-retryable http status",
                            extra={
                                "llm_host": host,
                                "model": model,
                                "status_code": response.status_code,
                                "attempt": attempt + 1,
                                "latency_ms": elapsed_ms,
                            },
                        )
                        raise LlmGatewayError(
                            LLM_HTTP_ERROR,
                            f"LLM endpoint rejected request with HTTP {response.status_code}",
                            status_code=response.status_code,
                            retryable=False,
                        )
                    else:
                        try:
                            data = response.json()
                        except ValueError as exc:
                            raise LlmGatewayError(
                                LLM_INVALID_RESPONSE,
                                "LLM endpoint returned non-JSON response body",
                            ) from exc
                        result = _parse_completion_response(data, fallback_model=model)
                        logger.info(
                            "llm chat completion succeeded",
                            extra={
                                "llm_host": host,
                                "model": result.model,
                                "attempt": attempt + 1,
                                "latency_ms": elapsed_ms,
                                "finish_reason": result.finish_reason,
                            },
                        )
                        return result

                if attempt < self._max_retries and last_error is not None and last_error.retryable:
                    delay = _retry_delay_seconds(attempt)
                    if stop_event is not None:
                        if stop_event.wait(timeout=delay):
                            raise LlmGatewayError(
                                LLM_TIMEOUT,
                                "LLM request cancelled during retry backoff",
                            )
                    else:
                        time.sleep(delay)

        assert last_error is not None
        raise last_error

    async def achat_completion(
        self,
        *,
        model: str,
        messages: Sequence[LlmMessage],
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: Mapping[str, Any] | None = None,
    ) -> LlmCompletionResult:
        url, headers = self._require_endpoint_and_headers()
        host = _safe_endpoint_host(url)
        payload = _build_request_body(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        timeout = httpx.Timeout(self._timeout_seconds)

        last_error: LlmGatewayError | None = None
        async with httpx.AsyncClient(timeout=timeout, transport=self._async_transport) as client:
            for attempt in range(self._max_retries + 1):
                started = time.monotonic()
                try:
                    response = await client.post(url, headers=headers, json=payload)
                except httpx.TimeoutException:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    logger.warning(
                        "llm async chat completion timed out",
                        extra={
                            "llm_host": host,
                            "model": model,
                            "attempt": attempt + 1,
                            "latency_ms": elapsed_ms,
                        },
                    )
                    last_error = LlmGatewayError(
                        LLM_TIMEOUT,
                        f"LLM request timed out after {self._timeout_seconds:.1f}s",
                        retryable=True,
                    )
                except httpx.HTTPError as exc:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    logger.warning(
                        "llm async transport error",
                        extra={
                            "llm_host": host,
                            "model": model,
                            "attempt": attempt + 1,
                            "latency_ms": elapsed_ms,
                            "error_type": type(exc).__name__,
                        },
                    )
                    last_error = LlmGatewayError(
                        LLM_HTTP_ERROR,
                        f"LLM transport error ({type(exc).__name__})",
                        retryable=True,
                    )
                else:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    if response.status_code in _RETRYABLE_STATUS_CODES:
                        last_error = LlmGatewayError(
                            LLM_HTTP_ERROR,
                            f"LLM endpoint returned HTTP {response.status_code}",
                            status_code=response.status_code,
                            retryable=True,
                        )
                    elif response.status_code >= 400:
                        raise LlmGatewayError(
                            LLM_HTTP_ERROR,
                            f"LLM endpoint rejected request with HTTP {response.status_code}",
                            status_code=response.status_code,
                            retryable=False,
                        )
                    else:
                        try:
                            data = response.json()
                        except ValueError as exc:
                            raise LlmGatewayError(
                                LLM_INVALID_RESPONSE,
                                "LLM endpoint returned non-JSON response body",
                            ) from exc
                        result = _parse_completion_response(data, fallback_model=model)
                        logger.info(
                            "llm async chat completion succeeded",
                            extra={
                                "llm_host": host,
                                "model": result.model,
                                "attempt": attempt + 1,
                                "latency_ms": elapsed_ms,
                                "finish_reason": result.finish_reason,
                            },
                        )
                        return result

                if attempt < self._max_retries and last_error is not None and last_error.retryable:
                    await asyncio.sleep(_retry_delay_seconds(attempt))

        assert last_error is not None
        raise last_error
