from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..model_content import without_model_reasoning
from ..redaction import redact_text
from ..network import (
    NetworkPolicyError,
    PinnedHTTPTransport,
    validate_local_only_target,
    validate_outbound_url,
    validate_url_syntax,
)


class ProviderError(RuntimeError):
    """A safe, user-facing provider error."""


def normalize_ollama_base_url(value: str) -> str:
    """Accept Ollama's short host forms for this project's `/v1` adapter.

    Full ordinary URLs are preserved. Short forms receive HTTP, port 11434, and
    `/v1`; unspecified bind addresses become loopback clients rather than connection
    targets. Existing URL validation still rejects credentials, queries, bad ports,
    and unsafe destinations after this syntactic normalization.
    """
    raw = (value or "").strip().rstrip("/")
    if not raw:
        raise ProviderError("A provider base URL is required.")
    short = "://" not in raw
    if short and raw.startswith(":"):
        raw = f"localhost{raw}"
    candidate = f"http://{raw}" if short else raw
    try:
        parsed = urlsplit(candidate)
        # A full ordinary URL is returned untouched apart from surrounding space
        # and trailing slashes; validate() remains the authority on its safety.
        if not short and (parsed.hostname or "").lower() not in {"0.0.0.0", "::"}:
            return raw
        port = parsed.port or 11434
    except ValueError as exc:
        raise ProviderError("Provider URL has an invalid port or structure.") from exc
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
        raise ProviderError("Provider base URL cannot contain credentials, a query, or a fragment.")
    hostname = (parsed.hostname or "").lower()
    if hostname == "0.0.0.0":
        hostname = "127.0.0.1"
    elif hostname == "::":
        hostname = "::1"
    if ":" in hostname:
        hostname = f"[{hostname}]"
    path = parsed.path.rstrip("/") or "/v1"
    return urlunsplit(("http" if short else parsed.scheme, f"{hostname}:{port}", path, "", ""))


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
        if self.kind == "ollama":
            self.base_url = normalize_ollama_base_url(self.base_url)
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


def error_from_response(
    response: httpx.Response,
    provider_name: str,
    *,
    secret_values: tuple[str, ...] = (),
) -> ProviderError:
    try:
        body = redact_text(
            response.text.strip().replace("\n", " "),
            secret_values=secret_values,
            maximum=700,
        )
    except Exception:
        body = ""
    suffix = f": {body}" if body else ""
    message = f"{provider_name} returned HTTP {response.status_code}{suffix}"
    return ProviderError(redact_text(message, secret_values=secret_values, maximum=1200))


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
            message = redact_text(
                f"{self.config.name} network error: {exc}",
                secret_values=(self.config.api_key,),
                maximum=1200,
            )
            raise ProviderError(message) from exc

        if response.status_code >= 400:
            raise error_from_response(
                response,
                self.config.name,
                secret_values=(self.config.api_key,),
            )
        try:
            parsed = self.parse_response(response.json())
            parsed.content = without_model_reasoning(parsed.content)
            return parsed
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
