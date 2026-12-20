from __future__ import annotations

from typing import Any

MAX_MODELS = 200
MAX_MODEL_ID = 300
CAPABILITY_KEYS = ("tools", "vision", "streaming", "structured_output")
_ALIASES = {
    "tools": ("tools", "tool_calling", "function_calling"),
    "vision": ("vision", "image_input", "image_inputs", "multimodal"),
    "streaming": ("streaming", "stream"),
    "structured_output": ("structured_output", "structured_outputs", "json_schema", "response_format"),
}


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.isdigit():
            return None
        try:
            value = int(value)
        except ValueError:
            return None
    if not isinstance(value, int) or not 0 < value <= 10_000_000:
        return None
    return value


def _explicit_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _capability(item: dict[str, Any], key: str) -> bool | None:
    containers = [item]
    for nested in ("capabilities", "supported_features", "configuration", "metadata"):
        value = item.get(nested)
        if isinstance(value, dict):
            containers.append(value)
    for container in containers:
        for alias in _ALIASES[key]:
            if alias in container:
                parsed = _explicit_bool(container[alias])
                if parsed is not None:
                    return parsed
    supported = item.get("supported_parameters")
    if isinstance(supported, list):
        parameters = {str(value) for value in supported}
        if key == "tools" and "tools" in parameters:
            return True
        if key == "structured_output" and "response_format" in parameters:
            return True
    if key == "vision":
        architecture = item.get("architecture")
        if isinstance(architecture, dict):
            modalities = architecture.get("input_modalities")
            if isinstance(modalities, list) and all(isinstance(value, str) for value in modalities):
                return any(value.lower() in {"image", "images", "vision"} for value in modalities)
    return None


def _context_length(item: dict[str, Any]) -> int | None:
    containers = [item]
    for nested in ("configuration", "limits", "metadata"):
        value = item.get(nested)
        if isinstance(value, dict):
            containers.append(value)
    for container in containers:
        for key in ("context_length", "context_window", "max_model_len", "max_context_length"):
            parsed = _positive_int(container.get(key))
            if parsed is not None:
                return parsed
    return None


def normalize_model_details(body: Any) -> tuple[list[dict[str, Any]], bool]:
    """Normalize common catalog shapes without guessing unsupported capabilities."""
    if isinstance(body, list):
        entries = body
    elif isinstance(body, dict):
        entries = body.get("data", body.get("models", []))
    else:
        entries = []
    if not isinstance(entries, list):
        entries = []
    truncated = len(entries) > MAX_MODELS
    details: dict[str, dict[str, Any]] = {}
    for entry in entries[:MAX_MODELS]:
        item = {"id": entry} if isinstance(entry, str) else entry
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id") or item.get("name")
        if not isinstance(raw_id, str):
            continue
        model_id = raw_id.strip()[:MAX_MODEL_ID]
        if not model_id or model_id in details:
            continue
        capabilities = {key: _capability(item, key) for key in CAPABILITY_KEYS}
        context_length = _context_length(item)
        known = context_length is not None or any(value is not None for value in capabilities.values())
        details[model_id] = {
            "id": model_id,
            "context_length": context_length,
            "capabilities": capabilities,
            "capability_source": "endpoint" if known else "unknown",
        }
    return [details[key] for key in sorted(details)], truncated
