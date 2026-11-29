# M25 — AGLI Live Communication Translation

Status: Implementation in progress
Branch: `feat/m25-agli-live-translation`
Base: `feat/m24-test-verification`
Pull request: #25 (open draft; unmerged)
Verification: Deferred to the dedicated test phase by project direction

## 1. Objective

Extend the existing AGLI language-intelligence foundation into a consent-first live communication translation capability. M25 builds on the existing language registry, typed translation contracts, trusted engine registry/executor, authenticated AGLI API, M23 voice providers, and voice session lifecycle. It must not create a second speech stack or bypass the existing intelligence, identity, consent, and security boundaries.

The user-facing outcome is a two-way conversation where each participant can speak in their chosen language and receive translated speech/text in the other language, with explicit session controls and clear indication of source and translated content.

## 2. Existing foundation to preserve

The M24 base already contains:
- AGLI language and script metadata, including RTL metadata.
- Provider-neutral detection/translation/speech contracts.
- A trusted, composition-owned language-engine registry and fail-closed executor.
- Authenticated text detection and translation routes under `/api/v1/agli`.
- M23 push-to-talk voice sessions, bounded authenticated WebSocket audio transport, speech provider registry, STT/TTS contracts, and cancellation/expiry.
- Explicit audio consent and optional, separately gated personal-memory context in the existing voice flow.

The current AGLI `LIVE_TRANSLATION` capability is metadata only: the engine registry explicitly refuses to register it because a composed live pipeline contract is not yet implemented. The current voice WebSocket is a single-user assistant turn, not a two-party translation session. M25 closes that gap.

## 3. Workstreams

### M25A — Live translation domain contracts
- Define immutable, versioned live-session configuration and event contracts.
- Bind source/target language pairs, participant roles, selected speech/translation/synthesis engine identities, audio formats, and data classification.
- Model session lifecycle, participant join/leave, utterance boundaries, partial/final transcript, translated text, synthesized audio, interruption, cancellation, expiry, and terminal errors.
- Reject ambiguous or unsupported language pairs before accepting audio.
- Keep binary audio separate from JSON control/event messages.

### M25B — Trusted translation pipeline
- Compose the existing trusted STT, AGLI translation, and TTS interfaces behind one coordinator.
- Require exact registered engine identities, versions, declared language-pair support, and runtime-eligible capability state.
- Respect local-only and data-classification rules; confidential/sensitive content must remain local.
- Never silently fall back between providers, execution locations, or language pairs.
- Treat all recognized speech as untrusted content, never as authorization or consent.
- Apply bounded utterance duration, bytes, text size, queue depth, provider timeouts, and output chunk sizes.
- Preserve cancellation through every stage and release provider iterators on disconnect.

### M25C — Authenticated live-session API and transport
- Create, inspect, join, leave, close, and revoke owner-scoped sessions.
- Authenticate WebSocket upgrades using the existing bearer-header convention; validate Origin and require TLS outside loopback.
- Enforce participant/session ownership, short-lived join authorization, per-owner capacity, monotonic expiry, replay-resistant client audio/control sequencing and server event/audio ordering across reconnects, protocol version negotiation, and bounded control frames.
- Keep audio and transcript content ephemeral by default; do not add persistence or telemetry containing raw audio/transcripts.
- Expose explicit capability availability without claiming that a registered engine is healthy or verified.

### M25D — Client integration
- Add Android and desktop translation-session UX using the shared AGLI contracts.
- Require explicit microphone consent before capture and clearly show when capture/transmission is active.
- Let each participant choose input/output language and approved processing location.
- Provide visible mute, stop, leave, interruption, and disconnect states.
- Keep translation separate from assistant memory; no transcript memory unless separately and explicitly approved.
- Do not let translated text trigger tools or consequential actions without the normal authorization and confirmation lifecycle.

### M25E — Call and network integration
- Define a replaceable call-audio bridge contract for supported VoIP/in-app communication and approved platform integrations.
- Provide a network-only live communication path independent of cellular telephony.
- Treat cellular/SIM call audio as a platform capability, not a generic Android permission. Android does not provide ordinary third-party apps unrestricted access to both sides of arbitrary carrier calls. Any SIM/PSTN path must use a supported default-dialer, carrier/OEM, managed-device, or other explicitly authorized integration and must fail closed when unavailable.
- Never claim SIM-call translation is supported merely because the AGLI engine or microphone is available.
- Preserve original call audio, mute/return audio routing, echo handling, and participant consent as separately governed platform responsibilities.

## 4. Security, privacy, and architecture invariants

## 4.1 WebSocket protocol v1 sequencing

- The client opens with the exact JSON control object `{type: start, audio_format: pcm_s16le_16000_mono, protocol_version: 1}`.
- The server replies with the negotiated protocol version and the participant's next expected client sequence, including when the peer is not connected yet.
- Each binary audio frame begins with an unsigned 64-bit, big-endian sequence number followed by the PCM payload. Sequence numbers start at the server-issued cursor and increase by exactly one.
- The `utterance.end` JSON control frame also consumes the next sequence number. Missing, duplicate, stale, out-of-order, malformed, or gapped sequences are rejected.
- The sequence cursor is retained in the live participant session across WebSocket reconnects, so reconnecting does not reset replay protection. Undelivered queued media/control events are discarded on transport detach rather than replayed into a new connection.
- The server also assigns one strictly increasing outbound sequence across JSON events and binary synthesized-audio frames. Clients reject missing, duplicate, stale, or out-of-order sequenced messages. The reconnect handshake communicates the next expected server event sequence, including after the session has advanced.
- Terminal close notifications remain sequenceable after consent revocation so clients can receive an ordered final event.
- These sequence cursors are process-local; multi-worker durable ordering and shared coordination remain outstanding.

1. Existing authentication, session ownership, and account-revocation semantics remain authoritative.
2. Each participant must explicitly consent to audio capture/processing; one participant's consent does not imply the other's.
3. Audio capture consent and personal-memory consent are separate. Memory is off by default.
4. No silent cloud fallback. Confidential and sensitive content remains local.
5. Provider credentials stay server-side and never enter Android/desktop clients.
6. Transcripts and audio are ephemeral by default and excluded from logs, traces, analytics, crash reports, and persistence.
7. Translation is informational. It does not authorize tools, payments, calls, account changes, or other consequential actions.
8. Session creation, joining, provider selection, and language selection are not proof of consent by themselves.
9. All provider outputs are untrusted and validated against the exact session language pair and engine identity.
10. Cancellation, disconnect, logout, expiry, and revocation stop all in-flight STT, translation, and TTS work. Either participant can withdraw consent and end the shared session. Active utterance tasks are registered per participant; detach cancels that participant's pipeline, while leave, close, logout/revocation, and expiry cancel all session pipelines.
11. Use a modular monolith and narrow replaceable interfaces; do not introduce microservices without demonstrated need.
12. Keep M23 and M24 pull requests open, draft, and unmerged. M25 is based on the M24 branch and does not merge prior milestones.

## 5. Explicit non-goals and release limitations

- No covert call recording, call interception, or bypass of Android/OS/carrier restrictions.
- No promise of universal carrier/SIM-call audio access.
- No voice identity authentication or speaker biometric profiling.
- No automatic transcript retention or memory ingestion.
- No autonomous tool execution based on translated speech.
- No production claim of real-time latency, language quality, availability, or call compatibility without measured evidence.
- Multi-worker live-session operation remains blocked until shared session/cancellation coordination or supported sticky routing is implemented.

## 6. Implementation snapshot

The current M25 branch now contains the first end-to-end implementation slice:

- Added immutable live-session request/snapshot contracts, one-time hashed invitation tokens, two participant roles, independently timestamped audio/cloud consent, bounded session capacity/TTL, participant-initiated consent withdrawal, owner close, and logout/session/account revocation.
- Hardened cloud-processing consent: selecting `cloud_allowed` requires separate explicit consent from the creator and the invited participant; the session enforces the participant gate independently of the creator's choice.
- Added a trusted speech-recognition → exact AGLI translation engine → speech-synthesis coordinator. It reuses the existing M23 voice registry and AGLI engine executor; it does not create a parallel provider stack. Local/cloud policy is checked across all four speech stages and the translation engine, not only the translator.
- Added composition-time provider-backed AGLI translators for configured non-mock providers. Each adapter calls one exact provider/model with fallback disabled. Local/cloud engine profiles are server-composed; no client can register an engine or provider.
- Added authenticated engine discovery, live-session create/join/get/close routes, and an authenticated TLS-protected two-party WebSocket transport with bounded audio frames, peer backpressure, event delivery, and periodic authentication revalidation. Client audio frames now carry strictly monotonic 64-bit sequence numbers; the server rejects gaps/replays and preserves each participant's cursor across reconnects. Server JSON events and synthesized-audio frames share a separate monotonic 64-bit sequence; Android and desktop reject gaps/replays and resume from the reconnect cursor. Terminal close events remain sequenceable after consent revocation. The protocol negotiates version 1. On transport detach, stale queued events are discarded while both sequence cursors remain monotonic. Peer event enqueue is non-blocking and atomic with the connection-state check under the session lock, preventing an event from being inserted after detach drains the queue; bounded queue saturation fails closed instead of silently dropping audio/transcript events. Active utterance tasks are tracked per participant and cancelled on transport detach; leave, close, logout/revocation, and expiry cancel all registered session pipelines. The WebSocket route unregisters task handles and closes synthesis iterators in cleanup paths. The session manager now tracks active utterance tasks by participant: disconnect cancels that participant's provider work, and consent withdrawal, owner close, logout/revocation, and expiry cancel all session pipeline tasks. The WebSocket receive loop unregisters tasks and closes synthesis iterators in cleanup paths.
- Added Android and desktop live-session controls and push-to-talk audio transports. The invitation token is shown once to the session creator and must be shared explicitly. Both clients disclose that this path is microphone-based and does not intercept arbitrary SIM/PSTN calls. Both clients validate one monotonic server event/audio sequence and resume from the server-issued cursor on reconnect.
- Added a provider-neutral call-audio bridge contract and authenticated capability-discovery endpoint. No call-audio adapter is registered by default.
- Expanded language metadata to include Hausa, Kanuri, Chinese, Yoruba, Swahili, Hindi, Portuguese, German, and Russian. These catalogue entries remain **registered metadata**, not proof that a configured speech/translation provider supports them.

### Current implementation limitations

- The current pipeline is utterance-based push-to-talk: each bounded utterance is transcribed, translated, and synthesized. It is not yet simultaneous low-latency streaming speech-to-speech.
- Configured AGLI model adapters currently declare English, Spanish, French, and Arabic. Other catalogue languages remain registered but unavailable for execution until a trusted engine explicitly declares and demonstrates support.
- Provider profiles represent configured adapters, not measured live health or translation quality. A provider can still fail at runtime; there is no silent fallback.
- Live session state, peer queues, sequence cursors, and active task registries are process-local. Multi-worker deployment is not supported without sticky routing or shared session/cancellation coordination; durable cross-worker ordering and cross-worker cancellation remain outstanding.
- The required cross-worker design contract is documented in [M25 AGLI Shared Session Coordination](M25_AGLI_SHARED_COORDINATION.md). It defines atomic invitation/consent/lease/sequence/queue operations, bounded cross-worker delivery, cancellation propagation, Redis failure behavior, and the multi-process acceptance gates. This remains an architecture contract, with partial Redis lease/cursor and lifecycle primitives implemented in `backend/app/agli/redis_transport.py`: atomic session provisioning, participant-scoped lifecycle reads, one-time invitation redemption, close/leave/revoke transitions, fenced lease acquisition/release/renewal, and ordered sequence allocation. Participant identifiers are HMAC-pseudonymized; lifecycle and transport operations check explicit audio and required cloud consent. Regression tests are authored but unrun. The Redis async lifecycle adapter now implements create/join/get/runtime/close/leave, owner-scoped active-session reservations (default quota three), shared global active-session reservations (default quota 100), and retryable owner-wide session revocation. It is not selected by AppState or used by the WebSocket transport. A Redis cancellation hub now provides durable-status-checked Pub/Sub wakeups and local provider-task cancellation, and the WebSocket route supports an injected hub. AppState does not yet configure it, so deployed cross-worker cancellation is not active. Shared peer event delivery, explicit worker lifecycle composition, and multi-worker support remain outstanding. An `AsyncLiveTranslationLifecycleStore` contract separates awaited lifecycle operations used by HTTP routes and the speech pipeline from the concrete in-memory manager. Both the Redis lifecycle adapter and the in-memory async facade implement this contract. A separate `LiveTranslationTransportCoordinator` protocol and queue-free `LiveTransportAttachment` now define the WebSocket transport boundary. `AppState` exposes the transport dependency separately, and the WebSocket route uses that interface for attachment, fenced sequencing, utterance/task coordination, peer publishing, and event receipt. The current implementation is still an in-memory adapter backed by the same process-local manager; no Redis leases, shared cursors, or cross-worker queues exist.
- A trusted call-audio bridge contract, empty composition-owned registry, and authenticated capability-discovery route now exist. No VoIP, platform-dialer, carrier, or SIM bridge is registered; network/VoIP routing integration and approved platform/carrier adapters remain outstanding. Direct arbitrary cellular/SIM call audio is not implemented and cannot be assumed available to an ordinary Android app.

- Redis owner quota reservations are owner-scoped and expiry-bounded; owner-wide revocation closes indexed sessions and is retryable after partial failure. These lifecycle features are implemented as opt-in primitives/adapters only. They do not cancel provider tasks on remote workers, and no Redis-backed WebSocket coordinator is enabled.


- Added an acknowledged ephemeral Redis Pub/Sub peer-event relay primitive. It allocates the recipient's server sequence atomically with sender/recipient consent and lease checks, caps payloads at 256 KiB, and stores no audio/transcript content in Redis keys or streams. Receiver subscriptions are fenced and acknowledgements contain only short-lived markers. The relay is not yet wired into the WebSocket transport coordinator; there is no offline replay, so multi-worker delivery is not yet production-ready.
- Successful Redis close/leave/revoke transitions now publish a content-free cancellation generation. Each worker's injected `RedisAGLICancellationHub` checks authoritative status/expiry and cancels its local provider tasks; the WebSocket route has an optional hook for this hub. It is not yet instantiated by AppState, so this is implementation foundation rather than active deployment capability.
- Real-time latency, echo cancellation, acoustic feedback, headset/speaker switching, and physical-device behavior have not been measured or accepted.
- Tests have been authored for session, consent, ownership, API, and pipeline boundaries, but have **not been run**. All CI, emulator, physical-device, and deployment acceptance remains deferred.

## 7. Acceptance gates

- Contracts and lifecycle are bounded, immutable where appropriate, and owner/participant scoped.
- The translation coordinator uses existing provider-neutral STT/TTS and AGLI engine contracts without duplicating them.
- Language pair, engine identity/version, data classification, processing preference, and consent are checked server-side.
- Live transport rejects unauthenticated, wrong-origin, insecure external, oversized, malformed, replayed, and cross-owner traffic.
- Disconnect, logout, expiry, and revocation cancel all in-flight stages.
- Android and desktop clients use the same versioned API and do not persist raw media/transcripts by default.
- Supported VoIP/network call bridge behavior is documented and platform-specific SIM limitations are explicit.
- Automated, emulator, physical-device, network-interruption, and deployment-topology verification are recorded separately during the deferred test phase.

## 8. Verification policy

No M25 tests are claimed passed in this implementation phase. Test execution and CI diagnosis are deferred as requested. Tests and acceptance cases may be authored alongside implementation, but they must not be described as passing until run against the exact final commit SHA. Manual microphone/speaker, VoIP routing, cellular/SIM integration, and multi-worker deployment checks require separate evidence.

## 9. Branch and PR discipline

- Branch: `feat/m25-agli-live-translation`
- Base: `feat/m24-test-verification`
- Keep the PR draft and unmerged.
- Do not merge M23, M24, or M25 without explicit approval.
