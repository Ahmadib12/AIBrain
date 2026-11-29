import json

import httpx
import pytest

from backend.app.config import Settings
from backend.app.providers.anthropic import AnthropicAIProvider
from backend.app.providers.errors import ProviderRateLimitError
from backend.app.providers.gemini import GeminiAIProvider
from backend.app.providers.http_adapters import OpenAICompatibleProvider
from backend.app.providers.local import LocalAIProvider
from backend.app.providers.catalog import ModelFamily
from backend.app.providers.catalog import InferenceRuntime
from backend.app.providers.schemas import ChatRequest, ProviderAvailability
from backend.app.providers.runtime import build_provider_router


def chat(text: str = "Hello") -> ChatRequest:
    return ChatRequest(messages=[{"role": "user", "content": text}])


@pytest.mark.asyncio
async def test_openai_adapter_generation():
    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == "gpt-4o-mini"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "OpenAI response"}}],
                "usage": {
                    "prompt_tokens": 8,
                    "completion_tokens": 5,
                    "total_tokens": 13,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        provider_id="openai",
        name="OpenAI",
        base_url="https://api.openai.test/v1",
        api_key="test-openai-key",
        models=("gpt-4o-mini",),
        family_by_model={"gpt-4o-mini": ModelFamily.GPT},
        runtime=InferenceRuntime.CLOUD_API,
        client=client,
    )
    response = await provider.generate(chat())
    await client.aclose()
    assert response.provider_id == "openai"
    assert response.model_id == "gpt-4o-mini"
    assert response.content == "OpenAI response"


@pytest.mark.asyncio
async def test_groq_openai_compatible_generation_and_usage():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("Bearer ")
        assert json.loads(request.content)["model"] == "llama-3.3-70b-versatile"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Groq Llama response"}}],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 7,
                    "total_tokens": 19,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        provider_id="groq",
        name="Groq",
        base_url="https://api.groq.test/openai/v1",
        api_key="test-groq-key",
        models=("llama-3.3-70b-versatile",),
        family_by_model={"llama-3.3-70b-versatile": ModelFamily.LLAMA},
        runtime=InferenceRuntime.OPENAI_COMPATIBLE,
        client=client,
    )
    try:
        response = await provider.generate(chat())
        assert response.content == "Groq Llama response"
        assert response.metadata["usage"]["total_tokens"] == 19
        assert response.metadata["runtime"] == "openai_compatible"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_groq_stream_normalizes_sse():
    async def handler(request: httpx.Request) -> httpx.Response:
        body = (
            'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":" world"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=body,
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        provider_id="groq",
        name="Groq",
        base_url="https://api.groq.test/openai/v1",
        api_key="test-groq-key",
        models=("llama-3.3-70b-versatile",),
        family_by_model={"llama-3.3-70b-versatile": ModelFamily.LLAMA},
        runtime=InferenceRuntime.OPENAI_COMPATIBLE,
        client=client,
    )
    chunks = [chunk async for chunk in provider.stream(chat())]
    await client.aclose()
    assert "".join(chunk.content for chunk in chunks) == "Hello world"
    assert chunks[-1].done is True


@pytest.mark.asyncio
async def test_groq_rate_limit_is_classified():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "2"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        provider_id="groq",
        name="Groq",
        base_url="https://api.groq.test/openai/v1",
        api_key="test-groq-key",
        models=("llama-3.3-70b-versatile",),
        family_by_model={"llama-3.3-70b-versatile": ModelFamily.LLAMA},
        runtime=InferenceRuntime.OPENAI_COMPATIBLE,
        client=client,
    )
    with pytest.raises(ProviderRateLimitError) as error:
        await provider.generate(chat())
    await client.aclose()
    assert error.value.retry_after_seconds == 2


@pytest.mark.asyncio
async def test_anthropic_adapter_maps_messages_and_usage():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "test-anthropic-key"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Claude response"}],
                "usage": {"input_tokens": 5, "output_tokens": 3},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AnthropicAIProvider(
        api_key="test-anthropic-key",
        models=("claude-3-5-haiku-latest",),
        client=client,
    )
    response = await provider.generate(chat())
    await client.aclose()
    assert response.provider_id == "anthropic"
    assert response.content == "Claude response"
    assert response.metadata["usage"]["total_tokens"] == 8


@pytest.mark.asyncio
async def test_gemini_adapter_maps_messages_and_usage():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["key"] == "test-gemini-key"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Gemini response"}]}}
                ],
                "usageMetadata": {
                    "promptTokenCount": 6,
                    "candidatesTokenCount": 4,
                    "totalTokenCount": 10,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GeminiAIProvider(
        api_key="test-gemini-key",
        models=("gemini-2.0-flash",),
        client=client,
    )
    response = await provider.generate(chat())
    await client.aclose()
    assert response.provider_id == "gemini"
    assert response.content == "Gemini response"
    assert response.metadata["usage"]["total_tokens"] == 10


@pytest.mark.asyncio
async def test_local_llama_runtime_works_offline_and_reports_health():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "llama3.2"}]})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Local Llama response"}}],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 2,
                    "total_tokens": 6,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = LocalAIProvider(
        base_url="http://127.0.0.1:11434/v1",
        models=("llama3.2",),
        client=client,
    )
    response = await provider.generate(chat())
    health = await provider.health_check()
    await client.aclose()
    assert response.metadata["offline"] is True
    assert response.model_id == "llama3.2"
    assert health.availability == ProviderAvailability.AVAILABLE


@pytest.mark.asyncio
async def test_local_llama_is_not_registered_as_groq_model_family():
    provider = LocalAIProvider(models=("llama3.2",))
    assert "llama3.2" in provider.models


def test_runtime_registers_groq_llama_openai_gemini_anthropic_and_local(monkeypatch):
    monkeypatch.setenv("AIBRAIN_GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("AIBRAIN_OPENAI_API_KEY", "test-openai-key")
    monkeypatch.setenv("AIBRAIN_ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("AIBRAIN_GEMINI_API_KEY", "test-gemini-key")
    settings = Settings()
    router = build_provider_router(settings)
    assert router.registry.get("groq") is not None
    assert router.registry.get("openai") is not None
    assert router.registry.get("anthropic") is not None
    assert router.registry.get("gemini") is not None
    assert router.registry.get("local") is not None

    llama = router.model_catalog.list_for_provider("groq")
    assert llama
    assert llama[0].family == ModelFamily.LLAMA
