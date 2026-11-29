from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from backend.app.providers.catalog import (
    InferenceRuntime,
    ModelCapability,
    ModelDescriptor,
    ModelFamily,
)
from backend.app.providers.errors import (
    InvalidProviderRequestError,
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


class OpenAICompatibleProvider(AIProvider):
    """Adapter for OpenAI, Groq, and OpenAI-compatible local runtimes."""

    def __init__(
        self,
        *,
        provider_id: str,
        name: str,
        base_url: str,
        api_key: str | None,
        models: tuple[str, ...],
        family_by_model: dict[str, ModelFamily],
        runtime: InferenceRuntime,
        priority: int = 100,
        enabled: bool = True,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not provider_id or len(provider_id) > 100:
            raise ValueError("Provider ID is invalid")
        if not 1 <= priority <= 1000:
            raise ValueError("Provider priority is invalid")
        if timeout_seconds <= 0:
            raise ValueError("Provider timeout is invalid")
        self._id = provider_id
        self._name = name
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._models = tuple(dict.fromkeys(models))
        self._family_by_model = dict(family_by_model)
        self._runtime = runtime
        self._priority = priority
        self._enabled = enabled and bool(api_key) if provider_id != "local" else enabled
        self._timeout_seconds = timeout_seconds
        self._client = client

    @property
    def id(self) -> str:
        return self._id

    @property
    def name(self) -> str:
        return self._name

    @property
    def priority(self) -> int:
        return self._priority

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    @property
    def capabilities(self) -> tuple[str, ...]:
        return ("text_generation", "chat_completion", "streaming")

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _payload(self, request: ChatRequest, *, stream: bool) -> dict[str, Any]:
        model_id = request.model or (self._models[0] if self._models else "")
        if model_id not in self._models:
            raise InvalidProviderRequestError(
                self.id,
                f"Unknown model '{model_id}'",
            )
        return {
            "model": model_id,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "stream": stream,
        }

    async def _client_context(self) -> tuple[httpx.AsyncClient, bool]:
        if self._client is not None:
            return self._client, False
        return httpx.AsyncClient(timeout=self._timeout_seconds), True

    async def generate(self, request: ChatRequest) -> ChatResponse:
        started = time.perf_counter()
        client, close = await self._client_context()
        try:
            response = await client.post(
                f"{self._base_url}/chat/completions",
                headers=self._headers(),
                json=self._payload(request, stream=False),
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
            retry_after = response.headers.get("retry-after")
            try:
                retry_after_seconds = float(retry_after) if retry_after else None
            except ValueError:
                retry_after_seconds = None
            raise ProviderRateLimitError(
                self.id,
                retry_after_seconds=retry_after_seconds,
            )
        if response.status_code >= 400:
            raise ProviderUnavailableError(self.id, "Provider returned an error")
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise ProviderUnavailableError(self.id, "Provider response was invalid") from exc

        model_id = request.model or self._models[0]
        latency_ms = (time.perf_counter() - started) * 1000
        metadata = {
            "usage": {
                "input_tokens": int(usage.get("prompt_tokens", 0)),
                "output_tokens": int(usage.get("completion_tokens", 0)),
                "total_tokens": int(usage.get("total_tokens", 0)),
            },
            "runtime": self._runtime.value,
        }
        return ChatResponse(
            content=content,
            provider_id=self.id,
            model_id=model_id,
            latency_ms=latency_ms,
            metadata=metadata,
        )

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamChunk]:
        client, close = await self._client_context()
        try:
            async with client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                headers=self._headers(),
                json=self._payload(request, stream=True),
                timeout=self._timeout_seconds,
            ) as response:
                if response.status_code == 429:
                    raise ProviderRateLimitError(self.id)
                if response.status_code >= 400:
                    raise ProviderUnavailableError(self.id, "Provider returned an error")
                model_id = request.model or self._models[0]
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_text = line[5:].strip()
                    if not data_text or data_text == "[DONE]":
                        yield StreamChunk(
                            provider_id=self.id,
                            model_id=model_id,
                            done=True,
                        )
                        continue
                    try:
                        data = json.loads(data_text)
                        delta = data["choices"][0].get("delta") or {}
                        content = delta.get("content") or ""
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
        client, close = await self._client_context()
        try:
            response = await client.get(
                f"{self._base_url}/models",
                headers=self._headers(),
                timeout=min(self._timeout_seconds, 5.0),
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
        return ProviderHealth(
            provider_id=self.id,
            availability=availability,
        )

    def catalog_descriptors(self) -> tuple[ModelDescriptor, ...]:
        common = (
            ModelCapability.TEXT_GENERATION,
            ModelCapability.CHAT_COMPLETION,
            ModelCapability.STREAMING,
        )
        return tuple(
            ModelDescriptor(
                model_id=model_id,
                family=self._family_by_model.get(model_id, ModelFamily.OTHER),
                runtime=self._runtime,
                provider_id=self.id,
                capabilities=frozenset(common),
            )
            for model_id in self._models
        )
