from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import cast

from sqlalchemy import inspect as sa_inspect, select, update
from sqlalchemy.orm import Session, selectinload

from app.models.import_token import ImportApiToken
from app.models.org_user import Organization, User, utc_now
from app.modules.auth.errors import ApiError
from app.modules.auth.types import (
    ActingOrg,
    ActorUser,
    AuthContext,
    OrgStatus,
    Role,
    UserStatus,
)
from app.modules.import_tokens.crypto import (
    IMPORT_TOKEN_SCOPE,
    constant_time_hash_equals,
    generate_import_token,
    hash_import_token,
    is_well_formed_import_token,
)
from app.modules.import_tokens.schemas import (
    ImportApiTokenCreatedResponse,
    ImportApiTokenResponse,
    ImportTokenScope,
    ImportTokenStatus,
)
from app.modules.problems.schemas import ProblemVisibility

_ADMIN_DEFAULT_VISIBILITY: ProblemVisibility = "platform_public"
_ADMIN_ALLOWED_VISIBILITIES: frozenset[ProblemVisibility] = frozenset({"platform_public"})

_ORG_DEFAULT_VISIBILITY: ProblemVisibility = "org_only"
_ORG_ALLOWED_VISIBILITIES: frozenset[ProblemVisibility] = frozenset({"org_only", "private"})

_TOKEN_IMPORT_ALLOWED_VISIBILITIES: dict[tuple[bool, ProblemVisibility], frozenset[ProblemVisibility]] = {
    (True, "platform_public"): frozenset({"platform_public"}),
    (False, "org_only"): frozenset({"org_only", "private"}),
    (False, "private"): frozenset({"private"}),
}


@dataclass(frozen=True)
class ImportTokenAuthContext:
    token: ImportApiToken
    auth_context: AuthContext
    org_id: int | None
    default_visibility: ProblemVisibility


def resolve_token_creation_visibility(
    *,
    org_id: int | None,
    requested: ProblemVisibility | None,
) -> ProblemVisibility:
    if org_id is None:
        chosen = requested or _ADMIN_DEFAULT_VISIBILITY
        if chosen not in _ADMIN_ALLOWED_VISIBILITIES:
            raise ApiError(
                422,
                "INVALID_VISIBILITY",
                "Admin import tokens must use default_visibility='platform_public'; use /api/v1/org/import-tokens for org-scoped tokens",
            )
        return chosen

    chosen = requested or _ORG_DEFAULT_VISIBILITY
    if chosen not in _ORG_ALLOWED_VISIBILITIES:
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            "Organization import tokens may only use 'org_only' or 'private' default_visibility",
        )
    return chosen


def resolve_machine_import_visibility(
    token_ctx: ImportTokenAuthContext,
    requested: str | None,
) -> ProblemVisibility:
    if requested is None:
        return token_ctx.default_visibility
    if requested not in ("platform_public", "org_only", "private"):
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            f"Unsupported visibility: {requested!r}",
        )
    parsed_visibility = cast(ProblemVisibility, requested)

    is_platform_token = token_ctx.org_id is None
    allowed = _TOKEN_IMPORT_ALLOWED_VISIBILITIES.get(
        (is_platform_token, token_ctx.default_visibility),
        frozenset(),
    )
    if parsed_visibility not in allowed:
        if not is_platform_token:
            raise ApiError(
                403,
                "FORBIDDEN",
                f"Import API token scoped to '{token_ctx.default_visibility}' cannot import with visibility '{parsed_visibility}'",
            )
        raise ApiError(
            422,
            "INVALID_VISIBILITY",
            "Platform import tokens can only import with visibility 'platform_public'",
        )
    return parsed_visibility


def compute_token_status(
    token: ImportApiToken,
    *,
    now: dt.datetime | None = None,
) -> ImportTokenStatus:
    if token.revoked_at is not None:
        return "revoked"
    resolved_now = now or utc_now()
    if token.expires_at is not None and token.expires_at <= resolved_now:
        return "expired"
    return "active"


def token_to_response(
    token: ImportApiToken,
    *,
    creator_username: str | None = None,
    now: dt.datetime | None = None,
) -> ImportApiTokenResponse:
    resolved_creator_username = creator_username
    if (
        resolved_creator_username is None
        and "creator" not in sa_inspect(token).unloaded
        and token.creator is not None
    ):
        resolved_creator_username = token.creator.username
    return ImportApiTokenResponse(
        id=token.id,
        org_id=token.org_id,
        created_by=token.created_by,
        created_by_username=resolved_creator_username,
        name=token.name,
        token_prefix=token.token_prefix,
        scope=cast(ImportTokenScope, token.scope),
        default_visibility=cast(ProblemVisibility, token.default_visibility),
        status=compute_token_status(token, now=now),
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
        revoked_by=token.revoked_by,
        created_at=token.created_at,
    )


def token_to_created_response(
    token: ImportApiToken,
    plaintext_token: str,
    *,
    creator_username: str | None = None,
) -> ImportApiTokenCreatedResponse:
    base = token_to_response(token, creator_username=creator_username)
    return ImportApiTokenCreatedResponse(**base.model_dump(), token=plaintext_token)


def create_import_token(
    db: Session,
    *,
    org_id: int | None,
    created_by: int,
    name: str,
    default_visibility: ProblemVisibility | None,
    expires_at: dt.datetime | None,
    secret_salt: str,
) -> tuple[ImportApiToken, str]:
    now = utc_now()
    if expires_at is not None and expires_at <= now:
        raise ApiError(422, "INVALID_EXPIRES_AT", "expires_at must be in the future")

    resolved_visibility = resolve_token_creation_visibility(
        org_id=org_id,
        requested=default_visibility,
    )
    plaintext, prefix = generate_import_token()
    digest = hash_import_token(plaintext, secret_salt)

    record = ImportApiToken(
        org_id=org_id,
        created_by=created_by,
        name=name,
        token_prefix=prefix,
        token_hash=digest,
        scope=IMPORT_TOKEN_SCOPE,
        default_visibility=resolved_visibility,
        expires_at=expires_at,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record, plaintext


def list_import_tokens(
    db: Session,
    *,
    org_id: int | None,
) -> list[ImportApiToken]:
    stmt = (
        select(ImportApiToken)
        .options(selectinload(ImportApiToken.creator))
        .order_by(ImportApiToken.created_at.desc(), ImportApiToken.id.desc())
    )
    if org_id is None:
        stmt = stmt.where(ImportApiToken.org_id.is_(None))
    else:
        stmt = stmt.where(ImportApiToken.org_id == org_id)
    return list(db.execute(stmt).scalars().all())


def revoke_import_token(
    db: Session,
    *,
    token_id: int,
    org_id: int | None,
    revoked_by: int,
) -> tuple[ImportApiToken, bool]:
    stmt = (
        select(ImportApiToken)
        .where(ImportApiToken.id == token_id)
        .options(selectinload(ImportApiToken.creator))
    )
    if org_id is None:
        stmt = stmt.where(ImportApiToken.org_id.is_(None))
    else:
        stmt = stmt.where(ImportApiToken.org_id == org_id)

    token = db.execute(stmt).scalar_one_or_none()
    if token is None:
        raise ApiError(404, "NOT_FOUND", "Import API token not found")

    if token.revoked_at is not None:
        return token, False

    now = utc_now()
    res = db.execute(
        update(ImportApiToken)
        .where(ImportApiToken.id == token.id, ImportApiToken.revoked_at.is_(None))
        .values(revoked_at=now, revoked_by=revoked_by)
    )
    db.commit()
    db.expire(token)
    refreshed = db.execute(
        select(ImportApiToken)
        .where(ImportApiToken.id == token.id)
        .options(selectinload(ImportApiToken.creator))
        .execution_options(populate_existing=True)
    ).scalar_one()
    return refreshed, res.rowcount > 0


def _unauthorized(code: str, detail: str) -> ApiError:
    return ApiError(401, code, detail, headers={"WWW-Authenticate": "Bearer"})


def authenticate_import_token(
    db: Session,
    *,
    raw_token: str,
    secret_salt: str,
) -> ImportTokenAuthContext:
    if not is_well_formed_import_token(raw_token):
        raise _unauthorized("INVALID_IMPORT_TOKEN", "Invalid Import API token")

    candidate_hash = hash_import_token(raw_token, secret_salt)
    token = db.execute(
        select(ImportApiToken).where(ImportApiToken.token_hash == candidate_hash)
    ).scalar_one_or_none()
    if token is None or not constant_time_hash_equals(token.token_hash, candidate_hash):
        raise _unauthorized("INVALID_IMPORT_TOKEN", "Invalid Import API token")

    if token.revoked_at is not None:
        raise _unauthorized("IMPORT_TOKEN_REVOKED", "Import API token has been revoked")

    now = utc_now()
    if token.expires_at is not None and token.expires_at <= now:
        raise _unauthorized("IMPORT_TOKEN_EXPIRED", "Import API token has expired")

    if token.scope != IMPORT_TOKEN_SCOPE:
        raise _unauthorized("INVALID_IMPORT_TOKEN", "Import API token has insufficient scope")

    issuer = db.get(User, token.created_by)
    if issuer is None or issuer.status != UserStatus.ACTIVE.value:
        raise _unauthorized("IMPORT_TOKEN_ISSUER_INACTIVE", "Token issuer account is disabled")

    org: Organization | None = None
    if token.org_id is None:
        if issuer.role != Role.SUPER_ADMIN.value:
            raise _unauthorized("INVALID_IMPORT_TOKEN", "Token issuer lacks required platform role")
    else:
        if issuer.role != Role.SUPER_ADMIN.value and not (
            issuer.role == Role.ORG_ADMIN.value and issuer.org_id == token.org_id
        ):
            raise _unauthorized("INVALID_IMPORT_TOKEN", "Token issuer lacks required organization role")
        org = db.get(Organization, token.org_id)
        if org is None or org.status != OrgStatus.ACTIVE.value:
            raise _unauthorized("ORG_INACTIVE", "Organization is not active")

    updated = db.execute(
        update(ImportApiToken)
        .where(ImportApiToken.id == token.id, ImportApiToken.revoked_at.is_(None))
        .values(last_used_at=now)
    )
    if updated.rowcount != 1:
        db.rollback()
        raise _unauthorized("IMPORT_TOKEN_REVOKED", "Import API token has been revoked")
    db.commit()
    token.last_used_at = now

    acting_org: ActingOrg | None = None
    effective_org_id: int | None = None
    is_acting_org = False
    if org is not None:
        acting_org = ActingOrg(
            id=org.id,
            name=org.name,
            slug=org.slug,
            timezone=org.timezone,
            status=OrgStatus(org.status),
        )
        effective_org_id = org.id
        is_acting_org = issuer.role == Role.SUPER_ADMIN.value

    actor = ActorUser(
        id=issuer.id,
        org_id=issuer.org_id,
        org_name=org.name if org is not None else None,
        username=issuer.username,
        display_name=issuer.display_name,
        role=Role(issuer.role),
        status=UserStatus(issuer.status),
        must_change_password=bool(issuer.must_change_password),
        avatar_url=issuer.avatar_url,
        preferred_language=issuer.preferred_language,
        bio=issuer.bio,
    )
    auth_ctx = AuthContext(
        actor_user=actor,
        effective_org_id=effective_org_id,
        is_acting_org=is_acting_org,
        session_id="",
        acting_org=acting_org,
    )
    return ImportTokenAuthContext(
        token=token,
        auth_context=auth_ctx,
        org_id=token.org_id,
        default_visibility=cast(ProblemVisibility, token.default_visibility),
    )
