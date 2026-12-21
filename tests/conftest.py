from __future__ import annotations

import os
from pathlib import Path
import tempfile

import pytest
from fastapi.testclient import TestClient

# Backend modules read their environment at import time. Isolate the entire test
# session before importing the composition root.
TEST_DATA = Path(tempfile.mkdtemp(prefix="ultron-one-pytest-"))
os.environ["ULTRON_DATA_DIR"] = str(TEST_DATA / "data")
os.environ["ULTRON_WORKSPACE_DIR"] = str(TEST_DATA / "workspace")
os.environ["ULTRON_DB_PATH"] = str(TEST_DATA / "data" / "test.db")
os.environ["ULTRON_API_TOKEN"] = ""
os.environ["ULTRON_MASTER_KEY"] = ""
os.environ["ULTRON_NATIVE_SHELL"] = ""
os.environ["ULTRON_CORS_ORIGINS"] = "http://localhost:5173,http://tauri.localhost"
os.environ["ULTRON_TIMEZONE"] = "America/Chicago"
os.environ["ULTRON_HOST"] = "127.0.0.1"
os.environ["ULTRON_PORT"] = "8765"
os.environ["ULTRON_VITE_PORT"] = "5173"
os.environ["ULTRON_VITE_PREVIEW_PORT"] = "4173"
os.environ["ULTRON_ALLOWED_HOSTS"] = ""
os.environ["ULTRON_API_DOCS"] = ""

from backend.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app, base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


@pytest.fixture
def session_id(client: TestClient) -> str:
    response = client.post("/api/sessions", json={"title": "Isolated test directive"})
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


@pytest.fixture
def native_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    import backend.main as main

    monkeypatch.setattr(main, "NATIVE_SHELL", True)
