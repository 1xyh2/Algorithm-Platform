from __future__ import annotations

LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
LLM_TIMEOUT = "LLM_TIMEOUT"
LLM_HTTP_ERROR = "LLM_HTTP_ERROR"
LLM_INVALID_RESPONSE = "LLM_INVALID_RESPONSE"


class LlmGatewayError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
