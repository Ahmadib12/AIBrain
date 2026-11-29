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

M23A introduces metadata-only Pydantic contracts and a bounded, thread-safe session lifecycle manager. M23B adds asynchronous STT/TTS protocols, capability-checked provider registration, explicit provider selection with no silent fallback, deterministic fake adapters, transcript credential filtering, and bounded audio-stream validation. M23C adds authenticated session control, provider capability discovery, and a one-turn WebSocket protocol with bearer-header authentication, Origin checks, TLS enforcement outside loopback, strict control frames, PCM16/16 kHz/mono input negotiation, and bounded binary frames. M23D/E connect final transcripts to the existing intelligence core and support optional PCM16/24 kHz/mono TTS output with cancellation and backpressure. M23F now includes Android AudioRecord and desktop TargetDataLine capture, explicit consent and permission UX, authenticated streaming, local speaker playback, and lifecycle cleanup. An optional OpenAI STT/TTS adapter is registered only when the server-side OPENAI_API_KEY is configured. Audio and transcripts are not persisted by the voice subsystem.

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

- Branch: feat/m23-voice-intelligence (based on feat/m22-desktop-client); M23 is implemented at code level and remains open/unmerged pending verification.
- Implemented: metadata-only voice contracts and bounded owner-scoped session lifecycle (M23A); provider-neutral STT/TTS protocols, capability registry, deterministic fakes, explicit provider selection and bounded audio streaming (M23B); authenticated session/provider APIs, owner isolation, audio/memory consent gates, logout and revocation cleanup (M23C); one-turn authenticated WebSocket transport, strict PCM formats, transcript validation through the existing intelligence core, cancellation, backpressure and optional TTS (M23D/M23E); Android and desktop push-to-talk capture/playback clients with explicit consent and lifecycle cleanup (M23F); optional server-side OpenAI STT/TTS adapter enabled only by OPENAI_API_KEY.
- Not yet verified: final Python 3.11/3.14 suites, Android emulator and physical-device journeys, desktop Linux/Windows/macOS matrix, provider connectivity, accessibility/privacy review, and production topology acceptance.
- Known deployment limitation: voice sessions are process-local. Production multi-worker deployment requires sticky routing or shared session/cancellation coordination. Provider discovery reports configured capabilities, not live external health. Continuous listening and voice identity authentication are out of scope. No voice audio or transcript is persisted by the voice subsystem.
