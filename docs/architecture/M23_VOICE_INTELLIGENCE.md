# M23 — Advanced Voice Intelligence

## Objective

Deliver provider-neutral, consent-first voice conversations for AIBrain across Android and desktop. Voice is an input/output modality for the existing assistant, not a separate assistant and not a provider wrapper.

## Non-negotiable architecture rules

1. Orchestration remains authoritative. Speech recognition produces untrusted user input and must enter the existing intelligence path; it never calls tools directly.
2. Authorization remains server-side. Voice cannot bypass tool policy, passkey approval, execution claims, or consequential-action confirmation.
3. Microphone capture and memory use require explicit, separately scoped consent. Consent is revocable.
4. No background microphone capture, hidden hotword service, or persistent audio/transcript retention by default.
5. The initial session registry stores metadata only. It does not store audio buffers, transcripts, bearer tokens, or provider credentials.
6. STT, TTS, streaming, interruption, and local processing are independently declared capabilities. Registration is not proof of runtime availability.
7. Missing capability, consent, ownership, authentication, or bounded capacity fails closed.
8. Closing/revoking a session must cancel capture, transcription, synthesis, and streaming; late events from stale sessions are discarded.
9. Voice identity is not an authentication factor in M23.
10. Audio transport must use authenticated TLS/WebSocket or platform-native secure channels; raw audio never belongs in URLs or logs.

## M23 workstreams

- M23A: domain contracts, session lifecycle, consent and ownership invariants.
- M23B: speech provider protocols and capability registry, including deterministic fakes.
- M23C: authenticated voice session control API and bounded streaming event transport (control API and one-turn authenticated WebSocket transport are implemented).
- M23D: speech-to-text and text-to-speech adapters (local-first interface; cloud adapters optional), plus orchestration turn bridge.
- M23E: turn manager, interruption/cancellation, backpressure, and orchestration integration (session-triggered cancellation is implemented in the initial coordinator).
- M23F: Android and desktop push-to-talk clients; continuous conversation only after platform acceptance.
- M23G: privacy controls, observability without audio content, accessibility, and operational hardening.

## Initial implementation boundary

The initial M23A slice introduces metadata-only Pydantic contracts and a process-local, bounded, thread-safe session lifecycle manager. M23B adds explicit asynchronous STT/TTS protocols, capability-checked provider registration, explicit provider selection with no silent fallback, deterministic in-memory fake adapters, transcript credential filtering, and bounded ephemeral audio-stream validation. These are contracts and test adapters, not production speech engines. No audio is persisted.

## Security and privacy acceptance criteria

- No microphone activation before explicit user action and consent.
- Audio and transcript contents excluded from logs, analytics, crash reports, and default persistence.
- Credentials rejected from recognized text/event metadata.
- Session ownership checked on every operation.
- Session TTL and global capacity bounded.
- Logout/account revocation closes active voice sessions.
- Memory context is used only when the user explicitly enables it and active memory consent is independently verified by the existing memory subsystem.
- Recognized speech is untrusted and cannot elevate authorization.
- Tool actions require the existing server-side authorization lifecycle.
- Interruption and cancellation prevent late audio/text from leaking into a subsequent turn.
- Provider failures/timeouts return sanitized errors and never trigger unsafe fallback behavior.

## Verification gates

- Unit tests for consent, ownership, expiry, capacity, revocation, event schema, and sensitive-content rejection.
- API tests for authentication, user isolation, rate limits, cancellation, and session revocation.
- Provider contract/conformance tests with deterministic fakes.
- Android and desktop tests for explicit capture, permission denial, mute/stop, interruption, logout, and lifecycle cleanup.
- Real-device microphone/speaker tests across supported platforms.
- No M23 completion claim until required platform and privacy gates pass.

## Status

- Branch: feat/m23-voice-intelligence (based on feat/m22-desktop-client).
- Implemented: metadata-only voice contracts and session lifecycle manager with global/per-owner limits (M23A); provider-neutral STT/TTS protocols, capability registry, deterministic test adapters, transcript validation, and bounded audio-stream helper (M23B); authenticated create/get/close session API with owner isolation, explicit audio consent, memory-consent gate, and logout/account-revocation cleanup (M23C control plane); initial turn coordinator that bounds incoming audio, rejects partial/credential-like transcripts, routes final recognized text through the existing intelligence core, supports optional bounded TTS chunks, and cancels in-flight work when the session closes, expires, or is revoked (M23D/M23E foundation).
- Not implemented yet: production STT/TTS engines, microphone capture and platform permission UX, Android and desktop push-to-talk clients, provider runtime health/availability checks, cross-process session coordination, accessibility and privacy UX, and real-device acceptance. The WebSocket transport currently depends on trusted server-side provider registration; no production speech provider is registered by default.
