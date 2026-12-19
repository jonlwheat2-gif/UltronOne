"""Read-only local workstation/network inventory.

This module deliberately performs no packets, DNS queries, subprocesses, or
configuration changes. Address observations are not reachability tests or a
security certification.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Any

import psutil

from ..database import utc_now

MAX_INTERFACES = 50
MAX_LISTENERS = 250
MAX_CONNECTIONS = 100


def classify_address(value: str) -> str:
    """Classify an observed address without probing it."""
    try:
        address = ipaddress.ip_address((value or "").split("%", 1)[0])
    except ValueError:
        return "unknown"
    if address.is_unspecified:
        return "all-interfaces"
    if address.is_loopback:
        return "loopback"
    if address.is_link_local:
        return "link-local"
    if address.is_private:
        return "private"
    if address.is_global:
        return "public"
    return "special"


def _endpoint(value: Any) -> tuple[str, int | None]:
    if not value:
        return "", None
    if hasattr(value, "ip"):
        return str(value.ip), int(value.port) if getattr(value, "port", None) is not None else None
    if isinstance(value, (tuple, list)) and value:
        host = str(value[0])
        port = value[1] if len(value) > 1 and isinstance(value[1], int) else None
        return host, port
    return str(value), None


def _process_name(pid: int | None) -> str:
    if pid is None:
        return ""
    try:
        return psutil.Process(pid).name()
    except (psutil.Error, OSError, ValueError):
        return "Unavailable (protected or exited)"


def _listener(row: Any) -> dict[str, Any] | None:
    host, port = _endpoint(getattr(row, "laddr", None))
    if not host or port is None:
        return None
    is_tcp = row.type == socket.SOCK_STREAM
    status = str(getattr(row, "status", "") or "").upper()
    if is_tcp and status != "LISTEN":
        return None
    # UDP has no LISTEN state. Only report a bound local endpoint and label it
    # accordingly; do not imply that it accepted a packet.
    scope = classify_address(host)
    return {
        "protocol": "TCP" if is_tcp else "UDP",
        "state": "listening" if is_tcp else "bound",
        "address": host,
        "port": port,
        "scope": scope,
        "exposure": "local-only" if scope == "loopback" else "all-interfaces" if scope == "all-interfaces" else "non-loopback",
        "pid": getattr(row, "pid", None),
        "process": _process_name(getattr(row, "pid", None)),
    }


def _connection(row: Any) -> dict[str, Any] | None:
    if str(getattr(row, "status", "") or "").upper() != "ESTABLISHED":
        return None
    local_host, local_port = _endpoint(getattr(row, "laddr", None))
    remote_host, remote_port = _endpoint(getattr(row, "raddr", None))
    if not remote_host or remote_port is None:
        return None
    return {
        "protocol": "TCP" if row.type == socket.SOCK_STREAM else "UDP",
        "local": {"address": local_host, "port": local_port},
        "remote": {"address": remote_host, "port": remote_port, "scope": classify_address(remote_host)},
        "pid": getattr(row, "pid", None),
        "process": _process_name(getattr(row, "pid", None)),
    }


def network_inventory(include_connections: bool = False) -> dict[str, Any]:
    """Return bounded local observations, with no active network operations."""
    errors: list[str] = []
    interfaces: list[dict[str, Any]] = []
    try:
        addresses = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        for name, entries in list(addresses.items())[:MAX_INTERFACES]:
            stat = stats.get(name)
            interfaces.append({
                "name": name,
                "is_up": bool(getattr(stat, "isup", False)),
                "mtu": int(getattr(stat, "mtu", 0) or 0),
                "speed_mbps": int(getattr(stat, "speed", 0) or 0),
                "addresses": [
                    {"family": str(getattr(entry, "family", "")), "address": str(entry.address)}
                    for entry in entries
                    if getattr(entry, "family", None) in {socket.AF_INET, socket.AF_INET6}
                ][:20],
            })
    except (OSError, psutil.Error):
        interfaces = []
        errors.append("Interface inventory was unavailable; no active fallback scan was attempted.")

    listeners: list[dict[str, Any]] = []
    connections: list[dict[str, Any]] = []
    try:
        rows = psutil.net_connections(kind="inet")
        seen: set[tuple[str, str, int, str]] = set()
        for row in rows:
            item = _listener(row)
            if item:
                key = (item["protocol"], item["address"], item["port"], item["state"])
                if key not in seen:
                    seen.add(key)
                    listeners.append(item)
                if len(listeners) >= MAX_LISTENERS:
                    break
            if include_connections and len(connections) < MAX_CONNECTIONS:
                connection = _connection(row)
                if connection:
                    connections.append(connection)
    except (OSError, psutil.Error):
        errors.append("The operating system denied or could not provide socket inventory. No active fallback scan was attempted.")

    io_counters = None
    try:
        counters = psutil.net_io_counters()
        if counters:
            io_counters = {
                "bytes_sent": counters.bytes_sent,
                "bytes_received": counters.bytes_recv,
                "packets_sent": counters.packets_sent,
                "packets_received": counters.packets_recv,
                "errors_in": counters.errin,
                "errors_out": counters.errout,
            }
    except (OSError, psutil.Error):
        errors.append("Operating-system I/O counters were unavailable.")

    listeners.sort(key=lambda item: (item["scope"] != "all-interfaces", item["port"], item["address"]))
    return {
        "captured_at": utc_now(),
        "mode": "read-only-local",
        "active_checks": False,
        "interfaces": interfaces,
        "listeners": listeners,
        "connections": connections if include_connections else [],
        "connections_included": bool(include_connections),
        "io_counters": io_counters,
        "error": " ".join(errors),
        "note": "Observed local configuration only. No packets, DNS queries, reachability tests, configuration changes, or security verdict were performed. I/O counters are cumulative OS values, not per-request measurements.",
    }
