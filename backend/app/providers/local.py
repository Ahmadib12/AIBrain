import time
import json
from collections.abc import AsyncIterator

import httpx

from backend.app.providers.errors import (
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


class LocalAIProvider(AIProvider):
    """OpenAI-compatible local runtime adapter (Ollama or compatible servers)."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:11434/v1",
        models: tuple[str, ...] = (),
        enabled: bool = False,
        timeout_seconds: float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._models = tuple(dict.fromkeys(models))
        self._enabled = enabled
        self._timeout_seconds = timeout_seconds
        self._client = client

    @property
    def id(self) -> str:
        return "local"

    @property
    def name(self) -> str:
        return "Local model runtime"

    @property
    def priority(self) -> int:
        return 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    @property
    def capabilities(self) -> tuple[str, ...]:
        return ("text_generation", "chat_completion", "streaming", "local_inference")

    async def generate(self, request: ChatRequest) -> ChatResponse:
        if not self._models:
            raise ProviderUnavailableError(
                self.id,
                "No local model runtime is configured",
            )
        model_id = request.model or self._models[0]
        if model_id not in self._models:
            raise ProviderUnavailableError(
                self.id,
                "Requested local model is not configured",
            )
        payload = {
            "model": model_id,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "stream": False,
        }
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        started = time.perf_counter()
        try:
            response = await client.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(self.id) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(self.id, "Local runtime unavailable") from exc
        finally:
            if close:
                await client.aclose()
        if response.status_code >= 400:
            raise ProviderUnavailableError(self.id, "Local runtime returned an error")
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return ChatResponse(
            content=content,
            provider_id=self.id,
            model_id=model_id,
            latency_ms=(time.perf_counter() - started) * 1000,
            metadata={
                "usage": {
                    "input_tokens": int(usage.get("prompt_tokens", 0)),
                    "output_tokens": int(usage.get("completion_tokens", 0)),
                    "total_tokens": int(usage.get("total_tokens", 0)),
                },
                "runtime": "local_http",
                "offline": True,
            },
        )

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamChunk]:
        if not self._models:
            raise ProviderUnavailableError(
                self.id,
                "No local model runtime is configured",
            )
        model_id = request.model or self._models[0]
        payload = {
            "model": model_id,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "stream": True,
        }
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        try:
            async with client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                json=payload,
                timeout=self._timeout_seconds,
            ) as response:
                if response.status_code >= 400:
                    raise ProviderUnavailableError(self.id, "Local streaming failed")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_text = line[5:].strip()
                    if not data_text or data_text == "[DONE]":
                        continue
                    try:
                        data = json.loads(data_text)
                        content = data["choices"][0].get("delta", {}).get("content", "")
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
            raise ProviderUnavailableError(self.id, "Local streaming failed") from exc
        finally:
            if close:
                await client.aclose()

    async def health_check(self) -> ProviderHealth:
        client = self._client or httpx.AsyncClient(timeout=self._timeout_seconds)
        close = self._client is None
        try:
            response = await client.get(
                f"{self._base_url}/models",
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
        return ProviderHealth(
            provider_id=self.id,
            availability=availability,
        )
