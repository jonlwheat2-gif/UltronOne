from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


VOICE_DEFAULTS = {
    "voice_replies": False,
    "voice_push_to_talk": False,
    "voice_input_language": "en-US",
    "voice_reply_voice": "",
    "voice_reply_rate": 1.0,
    "voice_reply_pitch": 1.0,
}


def test_voice_settings_defaults_and_round_trip(client: TestClient) -> None:
    original = client.get("/api/settings").json()["settings"]
    try:
        current = client.get("/api/settings").json()["settings"]
        for key, expected in VOICE_DEFAULTS.items():
            assert current[key] == expected

        updated_values = {
            "voice_replies": True,
            "voice_push_to_talk": True,
            "voice_input_language": " es-MX ",
            "voice_reply_voice": " browser-voice-id ",
            "voice_reply_rate": 1,
            "voice_reply_pitch": 0,
        }
        response = client.patch("/api/settings", json=updated_values)
        assert response.status_code == 200, response.text
        updated = response.json()["settings"]
        assert updated["voice_replies"] is True
        assert updated["voice_push_to_talk"] is True
        assert updated["voice_input_language"] == "es-MX"
        assert updated["voice_reply_voice"] == "browser-voice-id"
        assert updated["voice_reply_rate"] == 1.0
        assert updated["voice_reply_pitch"] == 0.0
    finally:
        client.patch("/api/settings", json={key: original[key] for key in VOICE_DEFAULTS})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("voice_replies", "yes"),
        ("voice_push_to_talk", 1),
        ("voice_input_language", "en_US"),
        ("voice_input_language", "en-US<script>"),
        ("voice_input_language", "a" * 36),
        ("voice_reply_voice", "x" * 501),
        ("voice_reply_rate", True),
        ("voice_reply_rate", 0.49),
        ("voice_reply_rate", 2.01),
        ("voice_reply_rate", "1"),
        ("voice_reply_pitch", -0.01),
        ("voice_reply_pitch", 2.01),
    ],
)
def test_invalid_voice_settings_are_rejected(client: TestClient, key: str, value: object) -> None:
    response = client.patch("/api/settings", json={key: value})
    assert response.status_code == 400
    assert response.json()["detail"]


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1" + "0" * 400])
def test_non_finite_voice_numbers_are_rejected(client: TestClient, literal: str) -> None:
    response = client.patch(
        "/api/settings",
        content=f'{{"voice_reply_rate": {literal}}}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert "finite number" in response.json()["detail"]
