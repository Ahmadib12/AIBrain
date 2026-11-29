# M17 — Agent Worker Supervision and Recovery

**Status:** Design baseline recorded. The worker registry, supervisor coordination, and continuous supervision runtime are not yet implemented. Existing task/run leases and fencing are foundations, not proof of a complete supervisor.

## Objective

Add a durable, owner-scoped worker control plane that can register workers, track liveness, detect lost workers, and coordinate safe recovery without allowing stale workers or competing supervisors to overwrite newer state.

M17 supervises trusted AIBrain worker processes. It does not execute arbitrary agent code, enable consequential tools, or relax the existing owner authorization boundary.

## Existing foundations (audited on 2026-11-28)

The current development branch already contains:

- Atomic task claims with worker identity, lease token, monotonically increasing lease generation, heartbeat timestamp, and expiry.
- Task heartbeat renewal and stale-lease takeover with stale-worker fencing.
- Run-level executor identity, execution token, execution generation, and execution lease expiry.
- Conditional run transitions that reject stale execution tokens.
- Conservative recovery rules: uncertain external dispatch outcomes remain `outcome_unknown`; automatic retry is prohibited.
- PostgreSQL row-locking paths and independent-process acceptance tests for several task/run races.
- Owner-authenticated task and run APIs.

The current design still uses caller-supplied worker IDs on task claim/heartbeat. There is no independent durable worker identity/lifecycle registry or supervisor lease/leadership record. Task heartbeat is not the same as worker-process liveness. A task lease alone cannot establish that a worker is healthy, registered, authorized for a queue, or still connected.

## Security and correctness invariants

1. Every worker record is scoped to one owner or to an explicitly configured trusted deployment scope. Owner-scoped APIs never expose another owner's workers.
2. Worker registration authenticates the worker. A caller-provided worker ID is an identifier, not proof of identity.
3. Worker identity, owner binding, registration generation, and credential/key binding cannot be silently reassigned.
4. Worker states are explicit: `starting`, `healthy`, `degraded`, `stopping`, `stopped`, and `lost`. Only authenticated lifecycle operations and supervisor decisions may change them.
5. Heartbeats are authenticated, bounded, monotonic with respect to registration generation, and rejected after credential revocation, worker replacement, or supervisor fencing.
6. Database-authoritative time governs heartbeat and lease expiry. Do not use worker-supplied timestamps to decide liveness.
7. A worker heartbeat proves only that the authenticated process contacted the control plane. It does not prove task correctness or external-action completion.
8. Supervisors coordinate through durable leases/fencing or an equivalent atomic ownership mechanism. Two supervisors must not both act as the current recovery authority.
9. Every supervisor mutation is conditional on the current supervisor token/generation and current worker/task/run state.
10. Recovery consults task/run execution state and dispatch evidence. Work known not to have crossed an external side-effect boundary may be safely requeued; uncertain outcomes remain `outcome_unknown` and require explicit reconciliation.
11. A worker marked `lost` cannot renew leases, complete tasks, commit run results, or mutate control-plane state using stale credentials/tokens.
12. Worker registration, heartbeat, state transitions, supervisor takeover, failure detection, recovery decisions, and operator actions are append-only audited events. Logs must not contain bearer tokens, lease tokens, private keys, or raw credentials.
13. Worker presence, health, or registration never grants agent capabilities, tool permissions, owner consent, or execution authorization.
14. SQLite behavior remains supported. PostgreSQL locking and database-time semantics must be explicit and tested. Do not enable PostgreSQL AppState composition as part of this milestone unless the full application acceptance gate is independently satisfied.

## Proposed implementation slices

### M17.1 — Worker identity and registry

- Define a worker record with opaque ID, owner/deployment scope, display name, worker kind, supported queue/capability labels, lifecycle state, registration generation, created/updated timestamps, last heartbeat, and current credential/key reference.
- Separate immutable worker identity from replaceable registration sessions/credentials.
- Authenticate registration and heartbeat with a narrowly scoped worker credential or signed proof; store only a verifier/public key, never a reusable plaintext secret.
- Prevent duplicate active registrations and cross-owner identity reuse.
- Provide authenticated owner/operator list and detail views with pagination and safe metadata only.

### M17.2 — Heartbeat and liveness state machine

- Add bounded heartbeat interval and expiry configuration.
- Use database time for expiry decisions.
- Reject stale registration generations and replayed/invalid heartbeat proofs.
- Define deterministic state transitions and grace windows for `healthy` → `degraded` → `lost`.
- Treat graceful shutdown separately from unexpected loss.
- Record lifecycle and failure events without exposing secrets.

### M17.3 — Supervisor authority and coordination

- Add a durable supervisor lease with opaque token and monotonically increasing generation.
- Acquire, renew, and take over supervisor authority atomically.
- Use PostgreSQL row locks/conditional updates and SQLite transaction semantics.
- Fence an expired or replaced supervisor from all later mutations.
- Ensure multiple supervisors can run concurrently without duplicate recovery decisions.
- Do not assume a process-local lock is distributed coordination.

### M17.4 — Safe worker/task/run reconciliation

- Detect workers whose authenticated heartbeat has expired.
- Associate worker loss with current task and run execution identities.
- Revalidate task lease token/generation and run execution token/generation inside the recovery transaction.
- Requeue only work proven not to have crossed a side-effect boundary.
- Mark uncertain in-flight dispatches `outcome_unknown`; never retry automatically.
- Make recovery idempotent and auditable.
- Ensure a recovered task cannot be completed by the former worker.

### M17.5 — Operator controls and observability

- Provide authenticated owner/operator endpoints to list workers, inspect safe health/failure history, request graceful stop, and trigger permitted reconciliation.
- Do not provide an endpoint that lets a worker declare itself healthy without valid authentication.
- Expose counts, timestamps, state categories, and correlation IDs; never expose secrets or raw lease/credential tokens.
- Make operator actions auditable and rate-limited.

## Required adversarial acceptance tests

- Duplicate registration and cross-owner access.
- Invalid, replayed, expired, and stale-generation heartbeat.
- Delayed heartbeat after a worker has been replaced or marked lost.
- Graceful shutdown versus heartbeat and supervisor detection races.
- Worker crash before task claim, during task execution, and during external dispatch.
- Two supervisors concurrently acquiring authority and recovering the same work.
- Supervisor lease expiry, takeover, restart, and stale-supervisor mutation rejection.
- Worker lease expiry followed by takeover; old worker cannot heartbeat or complete.
- Run execution generation rollover; old executor cannot commit a result.
- Recovery idempotency and append-only audit integrity.
- PostgreSQL independent-process concurrency tests using real PostgreSQL.
- SQLite regression tests preserving existing semantics.
- Account deletion and worker credential revocation behavior.

## Completion gate

M17 is complete only when all of the following are demonstrated:

1. A worker can register with authenticated identity and appears in the owner-scoped registry.
2. Valid heartbeats update liveness using database-authoritative time.
3. Missing heartbeats cause deterministic degraded/lost transitions.
4. Only the current supervisor generation can make recovery decisions.
5. Concurrent supervisors cannot duplicate or corrupt recovery.
6. Eligible work is recovered safely; uncertain external outcomes remain unknown.
7. Former workers and former supervisors are fenced from all later mutations.
8. Every lifecycle and recovery decision is auditable.
9. SQLite and real PostgreSQL acceptance tests pass.
10. Documentation clearly distinguishes tested process-level behavior from deployed, continuously running production supervision.

## Explicit non-goals

- No arbitrary shell, browser, or code execution.
- No automatic capability grants or permission escalation.
- No state-changing/consequential tool execution enablement.
- No claim of production availability or continuous supervision without a deployed supervisor service and operational monitoring.
- No automatic retry of an uncertain external side effect.
- No enabling of PostgreSQL AppState composition solely because worker-specific repository tests pass.

## Implementation status — M17.1

The M17.1 implementation is present on branch feat/m17-worker-registry and is under review in PR #16.

Implemented in this slice:

- Owner/deployment-scoped worker identities with stable instance keys and duplicate-active-registration protection.
- Separate worker credential records with high-entropy bearer secrets returned once; only SHA-256 verifiers are persisted.
- Credential rotation through monotonic registration generations; stale generations and revoked/expired credentials are rejected.
- Worker-authenticated heartbeats with database-authoritative receipt time and strictly increasing sequence numbers.
- Append-only lifecycle, credential, and heartbeat evidence with database guards.
- Owner-scoped registration, list/detail, event history, lifecycle, rotation, and revocation API routes.
- SQLite migrations 49–53 and PostgreSQL migrations 40–44.
- Account-erasure cleanup and focused repository/API/migration tests.

Verification is not complete until CI passes and the PostgreSQL migrations and concurrency behavior are exercised against a real PostgreSQL service. The PostgreSQL AppState remains intentionally disabled. This implementation does not provide a continuously running supervisor or automatic lost-worker recovery.

## Next implementation task — M17.2

M17.2 adds configurable heartbeat, degraded, and lost thresholds plus database-time
liveness detection. Authenticated heartbeats restore `starting` or `degraded`
workers to `healthy`; stale and replayed sequences remain fenced. Authenticated
graceful shutdown transitions a worker to `stopping`, while database-time
detection transitions missing or stale workers to `degraded` and then `lost`.
Lost workers have their credentials revoked and credentials cannot be renewed
through the registry.

The implementation does not yet provide a continuously deployed supervisor
process, durable supervisor lease, task/run reconciliation, or automatic
recovery. Preserve all current task/run lease and execution-fencing fields.

## Implementation status — M17.3

M17.3 adds an owner/deployment-scoped database supervisor lease. A lease carries
a monotonic generation and opaque fencing token, and database time determines
expiry. Acquisition, renewal, takeover, release, stale-fence rejection and
lease audit events are implemented for SQLite and PostgreSQL. PostgreSQL uses
row locks and conditional updates; SQLite uses immediate write transactions.

M17.3 does not run a continuously deployed supervisor process.

## Implementation status — M17.4

M17.4 adds safe reconciliation entry points gated by a current supervisor lease.
Recovery only requeues task claims that are expired and have no in-flight or
dispatch evidence. Dispatch-started and outcome-unknown evidence remains
unknown and is never retried automatically. Existing task/run fencing tokens
and generations remain authoritative.

## Implementation status — M17.5

M17.5 adds owner-authenticated supervisor status and lost-worker reconciliation
API operations plus safe status/recovery counts. Secrets and fencing tokens are
not exposed by status responses.

An opt-in `WorkerSupervisionRuntime` is started from application lifespan only
when `worker_supervision_enabled=true`. It performs bounded liveness detection,
acquires/renews deployment leases, and gates reconciliation through the durable
supervisor fence. This is executable runtime supervision but is not a claim of
deployed or production availability.
