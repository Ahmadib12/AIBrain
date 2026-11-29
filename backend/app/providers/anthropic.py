from __future__ import annotations

import time
from collections.abc import AsyncIterator

import httpx

from backend.app.providers.errors import (
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from backend.app.providers.interface import AIProvider
from backend.app.providers.schemas import (
    ChatRequest,
    ChatResponse,
    ProviderAvailability,
    ProviderHealth,
    StreamChunk,
)


class AnthropicAIProvider(AIProvider):
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        models: tuple[str, ...] = ("claude-3-5-haiku-latest",),
        priority: int = 80,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("Anthropic API key is required")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._models = tuple(dict.fromkeys(models))
        self._priority = priority
        self._timeout_seconds = timeout_seconds
        self._client = client

    @property
    def id(self) -> str:
        return "anthropic"

    @property
    def name(self) -> str:
        return "Anthropic Claude"

    @property
    def priority(self) -> int:
        return self._priority

    @property
    def enabled(self) -> bool:
        return bool(self._api_key)

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    @property
    def capabilities(self) -> tuple[str, ...]:
        return ("text_generation", "chat_completion", "streaming")

    async def generate(self, request: ChatRequest) -> ChatResponse:
        system_parts = [
            message.content for message in request.messages if message.role == "system"
        ]
        messages = [
            {"role": message.role, "content": message.content}
            for message in request.messages
            if message.role in {"user", "assistant"}
        ]
        model_id = request.model or self._models[0]
        payload = {
            "model": model_id,
            "messages": messages,
            "max_tokens": 4096,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        started = time.perf_counter()
        try:
            response = await client.post(
                f"{self._base_url}/v1/messages",
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(self.id) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(self.id, "Provider request failed") from exc
        finally:
            if close:
                await client.aclose()
        if response.status_code == 429:
            raise ProviderRateLimitError(self.id)
        if response.status_code >= 400:
            raise ProviderUnavailableError(self.id, "Provider returned an error")
        data = response.json()
        content = "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        usage = data.get("usage") or {}
        return ChatResponse(
            content=content,
            provider_id=self.id,
            model_id=model_id,
            latency_ms=(time.perf_counter() - started) * 1000,
            metadata={
                "usage": {
                    "input_tokens": int(usage.get("input_tokens", 0)),
                    "output_tokens": int(usage.get("output_tokens", 0)),
                    "total_tokens": int(usage.get("input_tokens", 0))
                    + int(usage.get("output_tokens", 0)),
                },
                "runtime": "anthropic_api",
            },
        )

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamChunk]:
        model_id = request.model or self._models[0]
        system_parts = [
            message.content for message in request.messages if message.role == "system"
        ]
        messages = [
            {"role": message.role, "content": message.content}
            for message in request.messages
            if message.role in {"user", "assistant"}
        ]
        payload = {
            "model": model_id,
            "messages": messages,
            "max_tokens": 4096,
            "stream": True,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        try:
            async with client.stream(
                "POST",
                f"{self._base_url}/v1/messages",
                headers={
                    "x-api-key": self._api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json=payload,
                timeout=self._timeout_seconds,
            ) as response:
                if response.status_code == 429:
                    raise ProviderRateLimitError(self.id)
                if response.status_code >= 400:
                    raise ProviderUnavailableError(self.id, "Provider streaming failed")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_text = line[5:].strip()
                    if not data_text:
                        continue
                    try:
                        data = httpx.Response(200, content=data_text).json()
                    except Exception:
                        continue
                    if data.get("type") == "content_block_delta":
                        content = data.get("delta", {}).get("text", "")
                        if content:
                            yield StreamChunk(
                                content=content,
                                provider_id=self.id,
                                model_id=model_id,
                            )
                yield StreamChunk(
                    provider_id=self.id,
                    model_id=model_id,
                    done=True,
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(self.id) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(self.id, "Provider streaming failed") from exc
        finally:
            if close:
                await client.aclose()

    async def health_check(self) -> ProviderHealth:
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        try:
            response = await client.get(
                f"{self._base_url}/v1/models",
                headers={"x-api-key": self._api_key, "anthropic-version": "2023-06-01"},
                timeout=min(self._timeout_seconds, 5),
            )
            availability = (
                ProviderAvailability.AVAILABLE
                if response.status_code < 400
                else ProviderAvailability.UNAVAILABLE
            )
        except (httpx.TimeoutException, httpx.HTTPError):
            availability = ProviderAvailability.UNAVAILABLE
        finally:
            if close:
                await client.aclose()
        return ProviderHealth(provider_id=self.id, availability=availability)
