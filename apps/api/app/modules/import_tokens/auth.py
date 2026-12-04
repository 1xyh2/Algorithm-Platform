from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db
from app.modules.auth.errors import ApiError
from app.modules.import_tokens.service import (
    ImportTokenAuthContext,
    authenticate_import_token,
)


def extract_bearer_token(request: Request) -> str:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        raise ApiError(
            401,
            "UNAUTHENTICATED",
            "Authorization Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = auth_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise ApiError(
            401,
            "UNAUTHENTICATED",
            "Invalid Authorization header format; expected 'Bearer <token>'",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1]


def require_import_token_auth(
    request: Request,
    db: Session = Depends(get_db),
) -> ImportTokenAuthContext:
    raw_token = extract_bearer_token(request)
    settings: Settings = request.app.state.settings
    return authenticate_import_token(
        db,
        raw_token=raw_token,
        secret_salt=settings.session_secret_salt.get_secret_value(),
    )
