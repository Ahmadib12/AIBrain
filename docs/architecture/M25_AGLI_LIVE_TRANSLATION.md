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
- In memory mode, sequence cursors are process-local. In Redis mode, participant cursors and fencing leases are shared and survive worker replacement; multi-worker production readiness still requires the acceptance evidence in the shared-coordination document.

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
- Multi-worker production operation remains gated on real Redis, multi-process, broker-failure, failover and load acceptance evidence; Redis integration is implemented but not production-certified.

## 6. Implementation snapshot

The M25 branch now contains the end-to-end implementation foundation:

- Two-party invitation-based sessions with one-time hashed invitation tokens, owner/participant lifecycle, independently timestamped audio consent, separate cloud-processing consent, bounded capacity and expiry, participant consent withdrawal, owner close, and logout/session/account revocation.
- A trusted bounded speech pipeline reusing the M23 provider-neutral speech registry and AGLI translation engine registry. STT, translation and TTS are each checked against language, provider identity, data classification, processing preference and both participants' explicit cloud consent. No silent provider fallback.
- Authenticated session lifecycle APIs and TLS-protected WebSocket transport with bounded audio, per-participant quotas, client/server monotonic sequence cursors, peer backpressure, periodic authentication revalidation, task cancellation, provider stream cleanup and sanitized recovery close codes.
- Android and desktop push-to-talk clients. They validate server event/audio ordering, discard stale socket callbacks, stop capture/playback on interruption, and offer explicit reconnect. Reconnect performs a fresh authenticated handshake and receives authoritative server cursors and a new fencing lease. Interrupted utterances are discarded and never replayed.
- Redis-backed lifecycle and transport adapters selected explicitly by `AGLI_LIVE_BACKEND=redis`. AppState initializes the shared lifecycle store, fenced transport coordinator and distributed cancellation hub during startup; Redis failure aborts startup and does not fall back to memory.
- Redis session hashes with cluster-safe hash tags, atomic invitation redemption and lifecycle transitions, HMAC-pseudonymized participant fields, encrypted peer identity records, owner/global quota reservations, fenced participant leases, client/server sequence cursors, ephemeral acknowledged Pub/Sub relay, distributed cancellation generation, and lease-renewal supervision.
- Persistent participant transport recovery metadata in Redis: initial pending state, connected state, explicit detach reason/time, lease-expiry detection after worker loss, recovery generation and last recovery reason/time. Expired fencing tokens are removed before a replacement lease is issued. These records contain control metadata only, never media.
- A provider-neutral call-audio bridge contract and authenticated capability discovery. No platform, VoIP, carrier or SIM bridge is registered by default.
- Language catalogue metadata for Hausa, Kanuri, Chinese, Yoruba, Swahili, Hindi, Portuguese, German and Russian. Catalogue entries are not proof of configured provider support.

### Current implementation limitations

- The speech path remains utterance-based push-to-talk. Continuous simultaneous low-latency streaming speech-to-speech is a future capability, not an implemented feature.
- Configured translation profiles currently declare English, Spanish, French and Arabic. Other catalogue languages remain unavailable until a trusted engine declares and demonstrates support.
- Provider registration is not a live health, latency or quality guarantee. Runtime provider failures are surfaced; there is no silent fallback.
- Redis mode is implemented and selectable, but is not production-certified for multi-worker operation until the acceptance evidence in the shared-coordination document is recorded. Pub/Sub delivery is ephemeral; missed audio/transcript events are not replayed. Unacknowledged peer delivery fails closed and closes the session.
- Redis persistence/failover rollback, cluster behavior, worker crash timing, real multi-process races and load limits have not been verified.
- The call bridge registry is empty by default. Supported VoIP/network routing and authorized platform/carrier adapters remain future integrations. Ordinary Android apps do not have unrestricted access to both sides of arbitrary cellular calls; no SIM/PSTN interception is implemented or implied.
- Real microphone/speaker behavior, echo cancellation, audio routing, latency, network interruption and device compatibility have not been measured.
- Tests have been authored but have **not been run**. CI, emulator, physical-device and deployment acceptance remain deferred by project direction.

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
