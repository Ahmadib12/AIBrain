# M25 — Shared AGLI Session Coordination Contract

Status: Redis-backed lifecycle and transport adapters are implemented; production readiness remains gated on real multi-process failure/load verification.
Scope: Cross-process session lifecycle, transport routing, ordering, and cancellation.
Related: [M25 AGLI Live Communication Translation](M25_AGLI_LIVE_TRANSLATION.md)

## 1. Why this boundary is required

The current `LiveTranslationSessionManager` is intentionally process-local. Its lock protects only one Python process; its participant queues and pipeline-task registry are also local. A Redis counter added only for sequence numbers, or Pub/Sub added only for notifications, would not make the session safe across workers.

A supported multi-worker implementation must preserve the complete session invariant across every worker that can accept HTTP or WebSocket traffic. Until the complete contract is implemented and verified, production deployments must use one worker per live-session routing domain or explicitly configured sticky routing. A deployment must not advertise multi-worker AGLI support based on Redis availability alone.

## 2. State ownership

Redis is the authoritative coordination store for the live-session lifecycle. Workers may keep only ephemeral local transport handles and local provider tasks.

Shared authoritative state includes:

- Session owner, immutable language/provider selection, data classification, processing preference, status, creation time, and absolute expiry.
- Participant identities, roles, explicit audio-consent state and timestamps, separate cloud-processing consent state and timestamps, and connection lease/fencing token.
- Invitation-token digest and single-use consumption state. The raw invitation token is returned once to the creator and is never stored.
- Monotonic client and server sequence cursors per participant.
- Per-participant utterance quota counters (atomic admission; default route policy remains 120 utterances per participant per session).
- Session generation/version used to fence stale workers and stale transport connections.
- Terminal status/revocation marker and event sequence allocation state.

Never persist raw audio, raw transcripts, synthesized audio, provider credentials, or the raw invitation token in Redis, logs, metrics, traces, or dead-letter records.

## 3. Atomic operations

The adapter must implement the following operations as Redis Lua scripts or equivalent single-slot atomic transactions. A read followed by an independent write is not sufficient.

1. **Create:** enforce global and per-owner active-session capacity, allocate a unique session ID, write immutable configuration and creator consent, store only the invitation digest, and set TTL no later than the absolute session expiry.
2. **Join:** verify active status and expiry, compare the invitation digest in constant time within the trusted server boundary, require separate participant audio consent and (when applicable) cloud consent, enforce the two-party limit, and consume the invitation exactly once. Two concurrent join attempts must not both succeed.
3. **Attach:** acquire a participant connection lease using a fresh random fencing token; reject an unexpired competing lease. A reconnect may replace only an expired lease and must receive the current sequence cursors.
4. **Detach:** compare the fencing token before releasing a lease. A stale worker must not detach a newer connection. Invalidate that connection's pending delivery cursor and publish a disconnect/cancellation signal.
5. **Accept client frame:** atomically require the exact next positive sequence, active session, current participant lease, and valid consent; increment only on success. Reject duplicate, stale, skipped, and out-of-order frames.
6. **Allocate server event:** atomically increment one shared sequence across JSON events, pings, and synthesized-audio frames. Terminal events must remain allocatable after the session becomes terminal, but no non-terminal payload may be emitted after revocation.
7. **Publish peer event:** verify active status, peer consent, current peer lease, and bounded queue capacity atomically with enqueue. Queue saturation is a fail-closed backpressure error; never silently drop transcript/audio data.
8. **Close/leave/revoke/expire:** atomically transition status once, revoke both participants' consent, invalidate leases, and append terminal notifications. Repeated terminal operations are idempotent.
9. **Quota:** atomically increment the participant utterance count only while active, connected, and consented; reject after the fixed per-session quota.
10. **Expiry/prune:** use Redis server time and bounded TTLs. Every operation must independently reject expired sessions; correctness must not depend on a background cleanup worker.

## 4. Cross-worker event delivery and cancellation

A worker-local `asyncio.Queue` cannot deliver to a participant connected to another worker. The shared implementation therefore needs a bounded cross-worker delivery mechanism with explicit acknowledgements and fencing.

- Never put audio, transcripts, or synthesized media in Redis Streams, lists, hashes, or other persistent Redis structures. A content-bearing relay must be explicitly ephemeral and bounded.
- Added `RedisAGLIWebSocketPeerConnection` as a lease-managed WebSocket binding over the relay: it acquires the participant lease, opens a fenced subscription, renews the lease in a background task, exposes client/server sequence operations, publishes to the resolved peer ID, and provides explicit acknowledgement after successful socket send. Closing cancels renewal, unsubscribes, and releases the lease.
- The initial `RedisAGLILeaseStore.publish_peer_event` primitive uses Redis Pub/Sub for transient JSON/audio payload delivery. A Lua script verifies active session state, both participants' consent, the sender's current fencing token, the recipient's live lease, and allocates the recipient's monotonic server sequence before publishing. Payload size is capped at 256 KiB. The publisher requires a live subscriber and waits for an acknowledgement marker with a five-second TTL; the marker contains no content. The receiver revalidates its fencing token, session status, and expiry before returning the event and must acknowledge only after successful WebSocket delivery.
- Pub/Sub is not durable: there is no offline queue or replay after broker/worker failure. A missing subscriber or missing acknowledgement fails closed. An acknowledgement timeout after sequence allocation now atomically closes the shared session, increments the cancellation generation, removes the invitation, and releases active-session indexes. This deliberately prefers ending the call over continuing with missing or out-of-order translated audio. This is an acknowledged best-effort ephemeral relay primitive. The Redis async transport coordinator, WebSocket route integration, lease renewal, cancellation watcher, and reconnect behavior are now implemented; production readiness still requires real multi-process failure/load evidence.
- A transport consumes only events addressed to its current fencing token. Reconnect discards stale undelivered media/control events, retains monotonic sequence cursors, and resumes from a server-issued cursor.
- Pub/Sub may be used as a wake-up hint, never as the source of truth. Consumers must recover missed wake-ups by reading the stream.
- Cancellation and revocation use a shared terminal/cancellation record plus a wake-up signal. Every worker hosting a provider task for that session must observe the record and cancel its local tasks. Provider tasks remain local; their authorization to continue is governed by shared active status and consent.
- A worker must re-check shared session status and participant consent before each provider stage and before publishing every output chunk. Redis unavailability means no new audio is accepted and no output is emitted.

### Controlled client reconnection

- Android and desktop expose an explicit `reconnect()` operation. They do not retry automatically and do not reconnect while an earlier socket is still active or connecting.
- Explicit user disconnect is terminal for that transport instance. A recoverable network/lease/coordination close leaves the instance eligible for an explicit reconnect; a new instance may be created when the bearer token must be refreshed.
- Every reconnect sends a fresh protocol start handshake. The backend authenticates the bearer token again, attaches a new participant transport, and obtains a fresh fencing token. A stale connection cannot continue to publish because Redis fencing rejects its old token.
- Client and server sequence cursors are reset locally before handshake. The server handshake is authoritative and replaces both cursors with its persisted next-client and next-server values. No client may send microphone frames before receiving the handshake response.
- Old-socket callbacks and buffered audio are discarded. Capture and playback are stopped on close; there is no retransmission, transcript replay, or continuation of a partially received utterance.
- A bearer token that has expired or been revoked is rejected by the backend. The caller must obtain a fresh authenticated token and create a new transport instance; the transport never refreshes credentials itself.
- Reconnection is explicit and session-scoped. It is not a promise that an ended session can be resumed: closed/expired/revoked sessions remain terminal and require a newly created, consented session.

### Client-facing recovery reasons

The WebSocket endpoint maps transport termination to stable close codes and non-sensitive reason tokens. Clients must stop microphone capture and playback on every terminal close; they must never replay buffered audio.

| Close code | Reason token | Client guidance |
|---|---|---|
| 4410 | `AGLI_RECOVERY:COORDINATION_UNAVAILABLE` | Shared Redis coordination was unavailable; reconnect only after service recovery. |
| 4411 | `AGLI_RECOVERY:LEASE_EXPIRED` | The participant lease expired or was fenced; reconnect with a fresh lease. |
| 4412 | `AGLI_RECOVERY:SESSION_ENDED` | Session expired, closed, or consent was revoked; do not reconnect to the old session. |
| 4413 | `AGLI_RECOVERY:PEER_UNAVAILABLE` | Peer delivery failed; reconnect only if the session remains active. |
| 4414 | `AGLI_RECOVERY:RECONNECT_REQUIRED` | A safe reconnect is required; interrupted utterances are discarded. |

Authentication, origin, and invalid-session failures retain their dedicated 4401, 4403, and 4404 close codes. Utterance rejection uses 4400 and is distinct from session termination. Close reasons contain no Redis error text, credentials, participant identity, or provider details. Android and desktop render actionable guidance from the close code and always stop capture/playback first.

### Temporary Redis/network interruption and lease recovery

- A transport lease is renewed on a worker-local monotonic schedule. The initial lease deadline is derived from the acquisition request start, not the host wall clock, and reserves a safety margin for clock and network uncertainty.
- A transient renewal error triggers bounded exponential retries (50 ms to 500 ms) only while the original lease is conservatively believed to remain valid. A failed renewal never extends that deadline.
- A successful renewal establishes a new conservative deadline using the renewal request start time and the configured lease TTL, less the safety margin.
- If Redis recovers before the deadline and the same fencing token is still authoritative, the transport may continue with its existing sequence cursors. No buffered audio, transcript, or provider output is replayed.
- If the deadline is reached, the connection fails closed, its provider pipeline is cancelled, and the client must reconnect with a new fencing token and server-issued sequence cursors. If another worker has acquired the lease, the old fencing token cannot renew or publish.
- Ordinary Redis operations still fail closed while Redis is unavailable. This retry window applies only to lease renewal; it does not permit accepting audio or emitting output without successful shared coordination.
- This is bounded recovery, not guaranteed availability. A Redis outage longer than the lease safety window terminates the transport rather than risking split-brain audio delivery.

### Provider-stage cancellation and stream ownership

- The WebSocket receive loop registers each utterance pipeline task with both the worker-local transport coordinator and, in Redis mode, the distributed cancellation hub. Disconnect, lease loss, participant revocation, session close, and expiry cancel the tracked task.
- Speech input is wrapped by `bounded_audio_chunks`. Closing or cancelling that wrapper explicitly closes its source iterator, which in turn terminates the WebSocket-backed utterance reader rather than leaving it suspended on another frame.
- STT is bounded by a stage timeout and the bounded input iterator is closed in `finally`. Translation is awaited in the same tracked task and cancellation propagates rather than being converted into a normal provider error. TTS output is a caller-owned async iterator, bounded and closed in `finally` after streaming or cancellation.
- Provider implementations are contractually required to propagate cancellation, close their own network/response resources, and not detach untracked background work. This is a provider contract, not proof that every third-party adapter obeys it; adapter-specific cleanup remains part of deferred verification.
- Before each synthesized audio chunk is yielded, the coordinator awaits an authoritative lifecycle read. A closed, expired, revoked, or no-longer-consenting participant therefore cannot continue receiving generated audio merely because a coroutine was created without being awaited.

### Reconnect handshake cursor semantics

- A new attachment receives the authoritative next client and server sequence cursors from the shared lease acquisition operation. The WebSocket `ready` or `waiting` handshake is itself a sequenced server event and consumes the server cursor.
- Therefore, the handshake's `next_server_event_sequence` is the sequence immediately after the emitted `ready`/`waiting` event, not the pre-handshake cursor returned by lease acquisition. The server computes it from the actual sequence assigned to that handshake event.
- Clients must reset their inbound server-event cursor from this server-issued handshake value on every successful reconnect. They must not carry a stale cursor from a previous socket or attempt to replay buffered audio from that socket.
- This is cursor resynchronization, not media recovery: Pub/Sub events missed while disconnected are not replayed. A delivery gap that was allocated but not acknowledged closes the session rather than allowing the participants to continue with ambiguous media ordering.

## 5. Redis operational and security requirements

- Use a dedicated AGLI key prefix and a Redis Cluster hash tag so every key participating in one Lua transaction is in the same slot.
- Require TLS-capable `rediss://` for remote Redis deployments; support explicit connection and operation timeouts.
- Use bounded connection pools and health checks. Do not block the event loop with synchronous Redis network calls; use an async Redis client for async transport operations.
- Fail closed on connection errors, script errors, malformed state, lease ambiguity, or version mismatch. Never fall back to a process-local manager while a deployment is configured for shared mode.
- Apply Redis ACLs restricted to the AGLI key prefix and required commands/scripts. Do not expose Redis credentials to clients.
- Avoid logging Redis keys containing user/session identifiers. Use opaque session IDs and keyed digests for sensitive lookup values.
- Key TTL must be at least the session's remaining lifetime plus a small bounded terminal-delivery grace period, never an arbitrary shorter TTL. Terminal records and queues must still have a strict maximum lifetime.
- Redis persistence/replication settings and failover behavior must be documented by deployment. A failover that can roll back accepted sequence counters is not safe unless the adapter fences the affected session and requires a fresh session.

## 6. Application integration requirements

### Current code boundary

The first implementation seam now exists as `LiveTranslationLifecycleStore` in `backend/app/agli/live_sessions.py`. It captures the lifecycle operations that a future authoritative store must implement: create, join, get, runtime authorization, close, leave, and owner revocation. The live translation pipeline now depends on this protocol rather than the concrete in-memory manager.

This is deliberately a narrow first seam, not a Redis implementation. The WebSocket transport still uses the in-memory manager's participant handles, queues, sequence cursors, and worker-local task registry. Those transport operations are not falsely included in the lifecycle protocol because their current return types and semantics are process-local. The in-memory transport now issues a fresh random attachment token on attach. Client-frame acceptance, utterance admission, pipeline-task registration, peer publishing, and detach compare that token, so a stale handler cannot mutate or disconnect a replacement attachment. Terminal server-sequence allocation accepts only the still-recorded token even after consent revocation has marked the participant disconnected; detach clears the token. This is a process-local fencing implementation, not a distributed lease. A separate `LiveTranslationTransportCoordinator` protocol and queue-free `LiveTransportAttachment` value now define the WebSocket transport boundary. The local manager exposes attachment creation, fenced detach, bounded event receive, frame admission, utterance/task coordination, peer publishing, and server sequence allocation through this contract. The WebSocket route now uses the opaque attachment metadata and `receive_event` instead of reading participant queue handles directly. Some operations still share the in-memory manager instance with lifecycle state, and the route's provider coordinator still receives the lifecycle manager; this is a local adapter seam, not a deployable distributed coordinator. The Redis implementation must provide shared leases/cursors/queues and cross-worker event delivery before multi-worker support can be enabled. Per-participant utterance admission is now atomically quota-enforced in Redis under the current lease and consent state. A privacy-preserving peer identity directory and atomic shared utterance quota primitive have now been added, but route composition and deployment activation remain outstanding.


## 6.1 Partial Redis primitive implementation

`backend/app/agli/redis_transport.py` now contains an async `RedisAGLILeaseStore` foundation. It uses one Redis hash per session (with a Redis Cluster hash tag) and Lua scripts for atomic participant lease acquisition, token-fenced release and renewal, exact-next client sequence acceptance, and server sequence allocation. Participant identifiers are represented in hash fields only by keyed HMAC digests. Lease expiry is calculated with Redis server time and bounded by the session's absolute expiry. Redis errors fail closed; this module has no process-local fallback.

This is deliberately not yet a `LiveTranslationTransportCoordinator` implementation. Redis lifecycle provisioning and an async lifecycle adapter now exist, but application settings do not select or inject them and the WebSocket route still uses the process-local coordinator. An acknowledged ephemeral Pub/Sub peer-event relay primitive now exists, including shared server sequencing and lease/consent checks. It does not persist audio or transcript payloads. The lease-managed binding is now available as an adapter. An encrypted peer identity directory now stores AES-GCM ciphertext in the session hash, with a 96-bit random nonce and session/participant-bound associated data. Its encryption key is domain-separated from the participant HMAC key; raw account IDs are never stored in Redis. Peer resolution first authenticates the caller through participant-scoped session access, requires both participants' audio consent (and cloud consent when required), and resolves only the single other participant. Lifecycle creation and invitation redemption write encrypted identity records in the same Lua transaction as their corresponding participant records. Read APIs redact ciphertext fields. Close and expiry transitions erase the encrypted identity fields immediately rather than retaining them through the terminal cleanup grace period. The directory is not yet composed into the FastAPI WebSocket route. The relay has no offline replay; full cross-worker delivery remains incomplete. The lease-managed connection now performs independent best-effort subscription closure and fenced lease release: failure in either cleanup operation does not skip the other, and incomplete cleanup is surfaced as a generic transport error without leaking Redis details.

The transport delivery requirement must also respect the no-media-persistence invariant: Redis Streams must not contain raw audio, transcripts, or synthesized audio. A future implementation must use Redis only for bounded control metadata/wake-up and lease coordination, with an explicitly ephemeral media relay or equivalent that does not persist conversation content. The current architecture must not claim cross-worker delivery until that design is implemented.

## 6.2 Atomic lifecycle primitives

The Redis module now also contains atomic session provisioning, participant-scoped lifecycle reads, single-use invitation redemption, and owner-close/participant-leave/owner-revoke transitions. Session creation writes immutable engine/language/processing metadata, owner identity pseudonym, explicit consent records, invitation digest, and absolute expiry in one Lua operation. Invitation redemption checks expiry, participant uniqueness/capacity, one-time digest, and separate cloud consent in one Lua operation. Lifecycle reads require participant membership and omit the invitation digest and owner pseudonym from returned state. Session keys expire after the session deadline plus a bounded one-day cleanup grace period.

These operations are consumed by `RedisLiveTranslationLifecycleAdapter`, which implements `AsyncLiveTranslationLifecycleStore`; it is not selected by `AppState` and does not replace the default in-memory adapter. Shared owner indexing, owner quota reservations, and owner-wide revocation are described in section 6.4. No multi-worker transport support is enabled.


## 6.3 Async lifecycle adapter boundary

An initial `RedisLiveTranslationLifecycleAdapter` now maps the Redis primitives to the AGLI lifecycle domain models for create, join, participant-scoped get, runtime resolution, close, and leave. It returns typed snapshots and runtime configuration and does not expose Redis hashes to API callers.

It is intentionally asynchronous. The application now defines `AsyncLiveTranslationLifecycleStore`. Both the Redis adapter and an `InMemoryAsyncLiveTranslationLifecycleAdapter` implement it. Authenticated HTTP lifecycle routes and the speech pipeline await this boundary; WebSocket transport continues to use the separate worker-local transport manager. AppState currently composes the in-memory adapter by default. Redis is not yet selected by configuration or enabled in deployment. Do not bridge this boundary by blocking the event loop or by silently falling back from Redis to local state. The Redis adapter now implements owner-wide lifecycle revocation using a shared owner index. Each terminal transition increments a durable per-session cancellation generation and publishes a content-free Pub/Sub wake-up. `RedisAGLICancellationHub` subscribes per active session, checks authoritative status and expiry using Redis server time, and cancels provider tasks registered on that worker. The WebSocket route supports an injected hub, but AppState does not yet configure one; Redis lifecycle/transport are therefore not enabled for production or multi-worker use.


## 6.4 Shared owner index, quota, and revocation

The Redis lifecycle adapter now reserves an owner-scoped active-session slot before provisioning. The owner index uses a keyed HMAC pseudonym rather than a raw account identifier and a sorted set whose scores are absolute session expiries. Single-key Lua operations prune expired reservations, reject creation when the configured owner quota (default three; constructor-bounded 1–20) or global quota (default 100; constructor-bounded 1–10,000) is reached, and reserve the session until its expiry. The owner and global indexes are reserved sequentially, not as a cross-slot transaction. A definitive global-quota rejection rolls back the owner reservation; an ambiguous Redis failure retains reservations until expiry. Session close/leave releases both reservations. If provisioning has an ambiguous network outcome, the reservation is intentionally retained until expiry rather than risking an active session that is absent from the owner index.

Owner-wide revocation atomically snapshots the owner's indexed sessions. Entries are retained until each session has been terminally transitioned and released, so an interrupted revocation can be retried. Missing, expired, and already-closed sessions are treated as terminal; Redis or unexpected failures stop the operation and preserve remaining index entries. A retry may also close sessions created after an interrupted attempt, which is fail-safe for account revocation. New sessions created after a completed revocation can reserve capacity normally.

These owner-index operations are individually atomic within one owner-index key. They are not one cross-key transaction with each session hash; the reservation-first/expiry-recovery design avoids claiming cross-slot atomicity. Global and per-owner quotas are implemented as separate shared indexes with bounded expiry. They are not a single atomic cross-slot transaction. The Redis cancellation hub and WebSocket hook provide the fan-out mechanism when composed on each worker. Deployment composition, worker lifecycle management, and real multi-process verification remain outstanding. The Redis adapter remains opt-in and is not composed by `AppState`.


## 6.5 Distributed cancellation signal and worker-local task cancellation

Every successful Redis terminal transition (`owner_close`, `participant_leave`, or `owner_revoke`) increments `cancellation_generation` in the authoritative session hash and publishes only that generation on a session-scoped Pub/Sub channel. The message contains no identity, transcript, audio, invitation, or provider data. Pub/Sub is a wake-up hint only; it is not treated as durable delivery.

`RedisAGLICancellationHub` tracks provider tasks local to one worker and subscribes while that worker hosts a session. It subscribes before checking the authoritative session status, so a transition immediately before subscription is still observed. It checks both status and absolute expiry using Redis server time, and cancels local provider tasks if the session is missing, terminal, expired, or shared coordination fails. A worker that misses a Pub/Sub notification will detect the terminal state on the next bounded poll. The WebSocket route can include this watcher when a hub is injected into AppState and registers its current utterance task with the hub.

The Redis hub is composed by AppState in explicit Redis mode, and each active WebSocket starts a bounded per-session watcher. Provider tasks remain worker-local: if a worker process crashes, its operating system terminates those tasks; the participant lease then expires in Redis. The surviving participant detects the expired peer lease from the authoritative lifecycle snapshot and receives a sequenced `peer.disconnected` event. After a successful peer reattachment, the state transition is reported as `peer.connected`. This is crash detection and safe status notification, not provider-task migration or session continuation on the crashed worker.

### 6.5.1 Worker crash and peer lease recovery

- Every attached participant renews a Redis lease independently of the WebSocket request task. If a worker process exits, its local provider tasks and WebSocket terminate with the process; the lease stops renewing and expires within the configured bounded lease window.
- The surviving WebSocket polls the authoritative lifecycle snapshot on a short bounded receive timeout. It emits a sequenced `peer.disconnected` event when the other participant's lease expires and `peer.connected` after a new attachment is established.
- A disconnected participant's in-flight utterance is not migrated, replayed, or resumed. The surviving client must wait for a fresh peer attachment and submit a new utterance. Shared sequence cursors remain authoritative; ambiguous unacknowledged delivery closes the session.
- This does not provide transparent failover of provider execution. It provides bounded detection and safe interruption. Real process-kill, lease-expiry, reconnect, and two-worker behavior remain acceptance items for the deferred verification phase.

### 6.5.2 Client peer-presence event handling

- The server emits `peer.disconnected` and `peer.connected` as ordinary sequenced JSON events. Both Android and desktop validate them through the same monotonic server-event cursor as transcript, control, ping, and audio events.
- On `peer.disconnected`, clients disable push-to-talk, stop microphone capture, and stop playback. They retain the session UI so the participant can wait for the peer to reconnect or end the session.
- On `peer.connected`, clients restore the ready state and permit a new explicit push-to-talk action. An interrupted utterance is never restarted automatically.
- `session.ping` is a sequenced liveness event and does not change the conversation state. The initial `waiting` handshake is not treated as a ready connection.
- These presence events describe the other participant's Redis lease, not a guarantee that their microphone, provider, or network is currently healthy.

### 6.6 Awaitable WebSocket transport boundary

The WebSocket route now depends on an awaitable transport facade rather than calling the synchronous process-local manager directly. `AsyncLiveTranslationTransportCoordinator` defines awaitable attach/detach, client sequencing, utterance admission, pipeline-task registration, peer publication, server sequencing, and event reception. `InMemoryAsyncLiveTranslationTransportAdapter` preserves current single-process behavior while satisfying that contract, and AppState composes it explicitly. The route awaits all transport operations, including sequence acceptance for incoming audio/control frames. This removes the sync-only route dependency and creates a clean injection seam for a Redis-backed implementation; it does not itself activate Redis or enable cross-worker routing. The existing in-memory manager remains the active implementation. A Redis-backed `RedisAsyncLiveTranslationTransportAdapter` now implements the awaitable contract: it creates lease-fenced participant connections, resolves peers through the encrypted lifecycle directory, enforces the shared utterance quota and client sequence cursor, relays peer events, allocates shared ping sequences, and acknowledges relay events only after the WebSocket send completes. Redis-assigned `event_sequence` values are preserved by the route rather than allocated a second time. Attach failures release the lease; detach cancels worker-local pipeline tasks and closes the subscription/lease. Cloud-enabled relay publication independently verifies both participants' cloud consent.

## 7. Application integration and deployment controls

The Redis lifecycle and transport adapters are now composed by AppState during application startup when explicitly selected. Configuration:

- AGLI_LIVE_BACKEND=memory is the default and preserves single-process behavior.
- AGLI_LIVE_BACKEND=redis selects the shared lifecycle, fenced WebSocket transport, and distributed cancellation hub.
- Redis mode requires AGLI_LIVE_REDIS_URL and AGLI_LIVE_REDIS_HMAC_KEY (at least 32 UTF-8 bytes), plus optional key-prefix, timeout, and quota settings.
- Production rejects non-TLS redis:// URLs. Redis is pinged during startup; missing configuration, connection failure, or adapter initialization failure aborts startup. There is no fallback to process-local state.
- The WebSocket route starts a per-session cancellation watcher on each worker and stops it when the connection ends. It also supervises the transport lease-renewal task; a lost/expired lease terminates the WebSocket instead of allowing it to continue sending or accepting audio under stale ownership. The watcher treats Redis session state as authoritative and cancels worker-local provider tasks when the session is terminal or shared coordination becomes unavailable. Provider-task registration checks the authoritative session status under the same worker-local lock used by cancellation, preventing a task from registering after a watcher has already observed revocation. Logout, account deletion, and account-session revocation now call the selected asynchronous lifecycle adapter, so Redis-backed sessions are revoked rather than only touching the legacy in-memory manager.
- The Redis transport supports an owner attaching while an invitation is pending; utterances remain blocked until the second participant joins and peer identity can be resolved.
- The peer event relay uses transient Redis Pub/Sub plus acknowledgement-after-send. It is not a durable queue and does not replay events after disconnect. Clients reconnect and resume using shared sequence cursors.
- Process-local mode remains single-worker only. Redis mode has implementation and configuration support, but multi-worker production readiness remains gated on the acceptance evidence below.
## 8. Required acceptance evidence before multi-worker support

The Redis adapter is implemented and selectable, but multi-worker production readiness is not established until the following are tested against real Redis and at least two independent application processes:

- Concurrent invitation redemption: exactly one join succeeds.
- Concurrent attach: at most one live lease per participant.
- Stale worker detach cannot disconnect a newer transport.
- Client and server sequence allocation remains strictly monotonic across workers and reconnects.
- Peer event delivery reaches a participant connected to a different worker, in order, without replay after reconnect.
- Queue saturation fails closed without silent payload loss.
- Leave, close, expiry, logout, and account revocation cancel provider tasks on every worker.
- Redis outage during every lifecycle operation fails closed; recovery does not reset consent, session status, or sequence cursors.
- Expiry is enforced using shared time and bounded TTLs.
- No raw audio/transcript/invitation token appears in Redis keys, values, logs, or metrics.
- Cluster-slot behavior, failover, and persistence rollback are exercised.
- Load tests establish bounded memory, queue depth, Redis operations, and provider task counts.

Until these gates have evidence, treat Redis mode as an integration-ready implementation under verification, not a production-certified multi-worker deployment. Do not claim multi-worker readiness based on code presence or successful startup alone.
