"""Loopback request guards shared by HTTP and WebSocket entry points."""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

DEFAULT_ALLOWED_ORIGINS = frozenset({
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://[::1]:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "http://[::1]:4173",
    "http://tauri.localhost",
    "https://tauri.localhost",
})

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
    "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
}


def is_loopback_host(host: str) -> bool:
    hostname = (host or "").strip().lower().rstrip(".")
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def validate_bind(host: str, api_token: str, allowed_hosts: set[str] | frozenset[str]) -> None:
    """Fail closed before a server exposes a non-loopback listener."""
    if is_loopback_host(host):
        return
    if len(api_token) < 32:
        raise ValueError("Non-loopback hosting requires ULTRON_API_TOKEN with at least 32 characters.")
    if not allowed_hosts:
        raise ValueError("Non-loopback hosting requires an explicit ULTRON_ALLOWED_HOSTS allowlist.")


def _host_name(value: str) -> str:
    value = (value or "").strip()
    if not value or any(char in value for char in "/\\@"):
        return ""
    try:
        parsed = urlparse(f"//{value}")
        _ = parsed.port
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if not hostname or len(hostname) > 253:
            return ""
        try:
            ipaddress.ip_address(hostname)
            return hostname
        except ValueError:
            pass
        labels = hostname.split(".")
        if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
            return ""
        return hostname
    except ValueError:
        return ""


def host_allowed(host: str, additional_hosts: set[str] | frozenset[str] = frozenset()) -> bool:
    hostname = _host_name(host)
    if not hostname:
        return False
    if is_loopback_host(hostname):
        return True
    allowed = {_host_name(item) for item in additional_hosts}
    return hostname in allowed


def _origin_key(value: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlparse((value or "").strip())
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return parsed.scheme, parsed.hostname.lower().rstrip("."), port
    except ValueError:
        return None


def configured_origins(values: set[str] | frozenset[str] | list[str] | tuple[str, ...]) -> frozenset[tuple[str, str, int]]:
    keys = {_origin_key(value) for value in values}
    if None in keys:
        raise ValueError("ULTRON_CORS_ORIGINS contains an invalid HTTP(S) origin.")
    return frozenset(key for key in keys if key is not None)


def origin_allowed(
    origin: str,
    host: str,
    additional_origins: frozenset[tuple[str, str, int]] = frozenset(),
    additional_hosts: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """Allow configured browser origins or a same-origin allowed-host request."""
    if not origin:
        return True  # Non-browser local clients do not send Origin.
    key = _origin_key(origin)
    if key is None or not host_allowed(host, additional_hosts):
        return False
    if key in (configured_origins(DEFAULT_ALLOWED_ORIGINS) | additional_origins):
        return True
    request_host = _host_name(host)
    try:
        request_port = urlparse(f"//{host}").port or (443 if key[0] == "https" else 80)
    except ValueError:
        return False
    return key[1] == request_host and key[2] == request_port


def bearer_token(authorization: str) -> str:
    scheme, separator, token = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer":
        return ""
    return token.strip()
