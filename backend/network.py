"""Outbound HTTP policy and DNS-pinned transports for provider endpoints.

Loopback model servers work without extra permission. Private/LAN addresses
require an explicit per-provider opt-in, public endpoints require HTTPS, and
link-local/metadata, multicast, reserved, and transition-tunneled destinations
are blocked. Redirects and environment proxies are disabled by provider clients.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import urlparse

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend


class NetworkPolicyError(ValueError):
    """A safe, user-facing outbound network policy violation."""


@dataclass(frozen=True)
class OutboundTarget:
    """The only hostname/address set a pinned transport may connect to."""

    hostname: str
    port: int
    addresses: tuple[str, ...]


def _canonical_hostname(value: str) -> str:
    hostname = (value or "").strip().lower().rstrip(".")
    try:
        return hostname.encode("idna").decode("ascii")
    except UnicodeError:
        return hostname


def _ip_address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(value.split("%", 1)[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _address_class(value: str) -> str:
    address = _ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        # Do not infer safety from an embedded or tunneled address. In particular,
        # NAT64 can synthesize a route to an IPv4-only private/metadata service.
        transition_networks = (
            ipaddress.ip_network("64:ff9b::/96"),
            ipaddress.ip_network("64:ff9b:1::/48"),
            ipaddress.ip_network("2001::/32"),  # Teredo
            ipaddress.ip_network("2002::/16"),  # 6to4
        )
        if any(address in network for network in transition_networks):
            return "blocked"
        if address == ipaddress.ip_address("fd00:ec2::254"):
            return "blocked"
    if address.is_loopback:
        return "loopback"
    if address.is_unspecified or address.is_link_local or address.is_multicast or address.is_reserved:
        return "blocked"
    # Python versions differ on special-purpose ranges. Non-global space is
    # private unless a stricter category above already matched.
    if not address.is_global or address.is_private:
        return "private"
    return "public"


def validate_local_only_target(target: OutboundTarget) -> None:
    """Require every pinned address to be loopback or private/LAN, never public."""
    for address in target.addresses:
        if _address_class(address) not in {"loopback", "private"}:
            raise NetworkPolicyError(
                "Local-only provider policy blocks public, metadata, reserved, and tunneled addresses."
            )


def _validate_classification(classification: str, scheme: str, allow_private: bool) -> None:
    if classification == "blocked":
        raise NetworkPolicyError(
            "This destination uses a blocked local, metadata, multicast, reserved, or tunneled address."
        )
    if classification == "private" and not allow_private:
        raise NetworkPolicyError("Private/LAN provider addresses require the explicit private-network option.")
    if scheme == "http" and classification not in {"loopback", "private"}:
        raise NetworkPolicyError("Public provider endpoints must use HTTPS.")
    if scheme == "http" and classification == "private" and not allow_private:
        raise NetworkPolicyError("Unencrypted LAN endpoints require the explicit private-network option.")


def validate_url_syntax(url: str, *, allow_private: bool = False) -> None:
    """Validate URL structure and literal IPs without performing DNS."""
    value = (url or "").strip()
    if any(ord(character) < 32 or ord(character) == 127 or character == "\\" for character in value):
        raise NetworkPolicyError("Provider URL contains ambiguous or control characters.")
    try:
        parsed = urlparse(value)
        # Accessing port catches malformed/out-of-range values.
        parsed.port
    except ValueError as exc:
        raise NetworkPolicyError("Provider URL has an invalid port or structure.") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise NetworkPolicyError("Provider base URL must be a valid HTTP(S) URL.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise NetworkPolicyError("Provider base URL cannot contain credentials, a query, or a fragment.")

    hostname = _canonical_hostname(parsed.hostname)
    if not hostname or "%" in hostname:
        raise NetworkPolicyError("Provider URL has an invalid hostname.")
    try:
        _ip_address(hostname)
        literal = True
    except ValueError:
        literal = False

    if literal:
        _validate_classification(_address_class(hostname), parsed.scheme, allow_private)
        return

    # Cleartext credentials must never be sent to an arbitrary hostname. A
    # localhost name is checked against its resolved addresses before use.
    if parsed.scheme == "http" and hostname != "localhost" and not hostname.endswith(".localhost"):
        raise NetworkPolicyError(
            "Unencrypted HTTP is limited to loopback model servers. Use HTTPS or a loopback IP address."
        )


async def _resolve_addresses(hostname: str, port: int) -> set[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            hostname,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except (socket.gaierror, OSError) as exc:
        raise NetworkPolicyError("The provider hostname could not be resolved safely.") from exc
    return {str(info[4][0]) for info in infos if info and len(info) >= 5}


async def validate_outbound_url(url: str, *, allow_private: bool = False) -> OutboundTarget:
    """Return a connection target whose every resolved address passed policy."""
    validate_url_syntax(url, allow_private=allow_private)
    parsed = urlparse(url.strip())
    hostname = _canonical_hostname(parsed.hostname or "")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        address = _ip_address(hostname)
        return OutboundTarget(hostname, port, (str(address),))
    except ValueError:
        pass

    addresses = await _resolve_addresses(hostname, port)
    if not addresses:
        raise NetworkPolicyError("The provider hostname did not return a usable address.")
    for address in addresses:
        classification = _address_class(address)
        _validate_classification(classification, parsed.scheme, allow_private)
        if parsed.scheme == "http" and classification != "loopback":
            raise NetworkPolicyError("An HTTP provider hostname must resolve only to loopback addresses.")
    return OutboundTarget(hostname, port, tuple(sorted(addresses)))


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect only to a validated target; never perform a fallback DNS lookup."""

    def __init__(
        self,
        target: OutboundTarget | Iterable[OutboundTarget],
        backend: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        targets = (target,) if isinstance(target, OutboundTarget) else tuple(target)
        if not targets:
            raise ValueError("At least one validated outbound target is required.")
        self.targets = {(item.hostname, item.port): item for item in targets}
        self.backend = backend or AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        target = self.targets.get((_canonical_hostname(host), port))
        if target is None:
            raise httpcore.ConnectError("Connection host does not match the validated provider target.")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout if timeout is not None else None
        last_error: Exception | None = None
        for address in target.addresses:
            remaining = max(0.0, deadline - loop.time()) if deadline is not None else None
            if remaining == 0.0:
                break
            try:
                return await self.backend.connect_tcp(
                    address,
                    port,
                    timeout=remaining,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise httpcore.ConnectTimeout("No validated provider address could be reached before the timeout.")

    async def connect_unix_socket(self, path: str, **kwargs: Any) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix sockets are not allowed for provider endpoints.")

    async def sleep(self, seconds: float) -> None:
        await self.backend.sleep(seconds)


class PinnedHTTPTransport(httpx.AsyncHTTPTransport):
    """HTTPX's request adapter with an explicitly pinned HTTP-core pool.

    HTTPX does not currently expose ``network_backend`` in its transport
    constructor. The direct HTTP/HTTP-core floors in requirements.txt keep this
    small integration on the tested interface; original URL hosts still drive
    Host headers and TLS SNI/certificate verification in HTTP core.
    """

    def __init__(self, target: OutboundTarget | Iterable[OutboundTarget]) -> None:
        # Deliberately do not call super().__init__: its default pool would
        # resolve DNS independently. All inherited methods use this pool only.
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            network_backend=PinnedNetworkBackend(target),
            http1=True,
            http2=False,
            retries=0,
        )
