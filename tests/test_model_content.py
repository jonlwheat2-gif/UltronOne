from __future__ import annotations

import httpx
import pytest

from backend.model_content import without_model_reasoning
from backend.providers import ProviderConfig, ProviderError, adapter_for
from backend.providers.base import normalize_ollama_base_url


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<think>plan</think>\nParis.", "Paris."),
        ("Sure. <think>x</think>ok", "Sure. ok"),
        ("Done <b>now</b>.", "Done <b>now</b>."),
        ("3 < 4 and 5 > 4", "3 < 4 and 5 > 4"),
        ("<think>still thinking when it stopped", ""),
        ("I should say Paris.</think>Paris.", "Paris."),
        ("<THINK>secret</THINK>Visible", "Visible"),
        ("  ordinary whitespace\n", "  ordinary whitespace\n"),
    ],
)
def test_model_reasoning_filter_preserves_visible_text(source: str, expected: str) -> None:
    assert without_model_reasoning(source) == expected


def test_multiple_reasoning_blocks_are_all_removed() -> None:
    result = without_model_reasoning(
        "Before <think>one</think> middle <think>two</think> after"
    )
    assert "one" not in result
    assert "two" not in result
    assert "Before" in result and "middle" in result and "after" in result
    assert "think" not in result.lower()


@pytest.mark.asyncio
async def test_provider_adapter_filters_reasoning_before_returning() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {
                "role": "assistant",
                "content": "Visible <think>not visible</think>reply",
            }}],
        }, request=request)

    adapter = adapter_for(ProviderConfig(
        id="reasoning",
        name="Reasoning",
        kind="openai_compatible",
        base_url="https://provider.invalid/v1",
        model="model",
    ), httpx.MockTransport(reply))
    response = await adapter.complete([{"role": "user", "content": "hello"}], [])
    assert response.content == "Visible reply"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("localhost", "http://localhost:11434/v1"),
        ("localhost:11434", "http://localhost:11434/v1"),
        (":11435", "http://localhost:11435/v1"),
        ("127.0.0.1:11434", "http://127.0.0.1:11434/v1"),
        ("0.0.0.0", "http://127.0.0.1:11434/v1"),
        ("0.0.0.0:11434", "http://127.0.0.1:11434/v1"),
        ("http://0.0.0.0:11434", "http://127.0.0.1:11434/v1"),
        ("localhost:11434/v1", "http://localhost:11434/v1"),
        ("https://ollama.example.com/custom", "https://ollama.example.com/custom"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
    ],
)
def test_ollama_short_addresses_are_normalized(source: str, expected: str) -> None:
    assert normalize_ollama_base_url(source) == expected


@pytest.mark.parametrize("source", ["", "localhost:not-a-port", "localhost:99999"])
def test_invalid_ollama_addresses_fail_closed(source: str) -> None:
    with pytest.raises(ProviderError):
        normalize_ollama_base_url(source)


def test_ollama_normalization_does_not_bypass_url_policy() -> None:
    config = ProviderConfig(
        id="ollama",
        name="Ollama",
        kind="ollama",
        base_url="localhost:11434?token=secret123",
        model="model",
    )
    with pytest.raises(ProviderError, match="query"):
        config.validate()
