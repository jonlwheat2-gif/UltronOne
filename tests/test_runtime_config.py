from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import backend.config as config
import backend.main as main
import backend.runtime_config as runtime_config
from backend.runtime_config import build_runtime_configuration
from runtime_entry import resolve_listener


@pytest.mark.parametrize("value", ["0", "65536", "-1", "12.5", "8e3", "+8765", "１２", "abc"])
def test_port_parser_rejects_invalid_values(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ULTRON_PORT", value)
    with pytest.raises(RuntimeError, match="ULTRON_PORT must be an integer from 1 to 65535"):
        config._integer("ULTRON_PORT", 8765)


def test_boolean_and_timezone_parsers_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ULTRON_NATIVE_SHELL", "perhaps")
    with pytest.raises(RuntimeError, match="ULTRON_NATIVE_SHELL must be one of"):
        config._boolean("ULTRON_NATIVE_SHELL")
    monkeypatch.setenv("ULTRON_NATIVE_SHELL", "off")
    assert config._boolean("ULTRON_NATIVE_SHELL", True) is False
    monkeypatch.setenv("ULTRON_TIMEZONE", "Not/A_Real_Zone")
    with pytest.raises(RuntimeError, match="valid IANA timezone"):
        config._timezone()
    monkeypatch.setenv("ULTRON_TIMEZONE", "America/Chicago")
    assert config._timezone() == "America/Chicago"


def test_runtime_entry_cli_listener_precedes_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ULTRON_HOST", "127.0.0.1")
    monkeypatch.setenv("ULTRON_PORT", "8765")
    assert resolve_listener(argparse.Namespace(host="localhost", port=9876)) == ("localhost", "9876")
    assert resolve_listener(argparse.Namespace(host=None, port=None)) == ("127.0.0.1", "8765")


def runtime_subprocess_environment(tmp_path: Path) -> dict[str, str]:
    """Use a fake Uvicorn so entry-point tests never open a real listener."""
    root = Path(__file__).resolve().parents[1]
    fake = tmp_path / "fake_modules"
    fake.mkdir()
    (fake / "uvicorn.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "def run(app, **kwargs):\n"
        "    Path(os.environ['UVICORN_MARKER']).write_text(json.dumps({"
        "'host': kwargs['host'], 'port': kwargs['port']}))\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        PYTHONPATH=os.pathsep.join([str(fake), str(root)]),
        UVICORN_MARKER=str(tmp_path / "uvicorn.json"),
        ULTRON_DATA_DIR=str(tmp_path / "data"),
        ULTRON_WORKSPACE_DIR=str(tmp_path / "workspace"),
        ULTRON_DB_PATH=str(tmp_path / "data" / "test.db"),
        ULTRON_API_TOKEN="",
        ULTRON_MASTER_KEY="",
        ULTRON_NATIVE_SHELL="",
        ULTRON_ALLOWED_HOSTS="",
        ULTRON_CORS_ORIGINS="http://localhost:5173",
        ULTRON_API_DOCS="",
        ULTRON_HOST="127.0.0.1",
        ULTRON_PORT="8765",
        ULTRON_TIMEZONE="America/Chicago",
    )
    return env


def test_runtime_entry_uses_the_validated_cli_listener(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    env = runtime_subprocess_environment(tmp_path)
    result = subprocess.run(
        [sys.executable, str(root / "runtime_entry.py"), "--host", "localhost", "--port", "9876"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(Path(env["UVICORN_MARKER"]).read_text(encoding="utf-8")) == {
        "host": "localhost",
        "port": 9876,
    }


def test_runtime_entry_rejects_unsecured_cli_non_loopback_before_server_start(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    env = runtime_subprocess_environment(tmp_path)
    result = subprocess.run(
        [sys.executable, str(root / "runtime_entry.py"), "--host", "0.0.0.0", "--port", "9876"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert "Non-loopback hosting requires ULTRON_API_TOKEN" in result.stderr
    assert not Path(env["UVICORN_MARKER"]).exists()


def test_runtime_configuration_endpoint_is_authenticated_and_non_secret(
    client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "runtime-test-token-that-must-never-be-returned"
    master_key = "runtime-test-master-key-that-must-never-be-returned"
    monkeypatch.setattr(main, "API_TOKEN", token)
    monkeypatch.setattr(runtime_config, "API_TOKEN", token)
    monkeypatch.setenv("ULTRON_MASTER_KEY", master_key)

    assert client.get("/api/runtime-configuration").status_code == 401
    hostile = client.get(
        "/api/runtime-configuration",
        headers={"Authorization": f"Bearer {token}", "Host": "attacker.invalid"},
    )
    assert hostile.status_code == 403
    response = client.get(
        "/api/runtime-configuration",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert token not in response.text
    assert master_key not in response.text
    payload = response.json()
    assert payload["security"]["api_token_configured"] is True
    assert payload["security"]["master_key_source"] == "environment"
    assert payload["listener"] == {"host": config.HOST, "port": config.PORT, "loopback": True}
    assert payload["frontend"] == {"development_port": 5173, "preview_port": 4173}
    assert {check["id"] for check in payload["checks"]} >= {
        "listener",
        "authentication",
        "credential-key",
        "storage",
        "provider",
        "native-shell",
    }

    def assert_no_credential_fields(value) -> None:
        if isinstance(value, dict):
            assert not {"api_token", "master_key", "api_key", "token", "key"} & set(value)
            for nested in value.values():
                assert_no_credential_fields(nested)
        elif isinstance(value, list):
            for nested in value:
                assert_no_credential_fields(nested)

    assert_no_credential_fields(payload)


def test_vite_preview_loopback_origin_is_explicitly_allowed(client) -> None:
    response = client.options(
        "/api/chat",
        headers={
            "Origin": "http://localhost:4173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == "http://localhost:4173"


def test_runtime_configuration_marks_missing_local_key_without_returning_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("ULTRON_MASTER_KEY", raising=False)
    monkeypatch.setattr(runtime_config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(runtime_config, "DB_PATH", tmp_path / "missing.db")
    monkeypatch.setattr(runtime_config, "WORKSPACE_DIR", tmp_path / "missing-workspace")
    monkeypatch.setattr(runtime_config, "API_TOKEN", "")
    payload = build_runtime_configuration(
        {"active_provider": "demo", "provider_failover": False},
        provider_count=0,
        schema_version=6,
    )
    assert payload["security"]["master_key_source"] == "missing"
    statuses = {check["id"]: check["status"] for check in payload["checks"]}
    assert statuses["credential-key"] == "attention"
    assert statuses["storage"] == "attention"
    assert statuses["provider"] == "info"
    assert "missing.db" in payload["storage"]["database_path"]
