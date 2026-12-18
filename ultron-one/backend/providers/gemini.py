from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import quote

from .base import ModelResponse, ProviderAdapter, ToolCall, normalize_usage


def gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert the small JSON-schema subset used by tools to Gemini schema."""
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key in {"additionalProperties", "$schema"}:
            continue
        if key == "type" and isinstance(value, str):
            result[key] = value.upper()
        elif isinstance(value, dict):
            result[key] = gemini_schema(value)
        elif isinstance(value, list):
            result[key] = [gemini_schema(v) if isinstance(v, dict) else v for v in value]
        else:
            result[key] = value
    return result


class GeminiAdapter(ProviderAdapter):
    @property
    def headers(self) -> dict[str, str]:
        headers = super().headers
        if self.config.api_key:
            headers["x-goog-api-key"] = self.config.api_key
        return headers

    def build_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any]]:
        system = "\n\n".join(
            str(message.get("content") or "")
            for message in messages
            if message["role"] == "system"
        )
        contents: list[dict[str, Any]] = []
        conversational = [m for m in messages if m["role"] != "system"]
        index = 0
        while index < len(conversational):
            message = conversational[index]
            role = message["role"]
            if role == "tool":
                parts: list[dict[str, Any]] = []
                while index < len(conversational) and conversational[index]["role"] == "tool":
                    tool_message = conversational[index]
                    parts.append(
                        {
                            "functionResponse": {
                                "name": tool_message.get("name") or "tool",
                                "response": {"result": tool_message.get("content") or ""},
                            }
                        }
                    )
                    index += 1
                contents.append({"role": "user", "parts": parts})
                continue
            if role == "assistant" and message.get("tool_calls"):
                parts = []
                if message.get("content"):
                    parts.append({"text": message["content"]})
                for call in message["tool_calls"]:
                    parts.append(
                        {
                            "functionCall": {
                                "name": call["name"],
                                "args": call.get("arguments") or {},
                            }
                        }
                    )
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append(
                    {
                        "role": "model" if role == "assistant" else "user",
                        "parts": [{"text": message.get("content") or ""}],
                    }
                )
            index += 1

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 4096},
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool["name"],
                            "description": tool["description"],
                            "parameters": gemini_schema(tool["parameters"]),
                        }
                        for tool in tools
                    ]
                }
            ]
        model = self.config.model.removeprefix("models/")
        url = (
            f"{self.config.base_url.rstrip('/')}/models/"
            f"{quote(model, safe='')}:generateContent"
        )
        return url, payload

    def parse_response(self, data: dict[str, Any]) -> ModelResponse:
        candidates = data.get("candidates") or []
        if not candidates:
            feedback = data.get("promptFeedback") or {}
            reason = feedback.get("blockReason")
            if reason:
                raise ValueError(f"Gemini blocked the request: {reason}")
            raise ValueError("Gemini returned no candidates")
        text: list[str] = []
        calls: list[ToolCall] = []
        for part in candidates[0].get("content", {}).get("parts") or []:
            if part.get("text"):
                text.append(part["text"])
            call = part.get("functionCall")
            if call:
                calls.append(
                    ToolCall(
                        id=str(call.get("id") or f"call_{uuid.uuid4().hex}"),
                        name=str(call.get("name") or ""),
                        arguments=call.get("args") or {},
                    )
                )
        usage = data.get("usageMetadata") or {}
        normalized = {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0),
            "total_tokens": usage.get("totalTokenCount", 0),
        }
        return ModelResponse(content="".join(text), tool_calls=calls, usage=normalize_usage(normalized))
