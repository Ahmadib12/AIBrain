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

## Remaining M26 implementation stages

1. **M26A — Schedule and review foundation:** implemented in this branch; tests authored but not run.
2. **M26B — Bounded workflow execution:** introduce a typed action graph and executor that delegates every action to existing authorization/tool execution. Add per-step leases, cancellation, deadlines, idempotency, compensation metadata, and explicit outcome reconciliation. Do not enable consequential actions by default.
3. **M26C — Agent-assisted planning:** allow the existing multi-agent coordinator to propose workflow drafts only. Plans must be inspectable, dependency-validated, and owner-approved before being saved; agent roles never receive permissions by inference.
4. **M26D — Personal triggers and integrations:** add opt-in event triggers (device, calendar, memory, integration) only after source-specific consent, revocation, provenance, rate limits, and event authenticity are enforced.
5. **M26E — Cross-device continuity:** synchronize workflow definitions and review state using existing device identity, encrypted sync, conflict handling, and revocation rules.

## Acceptance gates (deferred)

- Unit/API tests for ownership, schedule validation, activation confirmation, duplicate due scans, schedule drift, pause/archive, review races, and audit immutability.
- Multi-process scheduler tests proving a due workflow produces at most one proposal.
- Worker restart, clock skew, database contention, shutdown, and missed-scan recovery.
- Security review of owner isolation, request limits, indirect prompt injection, approval separation, and account erasure.
- Android/desktop UX and accessibility review for workflow creation, pending review, pause, and cancellation.

No tests, builds, CI, or device checks were run for this implementation. Verification remains deferred by project direction.
