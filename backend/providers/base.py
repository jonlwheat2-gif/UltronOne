from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..network import (
    NetworkPolicyError,
    PinnedHTTPTransport,
    validate_local_only_target,
    validate_outbound_url,
    validate_url_syntax,
)


class ProviderError(RuntimeError):
    """A safe, user-facing provider error."""


@dataclass(slots=True)
class ProviderConfig:
    id: str
    name: str
    kind: str
    base_url: str
    model: str
    api_key: str = ""
    allow_private_network: bool = False
    local_only: bool = False

    def validate(self) -> None:
        try:
            validate_url_syntax(self.base_url, allow_private=self.allow_private_network)
        except NetworkPolicyError as exc:
            raise ProviderError(str(exc)) from exc
        if not self.model.strip():
            raise ProviderError("A model name is required.")


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ModelResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


def normalize_usage(usage: dict[str, Any] | None) -> dict[str, int]:
    usage = usage or {}
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    total = int(usage.get("total_tokens") or prompt + completion)
    return {"input": prompt, "output": completion, "total": total}


def error_from_response(response: httpx.Response, provider_name: str) -> ProviderError:
    try:
        body = response.text.strip().replace("\n", " ")[:700]
    except Exception:
        body = ""
    suffix = f": {body}" if body else ""
    return ProviderError(f"{provider_name} returned HTTP {response.status_code}{suffix}")


class ProviderAdapter(ABC):
    def __init__(
        self,
        config: ProviderConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        config.validate()
        self.config = config
        self.transport = transport

    @property
    def headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json"}

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        timeout: float = 90,
    ) -> ModelResponse:
        url, payload = self.build_request(messages, tools)
        request_transport = self.transport
        if request_transport is None:
            try:
                target = await validate_outbound_url(
                    self.config.base_url,
                    allow_private=self.config.allow_private_network,
                )
                if self.config.local_only:
                    validate_local_only_target(target)
                request_transport = PinnedHTTPTransport(target)
            except NetworkPolicyError as exc:
                raise ProviderError(str(exc)) from exc
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                headers=self.headers,
                transport=request_transport,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = await client.post(url, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ProviderError(
                f"Could not reach {self.config.name} at {self.config.base_url}. "
                "Check the URL and that the provider is running."
            ) from exc
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.config.name} timed out. Try again or choose another model.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.config.name} network error: {exc}") from exc

        if response.status_code >= 400:
            raise error_from_response(response, self.config.name)
        try:
            return self.parse_response(response.json())
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"{self.config.name} returned an unexpected response shape.") from exc

    @abstractmethod
    def build_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def parse_response(self, data: dict[str, Any]) -> ModelResponse:
        raise NotImplementedError
