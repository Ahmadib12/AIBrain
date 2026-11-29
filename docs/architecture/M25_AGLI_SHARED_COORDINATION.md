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
- For media/control peer delivery, Pub/Sub carries the transient bounded event itself and is acknowledged after socket delivery; it is intentionally not durable and has no replay stream. For cancellation, Pub/Sub carries only a content-free wake-up generation; each worker then reads authoritative session status and polls within a bounded interval to detect missed notifications.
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

## 6. Implemented lifecycle, transport and recovery

### 6.1 Authoritative lifecycle and Redis state

`RedisAGLILeaseStore` and `RedisLiveTranslationLifecycleAdapter` implement the asynchronous lifecycle boundary used by the application. Session provisioning stores immutable language/engine/processing metadata, absolute expiry, explicit participant consent, invitation digest, HMAC-pseudonymized participant fields, and encrypted participant identity records. Invitation redemption is atomic and single-use. Participant-scoped reads redact invitation digests, owner pseudonyms, lease tokens and internal identity ciphertext.

Lifecycle transitions cover owner close, participant leave, owner revocation and expiry. Terminal transitions remove invitation/identity material, advance a durable cancellation generation and publish a content-free wake-up. Owner/global quota reservations are expiry-bounded and released on terminal transitions. Owner-wide revocation is retryable after partial failure. Owner/global indexes are separate keys; their reservations are intentionally not represented as one cross-slot atomic transaction.

### 6.2 Shared leases, fencing and ordered cursors

Per-session state uses a Redis Cluster hash tag so Lua operations over the session hash remain single-slot atomic. Participant field names use keyed HMAC digests. Redis server time governs lease expiry. Atomic operations acquire, renew and release participant leases; validate the current fencing token; enforce exact-next client sequence acceptance; and allocate server event/audio sequence numbers.

A stale worker cannot renew, publish, detach a replacement connection, or continue after its lease expires. Terminal events are separately permitted to consume a sequence after lifecycle termination where required for close notification. Lease and session errors fail closed; Redis mode has no process-local fallback.

### 6.3 Cross-worker peer delivery and cancellation

`RedisAsyncLiveTranslationTransportAdapter` implements the asynchronous WebSocket transport coordinator. It acquires a fresh fencing token on attach, resolves the other participant through the encrypted identity directory, enforces consent and utterance quota, publishes bounded peer events through transient Redis Pub/Sub, allocates the recipient's sequence atomically, and acknowledges only after the WebSocket send succeeds.

Pub/Sub is ephemeral, not a durable queue. It does not replay media after a subscriber or worker interruption. If a peer event is not acknowledged, the session is closed atomically to avoid continuing across an ambiguous sequence gap. Raw audio, transcripts, synthesized media and provider credentials are never stored in Redis.

The distributed cancellation hub subscribes per active session, checks authoritative session status and expiry, and cancels provider tasks local to that worker. Each WebSocket supervises its lease-failure and cancellation tasks. A crashed worker's provider tasks terminate with the process; the lease expires and the surviving participant observes peer disconnection. Provider execution is not migrated to another worker.

### 6.4 Persisted participant recovery state

Each participant has a Redis-backed transport state:

- `pending`: session participant exists but has not attached a transport yet.
- `connected`: a valid, unexpired fencing lease is active.
- `disconnected`: a transport detached or its lease expired.

Explicit detach stores a server-timestamped interruption reason. A lifecycle read detects expired leases using Redis server time, removes the expired fencing token, and persists `lease_expired`. A subsequent attach records a monotonically increasing recovery generation and the prior interruption reason/time before issuing a new lease. The attach path also detects an expired prior lease if it runs before a lifecycle read. Recovery metadata contains no media and does not imply utterance replay or provider-task resumption.

The session lifecycle remains authoritative: closed, expired or revoked sessions are terminal and cannot be revived by a new transport lease. Active sessions can accept a fresh transport after a recoverable interruption, subject to current authentication, participant membership, consent, expiry and fencing checks.

### 6.5 Client reconnect contract

Android and desktop reconnect only after an explicit caller/user action. They reject overlapping connections and explicit reconnect after user disconnect. Every new socket performs a fresh authenticated protocol handshake. The server returns persisted next-client and next-server sequence cursors and issues a new fencing lease. Clients discard old-socket callbacks, stop microphone capture and playback, and discard interrupted utterances. No automatic retry, audio replay, transcript replay or continuation of partially received utterances occurs. If authentication has expired, the caller must obtain a fresh bearer token and construct a transport with it; the transport does not refresh credentials.

### 6.6 AppState composition and deployment controls

During application lifespan startup, AppState selects the configured backend:

- `AGLI_LIVE_BACKEND=memory` retains the process-local lifecycle/transport and is single-worker only.
- `AGLI_LIVE_BACKEND=redis` initializes Redis, pings it, and composes the Redis lifecycle adapter, fenced asynchronous transport coordinator and distributed cancellation hub.
- Redis mode requires `AGLI_LIVE_REDIS_URL` and `AGLI_LIVE_REDIS_HMAC_KEY` (at least 32 UTF-8 bytes), plus optional prefix, timeout and quota settings.
- Production rejects non-TLS `redis://` connections. Startup failure aborts; there is no silent fallback to in-memory state.
- The WebSocket route uses the selected asynchronous transport, starts a per-session cancellation watcher when configured, and supervises transport lease failure. Logout, account deletion and account-session revocation call the selected lifecycle adapter.
- Shutdown closes active Redis transports before closing the Redis client and restores the in-memory baseline for a later AppState lifespan.

Redis mode is implemented and selectable, but implementation presence is not production certification. Pub/Sub is ephemeral and multi-worker acceptance evidence remains mandatory.

## 7. Operational invariants and known limits

- Never persist raw audio, transcripts, synthesized audio, raw invitation tokens, provider credentials or user account identifiers in Redis keys/values, logs, metrics, traces or dead-letter records.
- Redis errors fail closed. Do not fall back to local state while Redis mode is selected.
- Session and participant consent, expiry, membership, quota, sequence and fencing checks are authoritative server-side.
- An ambiguous unacknowledged peer event terminates the session rather than permitting a sequence gap or media loss to be hidden.
- Worker crash detection interrupts work; it does not migrate provider tasks or transparently resume an utterance.
- Pub/Sub carries transient bounded events and content-free cancellation hints; it is not durable media storage.
- Owner/global quota reservations are individually atomic but are not one cross-slot transaction. Their reservation-first and expiry cleanup behavior must remain documented.
- Redis persistence, replication, cluster and failover settings are deployment responsibilities. Any rollback that could regress accepted sequence cursors must fence affected sessions and require a new session rather than silently reuse stale state.
- Process-local mode is single-worker only. Redis multi-worker production readiness remains gated on the acceptance evidence below.

## 8. Required acceptance evidence before multi-worker support

The Redis adapter is implemented and selectable, but multi-worker production readiness is not established until the following are tested against real Redis and at least two independent application processes:

- Concurrent invitation redemption: exactly one join succeeds.
- Concurrent attach: at most one live lease per participant.
- Stale worker detach cannot disconnect a newer transport.
- Client and server sequence allocation remains strictly monotonic across workers and reconnects.
- Peer event delivery reaches a participant connected to a different worker, in order, without replay after reconnect.
- Queue saturation fails closed without silent payload loss.
- Leave, close, expiry, logout, and account revocation cancel provider tasks on every worker.
- Redis outage during every lifecycle operation fails closed; recovery does not reset consent, session status, transport recovery generation, or sequence cursors.
- Explicit detach and worker-crash lease expiry persist the correct participant interruption reason; a later attach advances the recovery generation and receives a fresh fencing token.
- Reconnect from both ready and waiting handshakes restores the server-issued client and server cursors.
- Expiry is enforced using shared time and bounded TTLs.
- No raw audio/transcript/invitation token appears in Redis keys, values, logs, or metrics.
- Cluster-slot behavior, failover, and persistence rollback are exercised.
- Load tests establish bounded memory, queue depth, Redis operations, and provider task counts.

Until these gates have evidence, treat Redis mode as an integration-ready implementation under verification, not a production-certified multi-worker deployment. Do not claim multi-worker readiness based on code presence or successful startup alone.
