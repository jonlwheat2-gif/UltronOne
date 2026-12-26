"""Small, fail-closed JSON Schema subset shared by local and MCP tools.

This is deliberately not presented as a complete JSON Schema implementation.
Unsupported assertions are rejected during tool registration rather than being
ignored during argument validation.
"""
from __future__ import annotations

import json
import math
from typing import Any

MAX_SCHEMA_BYTES = 30_000
MAX_SCHEMA_DEPTH = 8
MAX_SCHEMA_NODES = 256
MAX_PROPERTIES = 64
MAX_ARRAY_ITEMS = 50
MAX_STRING_LENGTH = 20_000

_ANNOTATION_KEYS = {
    "$schema",
    "title",
    "description",
    "default",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
}
_SUPPORTED_KEYS = _ANNOTATION_KEYS | {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
}
_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


class SchemaError(ValueError):
    """A safe schema or argument validation error."""


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def validate_schema(schema: dict[str, Any], *, root_keyword: str = "inputSchema") -> None:
    """Validate the supported schema subset and all of its static bounds."""
    if not isinstance(schema, dict):
        raise SchemaError("Tool input schema must be a JSON object.")
    try:
        encoded = json.dumps(schema, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SchemaError("Tool input schema must contain finite JSON values.") from exc
    if len(encoded) > MAX_SCHEMA_BYTES:
        raise SchemaError("Tool input schema is too large.")
    budget = [MAX_SCHEMA_NODES]

    def visit(rule: Any, depth: int, *, root: bool = False) -> None:
        if depth > MAX_SCHEMA_DEPTH:
            raise SchemaError("Tool input schema is nested too deeply.")
        budget[0] -= 1
        if budget[0] < 0:
            raise SchemaError("Tool input schema contains too many definitions.")
        if not isinstance(rule, dict):
            raise SchemaError("Every schema definition must be a JSON object.")
        unknown = set(rule) - _SUPPORTED_KEYS
        if unknown:
            raise SchemaError(
                f"Unsupported JSON Schema keyword: {sorted(unknown)[0]}. "
                "The tool cannot be enabled safely."
            )
        dialect = rule.get("$schema")
        if dialect is not None and dialect not in {
            "https://json-schema.org/draft/2020-12/schema",
            "https://json-schema.org/draft/2020-12/schema#",
        }:
            raise SchemaError("Only JSON Schema 2020-12 input schemas are supported.")
        expected = rule.get("type")
        if root and expected != "object":
            raise SchemaError(f"MCP tool {root_keyword} must have type 'object'.")
        if expected is not None and expected not in _TYPES:
            raise SchemaError("Tool input schema contains an unsupported type.")

        properties = rule.get("properties", {})
        if not isinstance(properties, dict) or len(properties) > MAX_PROPERTIES:
            raise SchemaError("Tool input schema has invalid or too many properties.")
        if any(not isinstance(name, str) or not name or len(name) > 200 for name in properties):
            raise SchemaError("Tool input schema contains an invalid property name.")
        required = rule.get("required", [])
        if (
            not isinstance(required, list)
            or len(required) > MAX_PROPERTIES
            or any(not isinstance(name, str) for name in required)
            or len(set(required)) != len(required)
            or not set(required).issubset(properties)
        ):
            raise SchemaError("Tool input schema has an invalid required-property list.")
        additional = rule.get("additionalProperties", True)
        if not isinstance(additional, bool):
            raise SchemaError("Schema-valued additionalProperties is not supported.")
        for name, child in properties.items():
            if not isinstance(child, dict):
                raise SchemaError(f"Schema for property '{name}' must be an object.")
            visit(child, depth + 1)

        if "items" in rule:
            if expected != "array" or not isinstance(rule["items"], dict):
                raise SchemaError("Array items must be one supported schema object.")
            visit(rule["items"], depth + 1)
        if expected == "array" or "minItems" in rule or "maxItems" in rule:
            minimum = rule.get("minItems", 0)
            maximum = rule.get("maxItems", MAX_ARRAY_ITEMS)
            if not _integer(minimum) or not _integer(maximum) or not 0 <= minimum <= maximum:
                raise SchemaError("Tool input schema has invalid array bounds.")
        if expected == "string" or "minLength" in rule or "maxLength" in rule:
            minimum = rule.get("minLength", 0)
            maximum = rule.get("maxLength", MAX_STRING_LENGTH)
            if not _integer(minimum) or not _integer(maximum) or not 0 <= minimum <= maximum:
                raise SchemaError("Tool input schema has invalid string bounds.")
        if "minimum" in rule or "maximum" in rule:
            minimum = rule.get("minimum")
            maximum = rule.get("maximum")
            if ("minimum" in rule and not _number(minimum)) or ("maximum" in rule and not _number(maximum)):
                raise SchemaError("Tool input schema has invalid numeric bounds.")
            if minimum is not None and maximum is not None and minimum > maximum:
                raise SchemaError("Tool input schema has contradictory numeric bounds.")
        if "enum" in rule:
            choices = rule["enum"]
            if not isinstance(choices, list) or not 1 <= len(choices) <= 100:
                raise SchemaError("Tool input schema has an invalid enum.")
            try:
                encoded_choices = [_canonical(choice) for choice in choices]
            except (TypeError, ValueError) as exc:
                raise SchemaError("Tool input schema enum must contain finite JSON values.") from exc
            if len(set(encoded_choices)) != len(encoded_choices):
                raise SchemaError("Tool input schema enum contains duplicate values.")

    visit(schema, 0, root=True)


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    """Validate arguments against the same supported subset."""
    if not isinstance(arguments, dict) or any(not isinstance(key, str) for key in arguments):
        raise SchemaError("Tool arguments must be a JSON object with string keys.")

    def canonical(value: Any) -> str:
        try:
            return _canonical(value)
        except (TypeError, ValueError) as exc:
            raise SchemaError("Tool arguments must contain finite JSON values.") from exc

    def visit(rule: dict[str, Any], value: Any, path: str, depth: int) -> None:
        if depth > MAX_SCHEMA_DEPTH:
            raise SchemaError("Tool arguments are nested too deeply.")
        canonical(value)
        expected = rule.get("type")
        valid = True
        if expected == "object":
            valid = isinstance(value, dict)
        elif expected == "array":
            valid = isinstance(value, list)
        elif expected == "string":
            valid = isinstance(value, str)
        elif expected == "integer":
            valid = _integer(value)
        elif expected == "number":
            valid = _number(value)
        elif expected == "boolean":
            valid = isinstance(value, bool)
        elif expected == "null":
            valid = value is None
        if not valid:
            raise SchemaError(f"Argument '{path}' must be {expected}.")

        if "enum" in rule and canonical(value) not in {canonical(choice) for choice in rule["enum"]}:
            raise SchemaError(f"Argument '{path}' is outside its allowed values.")
        if isinstance(value, str):
            if len(value) > MAX_STRING_LENGTH:
                raise SchemaError(f"Argument '{path}' is too long.")
            if len(value) < int(rule.get("minLength", 0)):
                raise SchemaError(f"Argument '{path}' is shorter than its minimum.")
            if "maxLength" in rule and len(value) > int(rule["maxLength"]):
                raise SchemaError(f"Argument '{path}' exceeds its maximum length.")
        if _number(value) and expected in {"integer", "number"}:
            if "minimum" in rule and value < rule["minimum"]:
                raise SchemaError(f"Argument '{path}' is below its minimum.")
            if "maximum" in rule and value > rule["maximum"]:
                raise SchemaError(f"Argument '{path}' exceeds its maximum.")
        if isinstance(value, list):
            if len(value) > min(MAX_ARRAY_ITEMS, int(rule.get("maxItems", MAX_ARRAY_ITEMS))):
                raise SchemaError(f"Argument '{path}' has too many items.")
            if len(value) < int(rule.get("minItems", 0)):
                raise SchemaError(f"Argument '{path}' has too few items.")
            item_rule = rule.get("items")
            if item_rule:
                for index, item in enumerate(value):
                    visit(item_rule, item, f"{path}[{index}]", depth + 1)
        if isinstance(value, dict):
            properties = rule.get("properties") or {}
            required = rule.get("required") or []
            missing = [f"{path}.{key}" if path else key for key in required if key not in value]
            if missing:
                raise SchemaError(f"Missing required arguments: {', '.join(missing)}")
            if rule.get("additionalProperties", True) is False:
                unknown = set(value) - set(properties)
                if unknown:
                    names = sorted(f"{path}.{key}" if path else key for key in unknown)
                    raise SchemaError(f"Unknown arguments: {', '.join(names)}")
            if len(value) > MAX_PROPERTIES:
                raise SchemaError(f"Argument '{path}' has too many properties.")
            for key, item in value.items():
                if key in properties:
                    visit(properties[key], item, f"{path}.{key}" if path else key, depth + 1)

    visit(schema, arguments, "", 0)
