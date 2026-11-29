# M18 — Universal AI Provider and Model Orchestration

## Architecture

M18 extends the existing provider registry, health monitor, routing policy, and
fallback executor. The provider concept remains separate from:

- model family (`gpt`, `gemini`, `claude`, `llama`, `other`);
- exact model identifier;
- inference runtime (`cloud_api`, `openai_compatible`, `anthropic_api`,
  `gemini_api`, `local_http`);
- model capabilities.

Provider credentials are composition-time configuration secrets. They are never
included in provider metadata or chat responses.

## Implemented providers

- OpenAI: OpenAI-compatible HTTP adapter.
- Google Gemini: Gemini generate-content HTTP adapter.
- Anthropic: Anthropic Messages HTTP adapter.
- Groq: OpenAI-compatible HTTP adapter.
- Local: OpenAI-compatible HTTP runtime, suitable for Ollama-compatible local
  servers and local Llama deployments.

The mock provider remains available for deterministic tests.

## Routing and safety

Fallback is controlled by existing provider priority, health, and routing policy
rules. Provider, model, and runtime metadata are returned only from the server
catalog. Model output cannot grant permissions or approval; existing passkey,
tool authorization, execution generation, and side-effect fencing remain
authoritative.

## Configuration

- `AIBRAIN_OPENAI_API_KEY`, `AIBRAIN_OPENAI_BASE_URL`, `AIBRAIN_OPENAI_MODELS`
- `AIBRAIN_GEMINI_API_KEY`, `AIBRAIN_GEMINI_BASE_URL`, `AIBRAIN_GEMINI_MODELS`
- `AIBRAIN_ANTHROPIC_API_KEY`, `AIBRAIN_ANTHROPIC_BASE_URL`,
  `AIBRAIN_ANTHROPIC_MODELS`
- `AIBRAIN_GROQ_API_KEY`, `AIBRAIN_GROQ_BASE_URL`, `AIBRAIN_GROQ_MODELS`
- `AIBRAIN_LOCAL_INFERENCE_BASE_URL`, `AIBRAIN_LOCAL_INFERENCE_MODELS`

Cloud provider keys must be secret environment/configuration values. Provider
URLs and model lists are deployment configuration.

## Verification boundary

Mocked HTTP tests verify adapters and failure classification. Real provider
availability, credentials, model names, quotas, and production limits require
external integration credentials and are not claimed as tested here.
