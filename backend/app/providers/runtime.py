from backend.app.config import Settings
from backend.app.providers.fallback import FallbackExecutor
from backend.app.providers.health import ProviderHealthMonitor
from backend.app.providers.mock import MockAIProvider
from backend.app.providers.registry import ProviderRegistry
from backend.app.providers.router import ModelRouter
from backend.app.providers.policy import ProviderProfileRegistry, ProviderRoutingPolicy
from backend.app.providers.catalog import (
    InferenceRuntime,
    ModelCapability,
    ModelCatalog,
    ModelDescriptor,
    ModelFamily,
)
from backend.app.providers.http_adapters import OpenAICompatibleProvider
from backend.app.providers.anthropic import AnthropicAIProvider
from backend.app.providers.gemini import GeminiAIProvider
from backend.app.providers.local import LocalAIProvider


def _models(value: str) -> tuple[str, ...]:
    return tuple(
        item.strip()
        for item in value.split(",")
        if item.strip()
    )


def build_provider_router(
    settings: Settings,
    *,
    provider_profiles: ProviderProfileRegistry | None = None,
) -> ModelRouter:
    registry = ProviderRegistry()
    health_monitor = ProviderHealthMonitor()
    catalog = ModelCatalog()

    priorities = {}
    for item in settings.provider_priorities.split(","):
        if ":" not in item:
            continue
        provider_id, priority = item.rsplit(":", 1)
        try:
            priorities[provider_id.strip()] = int(priority)
        except ValueError:
            continue

    mock_priority = priorities.get("mock", 100)
    mock_provider = MockAIProvider(
        enabled=settings.mock_provider_enabled,
        priority=mock_priority,
        simulate_failure=settings.mock_provider_simulate_failure,
    )
    registry.register(mock_provider)
    for model_id in mock_provider.models:
        catalog.register(ModelDescriptor(
            model_id=model_id,
            family=ModelFamily.OTHER,
            runtime=InferenceRuntime.CLOUD_API,
            provider_id="mock",
            capabilities=frozenset({
                ModelCapability.TEXT_GENERATION,
                ModelCapability.CHAT_COMPLETION,
            }),
        ))

    groq_models = _models(settings.groq_models)
    if settings.groq_api_key is not None:
        groq = OpenAICompatibleProvider(
            provider_id="groq",
            name="Groq",
            base_url=settings.groq_base_url,
            api_key=settings.groq_api_key.get_secret_value(),
            models=groq_models,
            family_by_model={
                model_id: ModelFamily.LLAMA
                if "llama" in model_id.lower()
                else ModelFamily.OTHER
                for model_id in groq_models
            },
            runtime=InferenceRuntime.OPENAI_COMPATIBLE,
            priority=priorities.get("groq", 90),
            timeout_seconds=settings.provider_timeout_seconds,
        )
        registry.register(groq)
        for descriptor in groq.catalog_descriptors():
            catalog.register(descriptor)

    openai_models = _models(settings.openai_models)
    if settings.openai_api_key is not None:
        openai = OpenAICompatibleProvider(
            provider_id="openai",
            name="OpenAI",
            base_url=settings.openai_base_url,
            api_key=settings.openai_api_key.get_secret_value(),
            models=openai_models,
            family_by_model={
                model_id: ModelFamily.GPT
                for model_id in openai_models
            },
            runtime=InferenceRuntime.CLOUD_API,
            priority=priorities.get("openai", 85),
            timeout_seconds=settings.provider_timeout_seconds,
        )
        registry.register(openai)
        for descriptor in openai.catalog_descriptors():
            catalog.register(descriptor)

    anthropic_models = _models(settings.anthropic_models)
    if settings.anthropic_api_key is not None:
        anthropic = AnthropicAIProvider(
            api_key=settings.anthropic_api_key.get_secret_value(),
            base_url=settings.anthropic_base_url,
            models=anthropic_models,
            priority=priorities.get("anthropic", 80),
            timeout_seconds=settings.provider_timeout_seconds,
        )
        registry.register(anthropic)
        for model_id in anthropic_models:
            catalog.register(ModelDescriptor(
                model_id=model_id,
                family=ModelFamily.CLAUDE,
                runtime=InferenceRuntime.ANTHROPIC_API,
                provider_id="anthropic",
                capabilities=frozenset({
                    ModelCapability.TEXT_GENERATION,
                    ModelCapability.CHAT_COMPLETION,
                    ModelCapability.STREAMING,
                }),
            ))

    gemini_models = _models(settings.gemini_models)
    if settings.gemini_api_key is not None:
        gemini = GeminiAIProvider(
            api_key=settings.gemini_api_key.get_secret_value(),
            base_url=settings.gemini_base_url,
            models=gemini_models,
            priority=priorities.get("gemini", 75),
            timeout_seconds=settings.provider_timeout_seconds,
        )
        registry.register(gemini)
        for model_id in gemini_models:
            catalog.register(ModelDescriptor(
                model_id=model_id,
                family=ModelFamily.GEMINI,
                runtime=InferenceRuntime.GEMINI_API,
                provider_id="gemini",
                capabilities=frozenset({
                    ModelCapability.TEXT_GENERATION,
                    ModelCapability.CHAT_COMPLETION,
                    ModelCapability.STREAMING,
                }),
            ))

    local_models = _models(settings.local_inference_models)
    local = LocalAIProvider(
        base_url=settings.local_inference_base_url,
        models=local_models,
        enabled=bool(local_models),
        timeout_seconds=settings.provider_timeout_seconds,
    )
    registry.register(local)
    for model_id in local_models:
        catalog.register(ModelDescriptor(
            model_id=model_id,
            family=(
                ModelFamily.LLAMA
                if "llama" in model_id.lower()
                else ModelFamily.OTHER
            ),
            runtime=InferenceRuntime.LOCAL_HTTP,
            provider_id="local",
            capabilities=frozenset({
                ModelCapability.TEXT_GENERATION,
                ModelCapability.CHAT_COMPLETION,
                ModelCapability.STREAMING,
                ModelCapability.LOCAL_INFERENCE,
            }),
        ))

    fallback = FallbackExecutor(
        health_monitor=health_monitor,
        timeout_seconds=settings.provider_timeout_seconds,
        max_attempts=settings.provider_max_attempts,
    )
    router = ModelRouter(
        registry,
        health_monitor,
        fallback,
        fallback_enabled=settings.fallback_enabled,
        provider_policy=(
            ProviderRoutingPolicy(provider_profiles)
            if provider_profiles is not None else None
        ),
    )
    router.model_catalog = catalog
    return router
