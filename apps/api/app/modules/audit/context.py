from __future__ import annotations

import ipaddress
import re
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Mapping

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

_MAX_IP_LEN = 64
_MAX_UA_LEN = 255
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class AuditRequestContext:
    ip_address: str | None = None
    user_agent: str | None = None


_AUDIT_REQUEST_CONTEXT: ContextVar[AuditRequestContext] = ContextVar(
    "audit_request_context",
    default=AuditRequestContext(),
)


def get_audit_request_context() -> AuditRequestContext:
    return _AUDIT_REQUEST_CONTEXT.get()


def set_audit_request_context(ctx: AuditRequestContext) -> Token[AuditRequestContext]:
    return _AUDIT_REQUEST_CONTEXT.set(ctx)


def reset_audit_request_context(token: Token[AuditRequestContext]) -> None:
    _AUDIT_REQUEST_CONTEXT.reset(token)


def _sanitize_header_text(raw: str | None, *, max_len: int) -> str | None:
    if raw is None:
        return None
    cleaned = _CONTROL_CHARS_RE.sub("", raw).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _parse_trusted_networks(raw_allow: str) -> tuple[bool, tuple[IpNetwork, ...]]:
    networks: list[IpNetwork] = []
    for part in raw_allow.split(","):
        token = part.strip()
        if not token:
            continue
        if token == "*":
            return True, ()
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            continue
    return False, tuple(networks)


def _parse_valid_ip(raw: str | None) -> str | None:
    cleaned = _sanitize_header_text(raw, max_len=_MAX_IP_LEN)
    if not cleaned:
        return None
    candidate = cleaned
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1 : candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(candidate))[:_MAX_IP_LEN]
    except ValueError:
        return None


def _is_trusted_peer(peer_ip: str | None, allow_all: bool, networks: tuple[IpNetwork, ...]) -> bool:
    if allow_all:
        return True
    if not peer_ip:
        return False
    try:
        addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def extract_client_ip(
    peer_host: str | None,
    headers: Mapping[str, str],
    *,
    forwarded_allow_ips: str = "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
) -> str | None:
    allow_all, networks = _parse_trusted_networks(forwarded_allow_ips)
    peer_ip = _parse_valid_ip(peer_host)
    if _is_trusted_peer(peer_ip, allow_all, networks):
        xff = headers.get("x-forwarded-for")
        if xff:
            parts = [part.strip() for part in xff.split(",") if part.strip()]
            fallback_trusted: str | None = None
            for raw_hop in reversed(parts):
                hop_ip = _parse_valid_ip(raw_hop)
                if hop_ip is None:
                    break
                if allow_all:
                    return hop_ip
                if not _is_trusted_peer(hop_ip, False, networks):
                    return hop_ip
                fallback_trusted = hop_ip
            if fallback_trusted is not None:
                return fallback_trusted
        x_real_ip = _parse_valid_ip(headers.get("x-real-ip"))
        if x_real_ip is not None:
            return x_real_ip
    return peer_ip


def extract_user_agent(headers: Mapping[str, str]) -> str | None:
    return _sanitize_header_text(headers.get("user-agent"), max_len=_MAX_UA_LEN)


class AuditContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        app = scope.get("app")
        state = getattr(app, "state", None)
        settings = getattr(state, "settings", None)
        forwarded_allow_ips = (
            settings.forwarded_allow_ips
            if settings is not None and hasattr(settings, "forwarded_allow_ips")
            else "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
        )

        headers = Headers(scope=scope)
        client = scope.get("client")
        peer_host = str(client[0]) if isinstance(client, (tuple, list)) and client else None

        ctx = AuditRequestContext(
            ip_address=extract_client_ip(
                peer_host,
                headers,
                forwarded_allow_ips=forwarded_allow_ips,
            ),
            user_agent=extract_user_agent(headers),
        )
        token = set_audit_request_context(ctx)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_audit_request_context(token)
