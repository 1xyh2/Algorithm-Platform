from __future__ import annotations

import csv
import datetime as dt
import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.org_user import Organization, User
from app.modules.audit.schemas import AuditLogItemResponse, AuditLogListResponse
from app.modules.orgs.receipts import escape_csv_cell

CSV_COLUMNS = (
    "id",
    "created_at",
    "actor_user_id",
    "actor_username",
    "actor_role",
    "acting_org_id",
    "acting_org_slug",
    "action",
    "target_type",
    "target_id",
    "ip_address",
    "user_agent",
    "summary_json",
)


@dataclass(frozen=True)
class AuditLogFilters:
    acting_org_id: int | None = None
    actor_user_id: int | None = None
    action: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    from_ts: dt.datetime | None = None
    to_ts: dt.datetime | None = None


def _normalize_utc_naive(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(dt.timezone.utc).replace(tzinfo=None)


def _build_filter_clauses(filters: AuditLogFilters) -> list[Any]:
    clauses: list[Any] = []
    if filters.acting_org_id is not None:
        clauses.append(AuditLog.acting_org_id == filters.acting_org_id)
    if filters.actor_user_id is not None:
        clauses.append(AuditLog.actor_user_id == filters.actor_user_id)
    if filters.action is not None and filters.action.strip():
        clauses.append(AuditLog.action == filters.action.strip())
    if filters.target_type is not None and filters.target_type.strip():
        clauses.append(AuditLog.target_type == filters.target_type.strip())
    if filters.target_id is not None and filters.target_id.strip():
        clauses.append(AuditLog.target_id == filters.target_id.strip())
    from_utc = _normalize_utc_naive(filters.from_ts)
    if from_utc is not None:
        clauses.append(AuditLog.created_at >= from_utc)
    to_utc = _normalize_utc_naive(filters.to_ts)
    if to_utc is not None:
        clauses.append(AuditLog.created_at <= to_utc)
    return clauses


def query_audit_logs(
    db: Session,
    *,
    filters: AuditLogFilters,
    page: int = 1,
    page_size: int = 20,
) -> AuditLogListResponse:
    clauses = _build_filter_clauses(filters)
    total = int(
        db.execute(select(func.count(AuditLog.id)).where(*clauses)).scalar_one()
    )

    offset = (page - 1) * page_size
    rows = db.execute(
        select(
            AuditLog,
            User.username,
            User.display_name,
            Organization.name,
            Organization.slug,
        )
        .join(User, User.id == AuditLog.actor_user_id)
        .outerjoin(Organization, Organization.id == AuditLog.acting_org_id)
        .where(*clauses)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(page_size)
    ).all()

    items = [
        AuditLogItemResponse(
            id=row.id,
            actor_user_id=row.actor_user_id,
            actor_username=actor_username,
            actor_display_name=actor_display_name,
            actor_role=row.actor_role,
            acting_org_id=row.acting_org_id,
            acting_org_name=org_name,
            acting_org_slug=org_slug,
            action=row.action,
            target_type=row.target_type,
            target_id=row.target_id,
            summary_json=dict(row.summary_json) if isinstance(row.summary_json, dict) else {},
            ip_address=row.ip_address,
            user_agent=row.user_agent,
            created_at=row.created_at,
        )
        for row, actor_username, actor_display_name, org_name, org_slug in rows
    ]

    return AuditLogListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


def render_audit_logs_csv_chunks(
    db: Session,
    *,
    filters: AuditLogFilters,
    limit: int = 10000,
    batch_size: int = 500,
) -> Iterator[bytes]:
    clauses = _build_filter_clauses(filters)

    header_buf = io.StringIO()
    csv.writer(header_buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL).writerow(CSV_COLUMNS)
    yield header_buf.getvalue().encode("utf-8")

    emitted = 0
    offset = 0
    while emitted < limit:
        fetch_size = min(batch_size, limit - emitted)
        rows = db.execute(
            select(
                AuditLog,
                User.username,
                Organization.slug,
            )
            .join(User, User.id == AuditLog.actor_user_id)
            .outerjoin(Organization, Organization.id == AuditLog.acting_org_id)
            .where(*clauses)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(fetch_size)
        ).all()
        if not rows:
            break

        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
        for row, actor_username, org_slug in rows:
            summary_str = json.dumps(
                row.summary_json if isinstance(row.summary_json, dict) else {},
                separators=(",", ":"),
                ensure_ascii=False,
                sort_keys=True,
            )
            writer.writerow(
                [
                    str(row.id),
                    row.created_at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
                    str(row.actor_user_id),
                    escape_csv_cell(actor_username),
                    escape_csv_cell(row.actor_role),
                    str(row.acting_org_id) if row.acting_org_id is not None else "",
                    escape_csv_cell(org_slug),
                    escape_csv_cell(row.action),
                    escape_csv_cell(row.target_type),
                    escape_csv_cell(row.target_id),
                    escape_csv_cell(row.ip_address),
                    escape_csv_cell(row.user_agent),
                    escape_csv_cell(summary_str),
                ]
            )
        yield buf.getvalue().encode("utf-8")

        emitted += len(rows)
        offset += len(rows)
        if len(rows) < fetch_size:
            break
