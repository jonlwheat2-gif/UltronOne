from __future__ import annotations

import socket
from types import SimpleNamespace

import psutil
from fastapi.testclient import TestClient

import backend.main as main
from backend.desktop import inventory


def test_address_classification_is_observational() -> None:
    assert inventory.classify_address("127.0.0.1") == "loopback"
    assert inventory.classify_address("::1") == "loopback"
    assert inventory.classify_address("0.0.0.0") == "all-interfaces"
    assert inventory.classify_address("10.0.0.8") == "private"
    assert inventory.classify_address("fe80::1%eth0") == "link-local"
    assert inventory.classify_address("93.184.216.34") == "public"
    assert inventory.classify_address("not-an-ip") == "unknown"


def test_inventory_reads_bounded_local_tables_without_dns(monkeypatch) -> None:
    addresses = {
        "lo": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")],
        "eth0": [SimpleNamespace(family=socket.AF_INET6, address="fe80::1%eth0")],
    }
    stats = {
        "lo": SimpleNamespace(isup=True, mtu=65_536, speed=0),
        "eth0": SimpleNamespace(isup=True, mtu=1500, speed=1000),
    }

    def endpoint(host: str, port: int) -> SimpleNamespace:
        return SimpleNamespace(ip=host, port=port)

    rows = [
        SimpleNamespace(laddr=endpoint("127.0.0.1", 8765), raddr=(), type=socket.SOCK_STREAM, status="LISTEN", pid=None),
        SimpleNamespace(laddr=endpoint("0.0.0.0", 9000), raddr=(), type=socket.SOCK_STREAM, status="LISTEN", pid=None),
        SimpleNamespace(laddr=endpoint("127.0.0.1", 5353), raddr=(), type=socket.SOCK_DGRAM, status="NONE", pid=None),
        SimpleNamespace(laddr=endpoint("127.0.0.1", 1234), raddr=endpoint("93.184.216.34", 443), type=socket.SOCK_STREAM, status="ESTABLISHED", pid=None),
        SimpleNamespace(laddr=endpoint("192.168.1.8", 1235), raddr=endpoint("10.0.0.5", 445), type=socket.SOCK_STREAM, status="ESTABLISHED", pid=None),
        SimpleNamespace(laddr=endpoint("127.0.0.1", 1236), raddr=endpoint("10.0.0.8", 80), type=socket.SOCK_STREAM, status="SYN-SENT", pid=None),
    ]
    monkeypatch.setattr(inventory.psutil, "net_if_addrs", lambda: addresses)
    monkeypatch.setattr(inventory.psutil, "net_if_stats", lambda: stats)
    monkeypatch.setattr(inventory.psutil, "net_connections", lambda kind: rows)
    monkeypatch.setattr(inventory.psutil, "net_io_counters", lambda: SimpleNamespace(
        bytes_sent=10, bytes_recv=20, packets_sent=1, packets_recv=2, errin=0, errout=0,
    ))

    def forbidden_network(*args, **kwargs):
        raise AssertionError("Active network/DNS helper was called")

    monkeypatch.setattr(inventory.socket, "getaddrinfo", forbidden_network)
    monkeypatch.setattr(inventory.socket, "gethostbyname", forbidden_network)

    result = inventory.network_inventory(include_connections=True)
    assert result["mode"] == "read-only-local"
    assert result["active_checks"] is False
    assert result["connections_included"] is True
    assert len(result["interfaces"]) == 2
    assert len(result["listeners"]) == 3
    assert len(result["connections"]) == 2
    assert {item["remote"]["scope"] for item in result["connections"]} == {"public", "private"}
    assert result["io_counters"]["bytes_received"] == 20
    assert all(item["pid"] is None for item in result["listeners"])

    without_connections = inventory.network_inventory(include_connections=False)
    assert without_connections["connections"] == []
    assert without_connections["connections_included"] is False


def test_inventory_denial_does_not_trigger_active_fallback(monkeypatch) -> None:
    monkeypatch.setattr(inventory.psutil, "net_if_addrs", lambda: (_ for _ in ()).throw(OSError("denied")))
    monkeypatch.setattr(inventory.psutil, "net_connections", lambda kind: (_ for _ in ()).throw(psutil.AccessDenied()))
    monkeypatch.setattr(inventory.psutil, "net_io_counters", lambda: (_ for _ in ()).throw(OSError("denied")))
    result = inventory.network_inventory()
    assert result["interfaces"] == []
    assert result["listeners"] == []
    assert result["active_checks"] is False
    assert "No active fallback scan" in result["error"]
    assert "Interface inventory was unavailable" in result["error"]
    assert "I/O counters were unavailable" in result["error"]


def test_inventory_output_is_bounded(monkeypatch) -> None:
    addresses = {
        f"if-{index}": [SimpleNamespace(family=socket.AF_INET, address=f"10.0.{index // 250}.{index % 250 + 1}") for _ in range(25)]
        for index in range(inventory.MAX_INTERFACES + 10)
    }
    stats = {name: SimpleNamespace(isup=True, mtu=1500, speed=1000) for name in addresses}
    monkeypatch.setattr(inventory.psutil, "net_if_addrs", lambda: addresses)
    monkeypatch.setattr(inventory.psutil, "net_if_stats", lambda: stats)
    monkeypatch.setattr(inventory.psutil, "net_io_counters", lambda: None)

    def endpoint(host: str, port: int) -> SimpleNamespace:
        return SimpleNamespace(ip=host, port=port)

    established = [
        SimpleNamespace(laddr=endpoint("127.0.0.1", 10_000 + index), raddr=endpoint("93.184.216.34", 443), type=socket.SOCK_STREAM, status="ESTABLISHED", pid=None)
        for index in range(inventory.MAX_CONNECTIONS + 20)
    ]
    listeners = [
        SimpleNamespace(laddr=endpoint("127.0.0.1", 20_000 + index), raddr=(), type=socket.SOCK_STREAM, status="LISTEN", pid=None)
        for index in range(inventory.MAX_LISTENERS + 20)
    ]
    monkeypatch.setattr(inventory.psutil, "net_connections", lambda kind: established + listeners)

    result = inventory.network_inventory(include_connections=True)
    assert len(result["interfaces"]) == inventory.MAX_INTERFACES
    assert all(len(item["addresses"]) == 20 for item in result["interfaces"])
    assert len(result["listeners"]) == inventory.MAX_LISTENERS
    assert len(result["connections"]) == inventory.MAX_CONNECTIONS


def test_inventory_api_requires_opt_in_and_forwards_explicit_choice(client: TestClient, monkeypatch) -> None:
    disabled = client.patch("/api/desktop/features", json={"feature_id": "network-auditor", "enabled": False})
    assert disabled.status_code == 200, disabled.text
    assert client.get("/api/desktop/network-inventory").status_code == 403
    calls: list[bool] = []

    def fake_inventory(include_connections: bool = False):
        calls.append(include_connections)
        return {"mode": "read-only-local", "active_checks": False, "connections_included": include_connections}

    monkeypatch.setattr(main, "network_inventory", fake_inventory)
    try:
        missing_approval = client.patch("/api/desktop/features", json={"feature_id": "network-auditor", "enabled": True})
        assert missing_approval.status_code == 403
        wrong_approval = client.patch("/api/desktop/features", json={
            "feature_id": "network-auditor", "enabled": True, "confirmation": "yes",
        })
        assert wrong_approval.status_code == 403
        assert client.get("/api/desktop/network-inventory").status_code == 403
        assert calls == []

        enabled = client.patch("/api/desktop/features", json={
            "feature_id": "network-auditor",
            "enabled": True,
            "confirmation": "ENABLE NETWORK INVENTORY",
        })
        assert enabled.status_code == 200, enabled.text
        response = client.get("/api/desktop/network-inventory?include_connections=true")
        assert response.status_code == 200, response.text
        assert response.json()["connections_included"] is True
        assert calls == [True]
    finally:
        disabled = client.patch("/api/desktop/features", json={"feature_id": "network-auditor", "enabled": False})
        assert disabled.status_code == 200, disabled.text
