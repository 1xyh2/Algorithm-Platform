from __future__ import annotations

import hashlib
import hmac
import re
import secrets

IMPORT_TOKEN_MAGIC_PREFIX = "alg_imp_"
IMPORT_TOKEN_RANDOM_BYTES = 32
IMPORT_TOKEN_PREFIX_LEN = 16
IMPORT_TOKEN_SCOPE = "problems:import"

_IMPORT_TOKEN_RE = re.compile(r"^alg_imp_[A-Za-z0-9_-]{32,200}$")


def generate_import_token() -> tuple[str, str]:
    plaintext = f"{IMPORT_TOKEN_MAGIC_PREFIX}{secrets.token_urlsafe(IMPORT_TOKEN_RANDOM_BYTES)}"
    prefix = plaintext[:IMPORT_TOKEN_PREFIX_LEN]
    return plaintext, prefix


def is_well_formed_import_token(raw_token: str) -> bool:
    return bool(_IMPORT_TOKEN_RE.match(raw_token))


def hash_import_token(plaintext_token: str, secret_salt: str) -> str:
    return hmac.new(
        secret_salt.encode("utf-8"),
        plaintext_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def constant_time_hash_equals(left_hex: str, right_hex: str) -> bool:
    return hmac.compare_digest(left_hex.lower(), right_hex.lower())
