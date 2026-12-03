from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

audit_logger = logging.getLogger("app.audit")


@dataclass(frozen=True)
class AuditEvent:
    event_type: str
    actor_user_id: int
    actor_username: str
    actor_role: str
    target_org_id: int | None
    resource_type: str | None = None
    resource_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AuditRecorder(Protocol):
    def record(self, event: AuditEvent) -> None: ...


class StructuredLogAuditRecorder:
    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or audit_logger

    def record(self, event: AuditEvent) -> None:
        self._logger.info(
            "audit_event",
            extra={
                "audit": True,
                "event_type": event.event_type,
                "actor_user_id": event.actor_user_id,
                "actor_username": event.actor_username,
                "actor_role": event.actor_role,
                "target_org_id": event.target_org_id,
                "resource_type": event.resource_type,
                "resource_id": event.resource_id,
                "metadata": event.metadata,
            },
        )
