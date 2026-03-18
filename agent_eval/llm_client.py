"""LLM Client — extracted from Neptune, stripped of Langfuse dependencies.

Supports OpenAI Responses API + Chat Completions API.
aiohttp native with connection pooling, retry, and structured output.
"""

from __future__ import annotations

import asyncio
import inspect

import os
import socket
from time import perf_counter
from typing import TYPE_CHECKING, Any

import aiohttp
import msgspec

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_NETWORK_ERRORS = (aiohttp.ClientError, ConnectionError, BrokenPipeError, OSError)


class LLMAPIError(Exception):
    def __init__(self, message: str, status_code: int = 0, provider: str = ""):
        self.message = message
        self.status_code = status_code
        self.provider = provider
        super().__init__(f"{provider} [{status_code}]: {message}")


# ── Schema helpers ──


def fix_schema_msgspec(schema_cls: type[msgspec.Struct]) -> dict[str, Any]:
    """Convert msgspec.Struct to OpenAI Structured Outputs strict mode JSON Schema."""
    raw_schema = msgspec.json.schema(schema_cls)
    defs = raw_schema.get("$defs", {})

    def resolve_refs(obj: Any) -> Any:
        if isinstance(obj, dict):
            if "$ref" in obj:
                ref_name = obj["$ref"].split("/")[-1]
                return resolve_refs(defs[ref_name])
            return {k: resolve_refs(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [resolve_refs(i) for i in obj]
        return obj

    resolved = resolve_refs(defs.get(schema_cls.__name__, raw_schema))

    def sanitize(obj: Any) -> Any:
        if not isinstance(obj, dict):
            return obj
        for key in ("title", "$defs", "$ref"):
            obj.pop(key, None)
        if obj.get("type") == "object":
            props = obj.get("properties", {})
            if "required" not in obj:
                obj["required"] = list(props.keys())
            obj["additionalProperties"] = False
            for v in props.values():
                sanitize(v)
        elif obj.get("type") == "array" and "items" in obj:
            sanitize(obj["items"])
        return obj

    return sanitize(resolved)




# ── LLM Client ──


class LLMClient:
    """aiohttp-based LLM client supporting OpenAI / Azure / OpenRouter."""

    __slots__ = ("_connector", "_session", "_timeout", "api_key", "base_url", "headers", "model", "provider", "_api_version")

    def __init__(
        self,
        provider: str = "openai",
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: aiohttp.ClientTimeout | None = None,
    ):
        if provider == "openai":
            self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
            self.base_url = base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
            self.model = model or os.getenv("OPENAI_MODEL", "gpt-4.1")
        elif provider == "azure":
            self.api_key = api_key or os.getenv("AZURE_API_KEY", "")
            self.base_url = (base_url or os.getenv("AZURE_BASE_URL", "")).rstrip("/")
            self.model = model or os.getenv("AZURE_MODEL_NAME", "gpt-4.1")
        else:
            raise ValueError(f"Unsupported provider: {provider}")

        if not self.api_key:
            raise ValueError(f"{provider} API key missing")

        is_apim = self.base_url and "apim" in self.base_url.lower()
        if is_apim:
            self.headers = {"Ocp-Apim-Subscription-Key": self.api_key, "Content-Type": "application/json"}
            self._api_version = None
        elif provider == "azure":
            self.headers = {"api-key": self.api_key, "Content-Type": "application/json"}
            self._api_version = os.getenv("AZURE_API_VERSION", "2024-10-21")
        else:
            self.headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
            self._api_version = None

        self.provider = provider
        self._connector: aiohttp.TCPConnector | None = None
        self._session: aiohttp.ClientSession | None = None
        self._timeout = timeout

    def _url(self, path: str) -> str:
        if self._api_version:
            sep = "&" if "?" in path else "?"
            return f"{self.base_url}{path}{sep}api-version={self._api_version}"
        return f"{self.base_url}{path}"

    def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            if self._connector is None or self._connector.closed:
                self._connector = aiohttp.TCPConnector(
                    family=socket.AF_INET,
                    limit=100,
                    limit_per_host=30,
                    keepalive_timeout=30,
                    ttl_dns_cache=300,
                    use_dns_cache=True,
                )
            timeout = self._timeout or aiohttp.ClientTimeout(total=600, connect=60, sock_read=180)
            self._session = aiohttp.ClientSession(
                connector=self._connector,
                timeout=timeout,
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def __aenter__(self) -> LLMClient:
        self._ensure_session()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # ── Core retry logic ──

    async def _request_with_retry(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: str,
        payload: dict,
        *,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        retry_delays = [0.2, 0.5, 1.0]
        for attempt in range(max_retries + 1):
            try:
                t0 = perf_counter()
                async with session.request(method, url, headers=self.headers, json=payload) as resp:
                    if resp.status == 200:
                        return await resp.json()
                    error_text = await resp.text()
                    if attempt < max_retries and resp.status in _RETRYABLE_STATUS:
                        await asyncio.sleep(retry_delays[min(attempt, len(retry_delays) - 1)])
                        continue
                    raise LLMAPIError(message=error_text, status_code=resp.status, provider=self.provider)
            except _NETWORK_ERRORS as e:
                if attempt < max_retries:
                    await asyncio.sleep(retry_delays[min(attempt, len(retry_delays) - 1)])
                    continue
                raise LLMAPIError(message=f"Network error: {type(e).__name__}: {e}", status_code=0, provider=self.provider) from e
        raise LLMAPIError(message="All retries exhausted", status_code=0, provider=self.provider)

    # ── Response format builder ──

    @staticmethod
    def _build_response_format(response_format: type[msgspec.Struct] | dict | None) -> dict | None:
        if response_format is None:
            return None
        if isinstance(response_format, dict):
            return {"format": response_format}
        if isinstance(response_format, type) and issubclass(response_format, msgspec.Struct):
            schema = fix_schema_msgspec(response_format)
            return {"format": {"name": response_format.__name__, "type": "json_schema", "schema": schema}}
        raise TypeError(f"Unsupported response_format type: {type(response_format)}")

    # ── Responses API ──

    async def response_api(
        self,
        input: str | list[dict],  # noqa: A002
        *,
        response_format: type[msgspec.Struct] | dict | None = None,
        temperature: float | None = None,
        top_p: float | None = 0.3,
        max_output_tokens: int | None = None,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        instructions: str | None = None,
        previous_response_id: str | None = None,
        store: bool = False,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Responses API (non-streaming)."""
        session = self._ensure_session()
        payload: dict[str, Any] = {
            "model": model or self.model,
            "input": input,
            "truncation": "auto",
        }
        optional: dict[str, Any] = {
            "max_output_tokens": max_output_tokens,
            "tools": tools,
            "tool_choice": tool_choice if tools else None,
            "instructions": instructions,
        }
        payload |= {k: v for k, v in optional.items() if v}
        if tools:
            payload["parallel_tool_calls"] = True

        # sampling
        _model = model or self.model
        _is_reasoning = _model.startswith(("o1", "o3", "o4")) or _model in ("gpt-5-mini",)
        if not _is_reasoning:
            payload["top_p" if top_p is not None else "temperature"] = top_p if top_p is not None else temperature

        if previous_response_id:
            payload["previous_response_id"] = previous_response_id
            payload["store"] = True
        elif store:
            payload["store"] = True

        if fmt := self._build_response_format(response_format):
            payload["text"] = fmt

        return await self._request_with_retry(session, "POST", self._url("/responses"), payload)

    # ── Chat Completions API ──

    async def chat_completion(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        response_format: type[msgspec.Struct] | dict | None = None,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Chat Completions API (non-streaming)."""
        session = self._ensure_session()
        model_name = model or self.model
        payload: dict[str, Any] = {"model": model_name, "messages": messages}
        if not model_name.startswith("gpt-5"):
            payload["temperature"] = temperature
        if response_format:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": response_format.__name__, "schema": response_format.model_json_schema()},
            }
        if tools:
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice
        if max_tokens:
            payload["max_tokens"] = max_tokens
        return await self._request_with_retry(session, "POST", self._url("/chat/completions"), payload)

    # ── Helper: extract text from Responses API output ──

    @staticmethod
    def extract_text(response: dict) -> str:
        """Extract text content from Responses API response."""
        for item in response.get("output", []):
            if item.get("type") == "message":
                for content in item.get("content", []):
                    if content.get("type") in ("text", "output_text"):
                        return content.get("text", "")
        return ""

    @staticmethod
    def extract_usage(response: dict) -> dict[str, int]:
        """Extract usage dict from Responses API response."""
        usage = response.get("usage", {})
        return {
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "cached_tokens": usage.get("input_tokens_details", {}).get("cached_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
        }
