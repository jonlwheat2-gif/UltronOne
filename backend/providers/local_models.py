"""Explicit, read-only local model inventory with bounded outbound responses."""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..network import (
    NetworkPolicyError,
    PinnedHTTPTransport,
    validate_local_only_target,
    validate_outbound_url,
)
from .base import ProviderError, normalize_ollama_base_url
from .capabilities import normalize_model_details

MAX_MODELS = 200
MAX_RESPONSE_BYTES = 1_000_000
MAX_JSON_DEPTH = 256
MAX_WARNINGS = 10


class LocalModelError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _entries(body: Any, *, runtime: str) -> list[Any]:
    if not isinstance(body, dict) or not isinstance(body.get("models"), list):
        raise LocalModelError(f"The {runtime} endpoint returned an invalid model-list response.")
    return body["models"]


def _text(value: Any, maximum: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or any(ord(character) < 32 or ord(character) == 127 for character in value):
        return None
    return value[:maximum]


def _size(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if not value.strip().isdigit() or len(value.strip()) > 18:
            return None
        value = int(value.strip())
    if not isinstance(value, int) or not 0 <= value <= 1_000_000_000_000_000:
        return None
    return value


def _identity(item: dict[str, Any]) -> tuple[str | None, set[str]]:
    names = {
        normalized
        for value in (item.get("name"), item.get("model"), item.get("id"))
        if (normalized := _text(value)) is not None
    }
    if not names:
        return None, set()
    preferred = _text(item.get("name")) or _text(item.get("model")) or _text(item.get("id"))
    return preferred, names


def _ollama_model(item: Any, running_aliases: set[str] | None = None) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    model_id, aliases = _identity(item)
    if model_id is None:
        return None
    details = item.get("details") if isinstance(item.get("details"), dict) else {}
    running = None if running_aliases is None else bool(aliases & running_aliases)
    return {
        "id": model_id,
        "size_bytes": _size(item.get("size")),
        "size_vram_bytes": _size(item.get("size_vram")),
        "modified_at": _text(item.get("modified_at"), 80),
        "expires_at": _text(item.get("expires_at"), 80),
        "digest": _text(item.get("digest"), 128),
        "parameter_size": _text(details.get("parameter_size"), 80),
        "quantization_level": _text(details.get("quantization_level"), 80),
        "family": _text(details.get("family"), 80),
        "context_length": None,
        "capabilities": {
            "tools": None,
            "vision": None,
            "streaming": None,
            "structured_output": None,
        },
        "capability_source": "unknown",
        "running": running,
    }


def normalize_ollama_inventory(tags_body: Any, ps_body: Any | None) -> dict[str, Any]:
    installed_entries = _entries(tags_body, runtime="Ollama")
    running_entries = _entries(ps_body, runtime="Ollama running-model") if ps_body is not None else []
    truncated = len(installed_entries) > MAX_MODELS or len(running_entries) > MAX_MODELS
    running_aliases: set[str] = set()
    running_ids: list[str] = []
    running_records: list[tuple[set[str], dict[str, Any]]] = []
    for item in running_entries[:MAX_MODELS]:
        if not isinstance(item, dict):
            continue
        model_id, aliases = _identity(item)
        running_aliases.update(aliases)
        running_model = _ollama_model(item)
        if running_model is not None:
            running_records.append((aliases, running_model))
        if model_id is not None and model_id not in running_ids:
            running_ids.append(model_id)

    models: list[dict[str, Any]] = []
    installed_aliases: set[str] = set()
    seen: set[str] = set()
    for item in installed_entries[:MAX_MODELS]:
        if not isinstance(item, dict):
            continue
        _, aliases = _identity(item)
        installed_aliases.update(aliases)
        model = _ollama_model(item, running_aliases if ps_body is not None else None)
        if model is None or model["id"] in seen:
            continue
        running_match = next(
            (candidate for candidate_aliases, candidate in running_records if aliases & candidate_aliases),
            None,
        )
        if running_match is not None:
            for key in ("size_vram_bytes", "expires_at", "digest", "parameter_size", "quantization_level", "family"):
                if model[key] is None:
                    model[key] = running_match[key]
        seen.add(model["id"])
        models.append(model)
    models.sort(key=lambda item: item["id"])
    running_only = sorted(set(running_ids) - installed_aliases)[:20]
    warnings = []
    if running_only:
        warnings.append("Running models not present in the normalized installed list: " + ", ".join(running_only))
    return {
        "runtime": "ollama",
        "scope": "ollama_installed_and_running",
        "running_state": "reported" if ps_body is not None else "unavailable",
        "models": models,
        "model_count": len(models),
        "running_count": len(running_ids) if ps_body is not None else None,
        "truncated": truncated,
        "warnings": warnings[:MAX_WARNINGS],
    }


def normalize_compatible_inventory(body: Any) -> dict[str, Any]:
    if isinstance(body, dict):
        raw_entries = body.get("data", body.get("models"))
    elif isinstance(body, list):
        raw_entries = body
    else:
        raw_entries = None
    if not isinstance(raw_entries, list):
        raise LocalModelError("The OpenAI-compatible endpoint returned an invalid model-list response.")
    details, truncated = normalize_model_details(body)
    models = [
        {
            **item,
            "size_bytes": None,
            "size_vram_bytes": None,
            "modified_at": None,
            "expires_at": None,
            "digest": None,
            "parameter_size": None,
            "quantization_level": None,
            "family": None,
            "running": None,
        }
        for item in details
    ]
    return {
        "runtime": "lmstudio",
        "scope": "openai_compatible_catalog",
        "running_state": "not_reported",
        "models": models,
        "model_count": len(models),
        "running_count": None,
        "truncated": truncated or len(raw_entries) > MAX_MODELS,
        "warnings": ["Running/loaded state and disk usage were not reported; they are shown as unknown."],
    }


def _exceeds_json_depth(text: str) -> bool:
    """Check container nesting without relying on CPython's recursion limit.

    JSON decoder nesting limits have varied between Python patch releases. Scan
    the decoded input first so a deeply nested response is rejected consistently
    before the decoder can build an excessively deep object graph. Brackets in
    strings (including escaped quotes and backslashes) do not affect the count.
    """
    depth = 0
    in_string = False
    escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return True
        elif character in "]}":
            depth = max(0, depth - 1)
    return False


async def _read_json(response: Any) -> Any:
    if response.status_code in {401, 403}:
        raise LocalModelError("The local model endpoint rejected authentication. Check the entered key and runtime permissions.")
    if response.status_code == 404:
        raise LocalModelError("The runtime endpoint was not found. Check the base URL and selected runtime; no model operation was performed.")
    if 300 <= response.status_code < 400:
        raise LocalModelError("The local model endpoint returned a redirect; redirects are refused and were not followed.")
    if not 200 <= response.status_code < 300:
        raise LocalModelError(f"The local model endpoint returned HTTP {response.status_code}; no model operation was performed.")
    content = bytearray()
    async for chunk in response.aiter_bytes():
        if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
            raise LocalModelError("The local model inventory response exceeded the 1 MB safety limit.")
        content.extend(chunk)
    raw = bytes(content)
    try:
        # json.detect_encoding preserves the byte-input encodings accepted by
        # json.loads while giving the depth scanner actual Unicode characters.
        text = raw.decode(json.detect_encoding(raw))
        if _exceeds_json_depth(text):
            raise LocalModelError("The local model endpoint returned invalid JSON.")
        return json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise LocalModelError("The local model endpoint returned invalid JSON.") from exc


async def _get_json(client: Any, url: str, headers: dict[str, str]) -> Any:
    async with client.stream("GET", url, headers=headers) as response:
        return await _read_json(response)


def _ollama_root(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


async def inspect_local_runtime(
    *,
    runtime: str,
    base_url: str,
    api_key: str = "",
    allow_private_network: bool = False,
) -> dict[str, Any]:
    """Inspect only a user-supplied local target; never start/pull/delete a model."""
    if runtime not in {"ollama", "lmstudio"}:
        raise LocalModelError("Unsupported local runtime inventory type.", 400)
    base_url = base_url.strip().rstrip("/")
    if runtime == "ollama":
        try:
            base_url = normalize_ollama_base_url(base_url)
        except ProviderError as exc:
            raise LocalModelError(str(exc), 400) from exc
    try:
        target = await validate_outbound_url(base_url, allow_private=allow_private_network)
    except NetworkPolicyError as exc:
        raise LocalModelError(str(exc), 400) from exc
    try:
        # Inventory is always local-only, independently of saved provider policy.
        validate_local_only_target(target)
    except NetworkPolicyError as exc:
        raise LocalModelError(str(exc), 403) from exc
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(8.0),
            follow_redirects=False,
            trust_env=False,
            transport=PinnedHTTPTransport(target),
        ) as client:
            if runtime == "ollama":
                root = _ollama_root(base_url)
                tags = await _get_json(client, f"{root}/api/tags", headers)
                result = normalize_ollama_inventory(tags, None)
                warning = ""
                try:
                    running = await _get_json(client, f"{root}/api/ps", headers)
                    result = normalize_ollama_inventory(tags, running)
                except LocalModelError as exc:
                    warning = f"Running-model state unavailable: {exc}"
                except httpx.TimeoutException:
                    warning = "Running-model state unavailable: the request timed out."
                except httpx.HTTPError:
                    warning = "Running-model state unavailable: the endpoint could not be reached."
                if warning:
                    result["warnings"] = (result["warnings"] + [warning])[:MAX_WARNINGS]
            else:
                body = await _get_json(client, f"{base_url}/models", headers)
                result = normalize_compatible_inventory(body)
    except httpx.TimeoutException as exc:
        raise LocalModelError("The local model inventory request timed out.", 504) from exc
    except httpx.HTTPError as exc:
        raise LocalModelError("The local model endpoint could not be reached. Verify that the selected runtime is running at this URL.") from exc
    result["note"] = "Read-only endpoint metadata only. No automatic scan, startup, pull, deletion, or model call was performed; capabilities are not inferred from disk metadata."
    return result
