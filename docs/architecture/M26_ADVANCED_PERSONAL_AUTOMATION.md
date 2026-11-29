# M26 — Advanced Personal Automation

## Objective

Introduce user-owned, bounded personal workflows that can be scheduled, reviewed, paused, cancelled, and audited. M26 builds on the existing identity, tool-authorization, agent lifecycle, multi-agent planning, worker supervision, and immutable execution-history foundations. It does not create an unrestricted autonomous agent.

## M26A implementation delivered in this branch

### Workflow definitions

- Authenticated owner-scoped workflow CRUD/read surfaces.
- Versioned-by-schema JSON trigger and ordered step snapshots.
- Supported schedule triggers: recurring interval (60 seconds to 30 days) and one-time timezone-aware ISO timestamp.
- Bounded definition: 1–20 steps, 1–500 characters per step, 120-character name, 1,000-character description.
- Draft-by-default. Activation requires an explicit confirmation field from the authenticated owner.
- Active workflows can be paused; any non-archived workflow can be archived.
- Archiving cancels pending review proposals.

### Scheduler and review queue

- Lifespan-owned scheduler worker scans due workflows at a bounded configurable interval.
- Due schedules create an owner-scoped `pending_review` run containing a snapshot of the steps as they existed at scheduling time.
- A unique workflow/scheduled-time key prevents duplicate run creation after worker restarts or overlapping scans.
- Recurring schedules advance from the scan time rather than generating an unbounded catch-up backlog.
- One-time schedules pause after producing their single proposal.
- Owners may accept or reject each proposal. Review decisions and workflow transitions are append-only audit events.
- Worker shutdown waits for in-flight database work before application database shutdown.

### Security and autonomy boundary

- All routes require the existing authenticated user dependency; all reads and writes are owner-scoped.
- Request models reject unknown fields. Schedule and workflow payloads are bounded and validated.
- Activation is an explicit user action. Scheduling itself never implies consent to execute a tool.
- A due run is only a proposal. Accepting a proposal records owner review; it does **not** execute tools, call external providers, send messages, spend money, alter files, or trigger device actions.
- Any future execution adapter must route each action through the existing tool contract, authorization, passkey approval, risk policy, conformance certification, execution-attempt lifecycle, and unknown-outcome reconciliation. Workflow acceptance cannot replace action-specific approval.
- No model-generated or retrieved content can create/expand permissions, modify a workflow's active status, or approve a run.
- No autonomous schedule creation, behavioral inference, external integrations, or agent self-modification is enabled.

## API surface

- `POST /api/v1/automation/workflows`
- `GET /api/v1/automation/workflows`
- `GET /api/v1/automation/workflows/{workflow_id}`
- `POST /api/v1/automation/workflows/{workflow_id}/activate`
- `POST /api/v1/automation/workflows/{workflow_id}/pause`
- `POST /api/v1/automation/workflows/{workflow_id}/archive`
- `GET /api/v1/automation/runs`
- `POST /api/v1/automation/runs/{run_id}/review`
- `GET /api/v1/automation/workflows/{workflow_id}/events`

## Persistence

Migration 59 adds owner-scoped workflow definitions, immutable workflow events, scheduled run snapshots, status constraints, unique scheduled-run identity, and due/owner indexes. Account deletion cascades workflow data and its audit events in the same account-erasure boundary used by the application.

## M26B–M26E implementation status

### M26B — Typed bounded workflow execution foundation

- Added immutable, digest-checked action graphs with at most 20 typed tool nodes.
- Node identifiers, tool IDs, JSON argument size, dependencies, acyclic ordering,
  deadlines, bounded timeouts, and compensation descriptors are validated.
- A reviewed run can be prepared into immutable per-step intents with stable
  per-run/per-node idempotency keys.
- Each step begins in `awaiting_authorization`; workflow approval is not tool
  authorization and does not grant permissions.
- Prepared steps are inspectable through authenticated owner-scoped APIs.
- Expired step deadlines are materialized as blocked intents. Owners can cancel an
  accepted run while all steps are unstarted; cancellation refuses to conceal a
  running or uncertain action.
- **Dispatch remains disabled.** The existing external dispatcher is not wired
  into the application gateway. No workflow code calls it or bypasses tool
  contracts, conformance certification, passkey authorization, execution
  attempts, or unknown-outcome reconciliation. A later integration must bind
  every step to the existing authorized tool-request lifecycle and stop on
  unknown outcomes before dependent steps can proceed.
- Compensation is metadata only. No compensation action is automatically run.

### M26C — Agent-assisted planning foundation

- Agent/planner proposals are stored separately from workflows and remain
  `pending_owner_review`.
- Proposal graphs pass the same typed DAG validation as owner-authored graphs.
- Explicit owner approval is required before a proposal can create a workflow.
- The created workflow remains a draft and still requires explicit activation.
- The planner label is caller-supplied metadata, not an authenticated agent identity.
  Generated plan content and prior approval do not grant tool capabilities or
  passkey approval.
- The proposal API accepts a plan from the existing planner boundary; it does
  not claim autonomous coordinator-to-automation execution is connected.

### M26D — Personal trigger consent foundation

- Added owner-scoped, source-specific trigger consent records with explicit
  scopes, consent version, and revocation.
- Trigger event persistence is append-only and deduplicates source event IDs
  within a consent grant.
- Event ingestion requires a configured cryptographic source-verifier
  callback. No verifier is configured in the application yet, so external
  trigger ingestion fails closed. There is no public endpoint that lets a
  caller assert that an event is authentic.
- Existing calendar/device/integration adapters are not yet wired as trusted
  event producers. Revoking consent prevents subsequent accepted events.

### M26E — Cross-device encrypted continuity foundation

- Added opaque ciphertext synchronization for device-bound sessions only.
- Any active device-bound session for the owner can read or update the shared
  owner/collection ciphertext record. The server verifies the active session
  device, ciphertext base64, byte limit, and SHA-256 digest; it does not decrypt
  or interpret the payload.
- Optimistic version checks reject stale writes and return a conflict instead
  of silently overwriting newer state.
- Sync history is append-only. Revoked devices cannot read or write their
  synchronized state.
- Conflict merging remains an explicit client/owner decision; this API does
  not merge competing encrypted payloads. Secure cross-device key provisioning,
  key rotation, and recovery remain client-side acceptance work.

## New authenticated API surface

- `POST /api/v1/automation/graphs/workflows` — create a typed-graph workflow draft.
- `GET /api/v1/automation/graphs/workflows/{workflow_id}` — inspect the graph and digest.
- `POST /api/v1/automation/runs/{run_id}/prepare` — materialize step intents after owner review.
- `POST /api/v1/automation/runs/{run_id}/cancel` — cancel unstarted intents.
- `GET /api/v1/automation/runs/{run_id}/steps` — inspect step authorization states.
- `POST /api/v1/automation/agent-proposals` — submit a planner proposal.
- `GET /api/v1/automation/agent-proposals/{proposal_id}` — inspect a proposal.
- `POST /api/v1/automation/agent-proposals/{proposal_id}/review` — approve or reject a proposal.
- `POST /api/v1/automation/trigger-consents` — grant source-specific consent.
- `POST /api/v1/automation/trigger-consents/{consent_id}/revoke` — revoke consent.
- `PUT /api/v1/automation/sync` and `GET /api/v1/automation/sync/{device_id}/{collection}` — device-bound opaque ciphertext sync.

## Acceptance gates (deferred by project direction)

- Unit/API tests for graph validation, dependency cycles, immutable step intents,
  approval separation, proposal review races, trigger revocation, and sync conflicts.
- M26B gateway integration proving each action uses the existing authorized
  tool-request lifecycle, including passkey, conformance, idempotency, and
  unknown-outcome reconciliation.
- Trusted trigger verifier and authenticated source adapters for each enabled
  event type; no trigger producer is enabled until then.
- Cross-device key management, client encryption/decryption, conflict UX,
  device-revocation propagation, and multi-device acceptance.
- Multi-process scheduler, worker restart, clock skew, concurrency, shutdown,
  and missed-scan recovery.
- Android/desktop workflow UX and accessibility review.
- Account erasure coverage for all M26 records.

No tests, builds, CI, or device checks were run. Verification remains deferred
by explicit project direction. M26B–M26E foundations are implemented, but
M26 is not acceptance-complete and external workflow execution, authenticated
trigger ingestion, and full cross-device conflict resolution remain gated.
