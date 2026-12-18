from __future__ import annotations

import uuid
from typing import Any

from .base import ModelResponse, ProviderAdapter, ToolCall, normalize_usage


class AnthropicAdapter(ProviderAdapter):
    @property
    def headers(self) -> dict[str, str]:
        headers = super().headers
        headers["anthropic-version"] = "2023-06-01"
        if self.config.api_key:
            headers["x-api-key"] = self.config.api_key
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
        api_messages: list[dict[str, Any]] = []
        index = 0
        conversational = [m for m in messages if m["role"] != "system"]
        while index < len(conversational):
            message = conversational[index]
            role = message["role"]
            if role == "tool":
                blocks: list[dict[str, Any]] = []
                while index < len(conversational) and conversational[index]["role"] == "tool":
                    tool_message = conversational[index]
                    blocks.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_message.get("tool_call_id") or "",
                            "content": tool_message.get("content") or "",
                        }
                    )
                    index += 1
                api_messages.append({"role": "user", "content": blocks})
                continue
            if role == "assistant" and message.get("tool_calls"):
                blocks = []
                if message.get("content"):
                    blocks.append({"type": "text", "text": message["content"]})
                for call in message["tool_calls"]:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["name"],
                            "input": call.get("arguments") or {},
                        }
                    )
                api_messages.append({"role": "assistant", "content": blocks})
            else:
                api_messages.append(
                    {"role": "user" if role == "user" else "assistant", "content": message.get("content") or ""}
                )
            index += 1

        payload: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": 4096,
            "temperature": 0.4,
            "messages": api_messages,
        }
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = [
                {
                    "name": tool["name"],
                    "description": tool["description"],
                    "input_schema": tool["parameters"],
                }
                for tool in tools
            ]
        return f"{self.config.base_url.rstrip('/')}/v1/messages", payload

    def parse_response(self, data: dict[str, Any]) -> ModelResponse:
        text: list[str] = []
        calls: list[ToolCall] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text.append(block.get("text") or "")
            elif block.get("type") == "tool_use":
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or f"call_{uuid.uuid4().hex}"),
                        name=str(block.get("name") or ""),
                        arguments=block.get("input") or {},
                    )
                )
        return ModelResponse(
            content="".join(text),
            tool_calls=calls,
            usage=normalize_usage(data.get("usage")),
        )
