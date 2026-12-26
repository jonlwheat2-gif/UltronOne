"""Strict JSON-RPC 2.0 and MCP basic-tools protocol models.

Supported lifecycle versions are 2025-03-26, 2025-06-18, and 2025-11-25.
This module intentionally does not claim the newer 2026 multi-round-trip tool
flow, tasks, resources, prompts, sampling, elicitation, or OAuth.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ..json_schema import SchemaError, validate_schema

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

LATEST_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", LATEST_PROTOCOL_VERSION)
MAX_MESSAGE_BYTES = 1_000_000
MAX_ID_LENGTH = 128
MAX_METHOD_LENGTH = 128


class MCPError(RuntimeError):
    """A bounded protocol/transport error safe to show without raw payloads."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = int(code)
        self.message = str(message)[:500]
        self.data = data
        super().__init__(f"MCP error {self.code}: {self.message}")


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number: {value}")


def _object(value: Any, *, maximum_bytes: int = MAX_MESSAGE_BYTES) -> dict[str, Any]:
    if isinstance(value, bytes):
        if len(value) > maximum_bytes:
            raise MCPError(INVALID_REQUEST, "MCP message is too large.")
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MCPError(PARSE_ERROR, "MCP message is not UTF-8.") from exc
    if isinstance(value, str):
        if len(value.encode("utf-8")) > maximum_bytes:
            raise MCPError(INVALID_REQUEST, "MCP message is too large.")
        try:
            value = json.loads(value, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            raise MCPError(PARSE_ERROR, "MCP message is not valid finite JSON.") from exc
    if not isinstance(value, dict):
        raise MCPError(INVALID_REQUEST, "MCP batches and non-object messages are not supported.")
    try:
        encoded = json.dumps(value, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MCPError(INVALID_REQUEST, "MCP messages must contain finite JSON values.") from exc
    if len(encoded) > maximum_bytes:
        raise MCPError(INVALID_REQUEST, "MCP message is too large.")
    if value.get("jsonrpc") != "2.0":
        raise MCPError(INVALID_REQUEST, "MCP messages must use JSON-RPC 2.0.")
    return value


def _identifier(value: Any, *, required: bool = True) -> str | int | None:
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise MCPError(INVALID_REQUEST, "JSON-RPC id must be a string or integer.")
    if isinstance(value, str) and (not value or len(value) > MAX_ID_LENGTH or any(ord(c) < 32 for c in value)):
        raise MCPError(INVALID_REQUEST, "JSON-RPC string id is empty, too long, or contains controls.")
    return value


def _params(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise MCPError(INVALID_PARAMS, "MCP params must be a JSON object.")
    return value


@dataclass(slots=True)
class MCPRequest:
    method: str
    params: dict[str, Any] = field(default_factory=dict)
    id: str | int | None = 0
    jsonrpc: str = "2.0"

    def __post_init__(self) -> None:
        if not isinstance(self.method, str) or not self.method or len(self.method) > MAX_METHOD_LENGTH:
            raise MCPError(INVALID_REQUEST, "MCP method name is invalid.")
        self.params = _params(self.params)
        self.id = _identifier(self.id, required=False)

    @property
    def notification(self) -> bool:
        return self.id is None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"jsonrpc": "2.0", "method": self.method, "params": self.params}
        if self.id is not None:
            result["id"] = self.id
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value: Any) -> MCPRequest:
        parsed = _object(value)
        if "method" not in parsed or "result" in parsed or "error" in parsed:
            raise MCPError(INVALID_REQUEST, "Message is not a JSON-RPC request or notification.")
        method = parsed["method"]
        if not isinstance(method, str) or not method or len(method) > MAX_METHOD_LENGTH:
            raise MCPError(INVALID_REQUEST, "MCP method name is invalid.")
        return cls(method=method, params=_params(parsed.get("params")), id=_identifier(parsed.get("id"), required=False))

    @classmethod
    def from_json(cls, value: str | bytes) -> MCPRequest:
        return cls.from_dict(value)


@dataclass(slots=True)
class MCPNotification:
    method: str
    params: dict[str, Any] = field(default_factory=dict)
    jsonrpc: str = "2.0"

    def __post_init__(self) -> None:
        if not isinstance(self.method, str) or not self.method or len(self.method) > MAX_METHOD_LENGTH:
            raise MCPError(INVALID_REQUEST, "MCP notification method is invalid.")
        self.params = _params(self.params)

    def to_dict(self) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "method": self.method, "params": self.params}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


@dataclass(slots=True)
class MCPResponse:
    id: str | int | None
    result: Any = None
    error: dict[str, Any] | None = None
    jsonrpc: str = "2.0"

    def __post_init__(self) -> None:
        self.id = _identifier(self.id, required=False)
        if (self.error is None) == (self.result is None):
            # A null result is valid JSON-RPC, so from_dict uses this constructor
            # only after checking which member was present. Direct callers should
            # use result_response/error_response for an explicit null result.
            if self.error is None and self.result is None:
                self.result = {}
        if self.error is not None:
            if not isinstance(self.error, dict) or not isinstance(self.error.get("code"), int) or not isinstance(self.error.get("message"), str):
                raise MCPError(INVALID_REQUEST, "JSON-RPC error shape is invalid.")

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {"jsonrpc": "2.0", "id": self.id}
        if self.error is not None:
            value["error"] = self.error
        else:
            value["result"] = self.result
        return value

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, value: Any) -> MCPResponse:
        parsed = _object(value)
        if "method" in parsed or ("result" in parsed) == ("error" in parsed) or "id" not in parsed:
            raise MCPError(INVALID_REQUEST, "Message is not one JSON-RPC response.")
        identifier = _identifier(parsed["id"], required=False)
        if "error" in parsed:
            error = parsed["error"]
            if (
                not isinstance(error, dict)
                or isinstance(error.get("code"), bool)
                or not isinstance(error.get("code"), int)
                or not isinstance(error.get("message"), str)
                or len(error["message"]) > 1000
            ):
                raise MCPError(INVALID_REQUEST, "JSON-RPC error shape is invalid.")
            return cls(id=identifier, error={"code": error["code"], "message": error["message"], **({"data": error["data"]} if "data" in error else {})})
        # Bypass the convenience constructor's null-result ambiguity.
        response = cls(id=identifier, result={})
        response.result = parsed["result"]
        return response

    @classmethod
    def from_json(cls, value: str | bytes) -> MCPResponse:
        return cls.from_dict(value)

    @classmethod
    def result_response(cls, identifier: str | int | None, result: Any) -> MCPResponse:
        response = cls(id=identifier, result={})
        response.result = result
        return response

    @classmethod
    def error_response(cls, identifier: str | int | None, code: int, message: str, data: Any = None) -> MCPResponse:
        error: dict[str, Any] = {"code": int(code), "message": str(message)[:500]}
        if data is not None:
            error["data"] = data
        return cls(id=identifier, error=error)


@dataclass(slots=True)
class MCPTool:
    """Validated remote/local tool metadata; annotations remain untrusted hints."""

    name: str
    description: str
    input_schema: dict[str, Any]
    title: str = ""
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] = field(default_factory=dict)
    execution: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: Any) -> MCPTool:
        if not isinstance(value, dict):
            raise SchemaError("Every MCP tool definition must be an object.")
        name = value.get("name")
        if not isinstance(name, str) or not name or len(name) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise SchemaError("MCP tool name is empty, too long, or contains controls.")
        description = value.get("description", "")
        title = value.get("title", "")
        if not isinstance(description, str) or len(description) > 4000 or not isinstance(title, str) or len(title) > 200:
            raise SchemaError("MCP tool description or title is invalid.")
        schema = value.get("inputSchema")
        validate_schema(schema)
        output = value.get("outputSchema")
        if output is not None:
            validate_schema(output, root_keyword="outputSchema")
        annotations = value.get("annotations", {})
        execution = value.get("execution", {})
        if not isinstance(annotations, dict) or not isinstance(execution, dict):
            raise SchemaError("MCP tool annotations and execution metadata must be objects.")
        if len(json.dumps(annotations, allow_nan=False).encode("utf-8")) > 10_000 or len(json.dumps(execution, allow_nan=False).encode("utf-8")) > 2000:
            raise SchemaError("MCP tool metadata is too large.")
        if execution.get("taskSupport", "forbidden") != "forbidden":
            raise SchemaError("Task-augmented MCP tools are not supported in this runtime.")
        allowed_annotations = {"title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
        if set(annotations) - allowed_annotations or any(not isinstance(annotations.get(key), bool) for key in set(annotations) & allowed_annotations - {"title"}):
            raise SchemaError("MCP tool annotations contain unsupported values.")
        if "title" in annotations and (not isinstance(annotations["title"], str) or len(annotations["title"]) > 200):
            raise SchemaError("MCP annotation title is invalid.")
        return cls(
            name=name,
            description=description,
            input_schema=schema,
            title=title,
            output_schema=output,
            annotations=dict(annotations),
            execution=dict(execution),
        )

    def definition_digest_payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "outputSchema": self.output_schema,
            # Annotations are untrusted hints, but they are visible during
            # review. Changing them still invalidates the exact reviewed definition.
            "annotations": self.annotations,
        }


__all__ = [
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "LATEST_PROTOCOL_VERSION",
    "MAX_MESSAGE_BYTES",
    "MCPError",
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "MCPTool",
    "METHOD_NOT_FOUND",
    "PARSE_ERROR",
    "SUPPORTED_PROTOCOL_VERSIONS",
]
