from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import Redactor
from app.models.audit import AuditLog
from app.models.org_user import utc_now
from app.modules.audit.context import get_audit_request_context
from app.modules.auth.audit import AuditEvent, AuditRecorder, StructuredLogAuditRecorder

logger = logging.getLogger(__name__)


def _sanitize_summary_json(metadata: dict[str, Any], redactor: Redactor) -> dict[str, Any]:
    redacted = redactor.redact_value(dict(metadata or {}))
    serialized = json.dumps(redacted, default=str, ensure_ascii=False)
    parsed = json.loads(serialized)
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def build_audit_log_row(event: AuditEvent, *, redactor: Redactor | None = None) -> AuditLog:
    req_ctx = get_audit_request_context()
    summary = _sanitize_summary_json(event.metadata, redactor or Redactor())
    return AuditLog(
        actor_user_id=event.actor_user_id,
        actor_role=event.actor_role[:32],
        acting_org_id=event.target_org_id,
        action=event.event_type[:64],
        target_type=event.resource_type[:64] if event.resource_type else None,
        target_id=str(event.resource_id)[:128] if event.resource_id is not None else None,
        summary_json=summary,
        ip_address=req_ctx.ip_address[:64] if req_ctx.ip_address else None,
        user_agent=req_ctx.user_agent[:255] if req_ctx.user_agent else None,
        created_at=utc_now(),
    )


def stage_audit_event(
    db: Session,
    event: AuditEvent,
    *,
    audit_recorder: AuditRecorder | None = None,
) -> AuditLog:
    redactor = getattr(audit_recorder, "redactor", None)
    row = build_audit_log_row(event, redactor=redactor if isinstance(redactor, Redactor) else None)
    db.add(row)
    return row


def emit_post_commit_audit(audit_recorder: AuditRecorder, event: AuditEvent) -> None:
    if isinstance(audit_recorder, DatabaseAuditRecorder):
        audit_recorder.emit_structured(event)
    else:
        audit_recorder.record(event)


class DatabaseAuditRecorder:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        structured_recorder: AuditRecorder | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._structured = structured_recorder or StructuredLogAuditRecorder()
        self.redactor = redactor or Redactor()

    def emit_structured(self, event: AuditEvent) -> None:
        self._structured.record(event)

    def record(self, event: AuditEvent) -> None:
        row = build_audit_log_row(event, redactor=self.redactor)
        try:
            with self._session_factory() as db:
                db.add(row)
                db.commit()
        except (OperationalError, ProgrammingError) as exc:
            msg = str(exc).lower()
            if "1146" in msg or "no such table" in msg:
                logger.warning(
                    "audit_logs table unavailable; emitted structured log only",
                    extra={"event_type": event.event_type},
                )
            else:
                logger.exception(
                    "failed to persist audit_logs entry",
                    extra={"event_type": event.event_type, "actor_user_id": event.actor_user_id},
                )
                raise
        finally:
            self._structured.record(event)
