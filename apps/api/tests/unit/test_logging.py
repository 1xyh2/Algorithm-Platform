from __future__ import annotations

import datetime as dt
import io
import json
import logging
import logging.config

from sqlalchemy.exc import OperationalError, StatementError

from app.core.logging import (
    REDACTED,
    JsonLogFormatter,
    Redactor,
    build_uvicorn_log_config,
    configure_logging,
)


def test_redactor_strips_secrets_keys_and_inline_patterns() -> None:
    secret_pw = "super-secret-mysql-pw-123"
    secret_tok = "tok-987654321"
    redactor = Redactor([secret_pw, secret_tok])

    raw_msg = (
        f"connect mysql+pymysql://algo_app:{secret_pw}@mysql:3306/db "
        f"Authorization Bearer {secret_tok} Cookie: sid=abc123 password=inline_pw"
    )
    redacted_msg = redactor.redact_text(raw_msg)
    assert secret_pw not in redacted_msg
    assert secret_tok not in redacted_msg
    assert "sid=abc123" not in redacted_msg
    assert "inline_pw" not in redacted_msg
    assert REDACTED in redacted_msg

    structured = redactor.redact_value(
        {
            "username": "alice",
            "password": "plain-password",
            "source_code": "int main() { return 0; }",
            "headers": {
                "Authorization": "Bearer abc",
                "Set-Cookie": "session=xyz",
                "x-request-id": "req-1",
            },
            "items": [{"api_key": "k1", "note": f"leaked {secret_pw}"}],
        }
    )
    assert structured["username"] == "alice"
    assert structured["password"] == REDACTED
    assert structured["source_code"] == REDACTED
    assert structured["headers"]["Authorization"] == REDACTED
    assert structured["headers"]["Set-Cookie"] == REDACTED
    assert structured["headers"]["x-request-id"] == "req-1"
    assert structured["items"][0]["api_key"] == REDACTED
    assert secret_pw not in structured["items"][0]["note"]


def test_json_formatter_emits_single_line_json_and_redacts_tracebacks() -> None:
    secret = "canary-secret-999"
    stream = io.StringIO()
    configure_logging(service_name="api", level="info", secrets=[secret], stream=stream)
    logger = logging.getLogger("test.logging")

    try:
        raise RuntimeError(f"boom with {secret}\nsecond line")
    except RuntimeError:
        logger.exception(
            f"request failed for {secret}\nwith newline",
            extra={"source_code": "print('secret code')", "cookie": "sid=123", "request_id": "r1"},
        )

    output = stream.getvalue()
    lines = [line for line in output.splitlines() if line.strip()]
    assert len(lines) == 1
    assert secret not in output
    assert "print('secret code')" not in output
    assert "sid=123" not in output

    entry = json.loads(lines[0])
    assert entry["service"] == "api"
    assert entry["level"] == "error"
    assert entry["request_id"] == "r1"
    assert entry["source_code"] == REDACTED
    assert entry["cookie"] == REDACTED
    assert "exception" in entry
    assert secret not in entry["exception"]
    dt.datetime.fromisoformat(entry["ts"].replace("Z", "+00:00"))


def test_uvicorn_log_config_formats_json() -> None:
    secret = "uvicorn-secret-value"
    cfg = build_uvicorn_log_config(service_name="api", level="warning", secrets=[secret])
    logging.config.dictConfig(cfg)
    uvicorn_logger = logging.getLogger("uvicorn.error")
    assert uvicorn_logger.level == logging.WARNING
    assert len(uvicorn_logger.handlers) == 1
    assert isinstance(uvicorn_logger.handlers[0].formatter, JsonLogFormatter)


def test_json_formatter_strips_sqlalchemy_bound_parameters_across_chains_and_messages() -> None:
    sentinel = "SYNTHETIC_SECRET_CODE_12345"
    cpp_payload = f"int a[10];\n// {sentinel}\nint main() {{ return a[0]; }}"
    sql = "INSERT INTO submission_details (submission_id, source_code) VALUES (%(submission_id)s, %(source_code)s)"

    op_err = OperationalError(
        sql,
        {"submission_id": 7, "source_code": cpp_payload},
        Exception("MySQL packet too large"),
    )
    stmt_err = StatementError(
        "statement failed",
        sql,
        {"source_code": sentinel},
        Exception("bind error"),
    )

    stream = io.StringIO()
    configure_logging(service_name="api", level="info", secrets=[], stream=stream)
    logger = logging.getLogger("test.logging.sqlalchemy")

    try:
        raise op_err
    except OperationalError:
        logger.exception("direct operational error")

    try:
        try:
            raise op_err
        except OperationalError as cause:
            raise RuntimeError("outer cause wrapper") from cause
    except RuntimeError:
        logger.exception("chained cause error")

    try:
        try:
            raise stmt_err
        except StatementError:
            raise RuntimeError("implicit context wrapper")
    except RuntimeError:
        logger.exception("chained context error")

    logger.error("formatted via arg: %s", op_err, extra={"cause": stmt_err})
    logger.error(f"pre-stringified: {op_err}")
    logger.error(f"pre-stringified statement: {stmt_err}")

    raw_output = stream.getvalue()
    assert sentinel not in raw_output
    assert "[parameters: {" not in raw_output

    lines = [json.loads(line) for line in raw_output.splitlines() if line.strip()]
    assert len(lines) == 6
    assert "INSERT INTO submission_details" in lines[0]["exception"]
    assert "MySQL packet too large" in lines[0]["exception"]
    assert "outer cause wrapper" in lines[1]["exception"]
    assert "implicit context wrapper" in lines[2]["exception"]
    assert REDACTED in lines[4]["msg"]
    assert REDACTED in lines[5]["msg"]
