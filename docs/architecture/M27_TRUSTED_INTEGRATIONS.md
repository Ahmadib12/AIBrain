# M27 — Trusted External Integrations & Safe Execution

## Objective

M27 connects AIBrain's existing integration, provider, authorization, and
automation foundations without weakening their trust boundaries.

M27 workstreams:

- **M27A — Trusted provider integration operations:** explicit adapter identity,
  bounded operational health, provider availability reporting, credential
  lifecycle and revocation.
- **M27B — Authorized external execution:** connect approved workflow steps to
  the existing dispatcher, passkey authorization, immutable action binding,
  idempotency and outcome reconciliation.
- **M27C — Integration verification:** trusted calendar and external trigger
  verifiers, signed evidence and independent certification.
- **M27D — Real continuity:** synchronize actual application collections,
  handle conflicts explicitly, and prove cross-device recovery interoperability.
- **M27E — Client experience:** Android/Desktop approval, execution status,
  recovery, sync-conflict and audit interfaces.

## M27A initial implementation

The new provider health module introduces an application-composed,
provider-scoped health registry. Health probes are explicit, asynchronous,
time-bounded and concurrency-bounded. Results are normalized into
unknown, healthy, degraded, or unavailable snapshots with adapter identity,
timestamp, bounded latency and a safe reason code.

A probe timeout or exception yields unknown; exception text is never exposed.
Health registration is not provider registration, certification, owner consent,
or authorization. A healthy result is operational telemetry only and must
never be used as permission to dispatch an action.

## Existing foundations reused

- Read-only integration manifests and trusted adapter registry.
- Owner-scoped connection grants and encrypted integration credential vault.
- Provider verifier lifecycle and pinned HTTPS egress transport.
- External adapter certifications and trusted-runner evidence.
- Passkey-bound tool authorization, immutable dispatch binding, execution
  attempts, provider idempotency and outcome-unknown reconciliation.
- M26 typed workflows, trigger consent and encrypted continuity.

## Security invariants

- No caller-provided adapter registration or caller-selected provider URL.
- No credential material in clients, logs, health snapshots or error strings.
- No health result grants trust, consent, certification or execution authority.
- No automatic retry after an uncertain external outcome.
- No provider fallback after dispatch may have started.
- Every consequential action must use the existing authorization and
  passkey-bound dispatcher lifecycle.
- Production state-changing dispatch remains disabled until all required
  provider-specific evidence and operational acceptance gates are satisfied.

## Acceptance gates

M27A is not complete until provider identity and version are bound through
registration, health checks, credential rotation/revocation, and adapter
certification have regression coverage, and all relevant tests and CI pass.
M27B–M27E remain separate implementation workstreams.
