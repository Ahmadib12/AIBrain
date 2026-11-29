from __future__ import annotations

import time
import json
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


class GeminiAIProvider(AIProvider):
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        models: tuple[str, ...] = ("gemini-2.0-flash",),
        priority: int = 70,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("Gemini API key is required")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._models = tuple(dict.fromkeys(models))
        self._priority = priority
        self._timeout_seconds = timeout_seconds
        self._client = client

    @property
    def id(self) -> str:
        return "gemini"

    @property
    def name(self) -> str:
        return "Google Gemini"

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
        model_id = request.model or self._models[0]
        contents = [
            {
                "role": "user" if message.role in {"user", "system"} else "model",
                "parts": [{"text": message.content}],
            }
            for message in request.messages
        ]
        payload = {"contents": contents}
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        started = time.perf_counter()
        try:
            response = await client.post(
                f"{self._base_url}/models/{model_id}:generateContent",
                params={"key": self._api_key},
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
        try:
            content = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderUnavailableError(self.id, "Provider response was invalid") from exc
        usage = data.get("usageMetadata") or {}
        return ChatResponse(
            content=content,
            provider_id=self.id,
            model_id=model_id,
            latency_ms=(time.perf_counter() - started) * 1000,
            metadata={
                "usage": {
                    "input_tokens": int(usage.get("promptTokenCount", 0)),
                    "output_tokens": int(usage.get("candidatesTokenCount", 0)),
                    "total_tokens": int(usage.get("totalTokenCount", 0)),
                },
                "runtime": "gemini_api",
            },
        )

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamChunk]:
        model_id = request.model or self._models[0]
        contents = [
            {
                "role": "user" if message.role in {"user", "system"} else "model",
                "parts": [{"text": message.content}],
            }
            for message in request.messages
        ]
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        try:
            async with client.stream(
                "POST",
                f"{self._base_url}/models/{model_id}:streamGenerateContent",
                params={"key": self._api_key, "alt": "sse"},
                json={"contents": contents},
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
                        data = json.loads(data_text)
                        content = data["candidates"][0]["content"]["parts"][0]["text"]
                    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                        continue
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
                f"{self._base_url}/models",
                params={"key": self._api_key},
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
