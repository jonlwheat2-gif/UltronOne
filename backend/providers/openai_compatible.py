from __future__ import annotations

import json
import uuid
from typing import Any

from .base import ModelResponse, ProviderAdapter, ToolCall, normalize_usage


class OpenAICompatibleAdapter(ProviderAdapter):
    """Adapter for OpenAI, OpenRouter, Groq, DeepSeek, Ollama, LM Studio,
    vLLM, and other servers implementing /chat/completions."""

    @property
    def headers(self) -> dict[str, str]:
        headers = super().headers
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def build_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any]]:
        api_messages: list[dict[str, Any]] = []
        for message in messages:
            item: dict[str, Any] = {
                "role": message["role"],
                "content": message.get("content") or "",
            }
            if message.get("name"):
                item["name"] = message["name"]
            if message.get("tool_call_id"):
                item["tool_call_id"] = message["tool_call_id"]
            if message.get("tool_calls"):
                item["tool_calls"] = [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call.get("arguments") or {}),
                        },
                    }
                    for call in message["tool_calls"]
                ]
                if not item["content"]:
                    item["content"] = None
            api_messages.append(item)

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": api_messages,
            "temperature": 0.4,
            "max_tokens": 4096,
            "stream": False,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "parameters": tool["parameters"],
                    },
                }
                for tool in tools
            ]
            payload["tool_choice"] = "auto"
        url = f"{self.config.base_url.rstrip('/')}/chat/completions"
        return url, payload

    def parse_response(self, data: dict[str, Any]) -> ModelResponse:
        message = data["choices"][0]["message"]
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        calls: list[ToolCall] = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            raw_arguments = function.get("arguments") or {}
            if isinstance(raw_arguments, str):
                try:
                    arguments = json.loads(raw_arguments) if raw_arguments.strip() else {}
                except json.JSONDecodeError:
                    arguments = {"_raw": raw_arguments}
            elif isinstance(raw_arguments, dict):
                arguments = raw_arguments
            else:
                arguments = {}
            calls.append(
                ToolCall(
                    id=str(call.get("id") or f"call_{uuid.uuid4().hex}"),
                    name=str(function.get("name") or ""),
                    arguments=arguments,
                )
            )
        return ModelResponse(
            content=str(content),
            tool_calls=calls,
            usage=normalize_usage(data.get("usage")),
        )
