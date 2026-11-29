from __future__ import annotations

from enum import Enum


class ModelFamily(str, Enum):
    GPT = "gpt"
    GEMINI = "gemini"
    CLAUDE = "claude"
    LLAMA = "llama"
    OTHER = "other"


class ModelCapability(str, Enum):
    TEXT_GENERATION = "text_generation"
    CHAT_COMPLETION = "chat_completion"
    STREAMING = "streaming"
    STRUCTURED_OUTPUT = "structured_output"
    TOOL_CALLING = "tool_calling"
    LOCAL_INFERENCE = "local_inference"


class InferenceRuntime(str, Enum):
    CLOUD_API = "cloud_api"
    OPENAI_COMPATIBLE = "openai_compatible"
    ANTHROPIC_API = "anthropic_api"
    GEMINI_API = "gemini_api"
    LOCAL_HTTP = "local_http"


class ModelDescriptor:
    def __init__(
        self,
        *,
        model_id: str,
        family: ModelFamily,
        runtime: InferenceRuntime,
        provider_id: str,
        capabilities: frozenset[ModelCapability],
        context_window: int | None = None,
        max_output_tokens: int | None = None,
        cost_per_million_input: float | None = None,
        cost_per_million_output: float | None = None,
        available: bool = True,
    ) -> None:
        if not model_id or len(model_id) > 200:
            raise ValueError("Model ID is invalid")
        if context_window is not None and context_window < 1:
            raise ValueError("Context window must be positive")
        if max_output_tokens is not None and max_output_tokens < 1:
            raise ValueError("Max output tokens must be positive")
        self.model_id = model_id
        self.family = family
        self.runtime = runtime
        self.provider_id = provider_id
        self.capabilities = capabilities
        self.context_window = context_window
        self.max_output_tokens = max_output_tokens
        self.cost_per_million_input = cost_per_million_input
        self.cost_per_million_output = cost_per_million_output
        self.available = available

    def as_public_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "family": self.family.value,
            "runtime": self.runtime.value,
            "provider_id": self.provider_id,
            "capabilities": sorted(item.value for item in self.capabilities),
            "context_window": self.context_window,
            "max_output_tokens": self.max_output_tokens,
            "cost_per_million_input": self.cost_per_million_input,
            "cost_per_million_output": self.cost_per_million_output,
            "available": self.available,
        }


class ModelCatalog:
    def __init__(self) -> None:
        self._models: dict[tuple[str, str], ModelDescriptor] = {}

    def register(self, descriptor: ModelDescriptor) -> None:
        key = (descriptor.provider_id, descriptor.model_id)
        if key in self._models:
            raise ValueError("Model is already registered")
        self._models[key] = descriptor

    def get(self, provider_id: str, model_id: str) -> ModelDescriptor | None:
        return self._models.get((provider_id, model_id))

    def list_for_provider(self, provider_id: str) -> tuple[ModelDescriptor, ...]:
        return tuple(
            descriptor
            for (descriptor_provider, _), descriptor in sorted(self._models.items())
            if descriptor_provider == provider_id
        )

    def list(self) -> tuple[ModelDescriptor, ...]:
        return tuple(
            descriptor
            for _, descriptor in sorted(self._models.items())
        )
