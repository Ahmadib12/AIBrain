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
- `POST /api/v1/automation/runs/{run_id}/refresh` projects the existing tool
  request and execution-attempt ledger onto workflow step states. It is
  reconciliation-only: it does not dispatch or retry actions.
- Dependency gates advance only when every dependency is definitively
  `completed`. A failed, cancelled, expired, or otherwise blocked dependency
  blocks downstream steps. An `outcome_unknown` step remains uncertain and
  blocks dependents until the normal tool reconciliation flow records a
  definitive result.
- Independent or newly unblocked steps become `ready`; creating their
  authorization request still uses the ordinary tool gateway and its existing
  read-only confirmation or passkey authorization rules.
- Expired step deadlines are materialized as blocked intents. Owners can cancel an
  accepted run while all steps are unstarted; cancellation refuses to conceal a
  running or uncertain action.
- A step can now create and bind a normal application tool-gateway request via
  `POST /api/v1/automation/runs/{run_id}/steps/{node_id}/authorization-request`.
  The gateway validates the registered tool contract and persists the ordinary
  owner-scoped tool request; state-changing tools remain pending for the existing
  passkey authorization flow. Repeated requests reuse the bound request ID.
- **Workflow dispatch remains disabled.** Creating a gateway request is not
  execution approval and does not start the dispatcher. The workflow runner is
  not yet connected to the external dispatcher's lease/fencing, certification,
  attempt lifecycle, provider idempotency, and unknown-outcome reconciliation.
  Dependent steps therefore cannot progress automatically. The stable workflow
  idempotency key is not yet propagated into a provider-enforced idempotency
  contract.
- Compensation is metadata only. No compensation action is automatically run.

### M26C — Agent-assisted planning foundation

- Agent/planner proposals are stored separately from workflows and remain
  `pending_owner_review`.
- Proposal graphs pass the same typed DAG validation as owner-authored graphs.
- Explicit owner approval is required before a proposal can create a workflow.
- The created workflow remains a draft and still requires explicit activation.
- The original planner label remains caller-supplied metadata and is not an authenticated identity.
- Added `POST /api/v1/automation/agent-proposals/from-coordination/{plan_id}`.
  The server fetches the coordinator plan under the authenticated owner, requires
  an eligible coordinator status, and records a SHA-256 digest, source identifier,
  plan status, and subtask IDs as provenance in the immutable proposal payload.
- The caller supplies a bounded typed action graph mapping the plan into registered
  tool intents; coordinator text/subtasks are never interpreted as executable code
  or tool arguments. The proposal still requires explicit owner review, then
  creates only a draft workflow. Activation and every tool authorization remain
  separate actions.
- This authenticates the source coordinator record and owner scope, not the
  identity of an external model or specialist provider. No provider attestation
  or autonomous execution is implied.

### M26D — Personal trigger consent foundation

- Added owner-scoped, source-specific trigger consent records with explicit
  scopes, consent version, and revocation.
- Trigger event persistence is append-only and deduplicates source event IDs
  within a consent grant.
- Device-originated events now use an application-configured Ed25519 verifier.
  The verifier binds the signed canonical event to the owner, active device,
  device-specific consent, scope, timestamp, and one-time event nonce. The
  authenticated `POST /api/v1/automation/trigger-events` endpoint accepts only
  a valid signature; event IDs are also replay keys under the consent grant.
- Calendar, memory, and third-party integration event producers remain disabled
  until each has its own authenticated adapter and trust/key lifecycle. Consent
  alone never authenticates a producer. Revocation prevents subsequent accepted
  events.

#### Device trigger signing contract

The device signs UTF-8 bytes of canonical JSON (sorted keys, compact separators,
no NaN values) with its enrolled Ed25519 private key. The signed object is:

```json
{
  "version": 1,
  "owner_id": "<authenticated owner id>",
  "consent_id": "<active device consent id>",
  "device_id": "<active enrolled device id>",
  "scope": "<consented trigger scope>",
  "source_event_id": "<unique 20-128 character nonce>",
  "issued_at": "<UTC ISO-8601 timestamp>",
  "provenance": {}
}
```

The API request carries `consent_id`, `scope`, `source_event_id`,
`provenance`, and `signed_event` with `device_id`, `issued_at`,
`nonce` (equal to `source_event_id`), and base64 `signature_b64`.
The verifier accepts timestamps within five minutes and requires the consent's
source ID to equal the signing device. A duplicate event ID under the same
consent is rejected by the database uniqueness constraint.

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
- Android API/repository operations now expose graph workflow creation/read,
  run preparation, step inspection, per-step authorization requests, trigger
  consent/event submission, and opaque sync read/write. This is transport support,
  not a completed user-facing automation screen or encryption implementation.
- Conflict merging remains an explicit client/owner decision; the server never
  merges opaque ciphertext. The device enrollment subsystem already provides
  proof-of-possession, key rotation, and lost-device recovery for device signing
  keys, but that signing-key lifecycle is not a cross-device content-encryption
  key lifecycle. Shared sync-key provisioning, encryption/decryption, rotation,
  recovery, and conflict UX remain outstanding.

## New authenticated API surface

- `POST /api/v1/automation/graphs/workflows` — create a typed-graph workflow draft.
- `GET /api/v1/automation/graphs/workflows/{workflow_id}` — inspect the graph and digest.
- `POST /api/v1/automation/runs/{run_id}/prepare` — materialize step intents after owner review.
- `POST /api/v1/automation/runs/{run_id}/steps/{node_id}/authorization-request` — create/bind a standard tool-gateway request without dispatch.
- `POST /api/v1/automation/runs/{run_id}/cancel` — cancel unstarted intents.
- `GET /api/v1/automation/runs/{run_id}/steps` — inspect step authorization states.
- `POST /api/v1/automation/agent-proposals` — submit a caller-supplied planner proposal.
- `POST /api/v1/automation/agent-proposals/from-coordination/{plan_id}` — create a review-only proposal with server-fetched, owner-scoped coordinator provenance.
- `GET /api/v1/automation/agent-proposals/{proposal_id}` — inspect a proposal.
- `POST /api/v1/automation/agent-proposals/{proposal_id}/review` — approve or reject a proposal.
- `POST /api/v1/automation/trigger-consents` — grant source-specific consent.
- `POST /api/v1/automation/trigger-consents/{consent_id}/revoke` — revoke consent.
- `POST /api/v1/automation/trigger-events` — ingest an Ed25519-signed event from the active device named by its consent.
- `PUT /api/v1/automation/sync` and `GET /api/v1/automation/sync/{device_id}/{collection}` — device-bound opaque ciphertext sync.

## Acceptance gates (deferred by project direction)

- Unit/API tests for graph validation, dependency cycles, immutable step intents,
  approval separation, proposal review races, trigger revocation, and sync conflicts.
- Complete M26B execution bridge: bind workflow idempotency to provider-enforced
  idempotency where supported, add lease/fencing and recovery, progress only
  after definitive outcomes, and reconcile unknown outcomes before dependencies.
- Device-trigger signature/replay/consent/revocation acceptance tests; authenticated
  calendar and integration adapters remain disabled pending dedicated trust setup.
- Cross-device content-key provisioning and recovery, Android/desktop client
  encryption/decryption, conflict UX, device-revocation propagation, and
  multi-device acceptance.
- Multi-process scheduler, worker restart, clock skew, concurrency, shutdown,
  and missed-scan recovery.
- Android/desktop workflow UX and accessibility review.
- Account erasure coverage for all M26 records.

No tests, builds, CI, or device checks were run. Verification remains deferred
by explicit project direction. M26B now binds per-step requests to the ordinary
authorization gateway, and M26D verifies signed device events; neither change
claims automatic workflow dispatch or trusted calendar/integration ingestion.
M26 is not acceptance-complete: execution lifecycle integration, coordinator
provenance, cross-device content-key lifecycle, Android/desktop UX, account
erasure review, and dedicated acceptance verification remain open.


### M26D — trusted provider trigger adapter boundary

- Added a server-composed provider verifier registry for calendar and integration
  event sources. There is no API for clients to register verifiers.
- The trigger verifier rechecks active, owner-scoped consent and scope at ingest,
  binds provider events to the exact integration connection and active grant,
  then delegates cryptographic event verification to the registered provider
  adapter. Exceptions and missing adapters fail closed.
- Device events continue to use the enrolled device Ed25519 public key.
- No calendar or integration provider verifier is registered by default. Those
  event sources therefore remain unavailable until a concrete provider adapter
  is implemented, reviewed, and registered by trusted server composition.
- This boundary does not claim generic webhook authenticity, OAuth credentials
  as webhook signatures, or event dispatch. Accepted events remain non-executing
  records pending later workflow review/dispatch integration.


### M26E — device encryption-key and envelope lifecycle foundation

- Added migration 61 with per-device X25519 public-key registrations and immutable
  per-collection/per-epoch encrypted key envelopes.
- A device's X25519 public key is accepted only when its registration payload is
  signed by that same active device's enrolled Ed25519 signing key. The server
  stores public keys only; private keys never enter AIBrain.
- Device-bound authenticated APIs expose active public keys, envelope upload,
  and envelope retrieval. Envelope uploads are bounded, base64-validated,
  SHA-256 checked, immutable, and tied to active sender/recipient devices.
- Envelopes are bound to the recipient's current encryption-key version. After
  key replacement, envelopes addressed to an older key version are no longer
  returned; the owner must provision a new epoch envelope.
- Revoked devices cannot retrieve envelopes or sync state because every read
  checks active device status. Device revocation therefore blocks future server
  access, but cannot erase ciphertext or keys already copied to a device.
- This is a server-side protocol foundation, not completed client-side E2EE:
  Android/Desktop key generation, secure OS keystores, X25519 envelope encryption
  and decryption, collection data-key rotation, backup/recovery, and conflict
  resolution UI remain to be implemented. A lost private key cannot be recovered
  by the server.


### M26E — Android API integration

- Android Retrofit contracts now expose device encryption-key registration, active
  device public-key listing, encrypted key-envelope upload, and recipient envelope
  retrieval with an epoch cursor.
- The Android repository provides authenticated, input-bounded methods for those
  endpoints and uses the same device-bound API session as encrypted-state sync.
- This is transport/repository integration only. It deliberately does not generate
  or persist cryptographic private keys, fabricate an Ed25519 attestation, or
  claim Android Keystore/X25519 support. The existing enrolled-device signing-key
  lifecycle must be connected to a platform-backed X25519 key provider before
  provisioning can be enabled in the UI.
- Desktop client integration remains outstanding; client-side encryption and
  decryption, data-key rotation, backup/recovery, and conflict resolution remain
  open M26E work.


### M26E — Android device-local X25519 identity

- Added an Android client X25519 identity provider using Bouncy Castle lightweight
  X25519 primitives. The 32-byte private scalar is never sent to the API.
- The private bytes are wrapped using AES-256-GCM with a non-exportable Android
  Keystore key; only ciphertext, nonce, and the public key are stored in app
  preferences. The public key is 32 bytes, matching the server contract.
- Existing records are decrypted and checked against the stored public key on
  load. Missing, partial, corrupted, or Keystore-invalidated state fails closed;
  the client does not silently rotate or regenerate an identity.
- A canonical JSON attestation payload builder matches the server's sorted,
  compact JSON contract. Registration requires an injected signer belonging to
  the already-enrolled device Ed25519 identity. This change does not generate a
  second signing identity or bypass device enrollment.
- The Android repository now composes local key creation, attestation signing,
  and authenticated key registration. The caller must supply the authenticated
  owner/device identifiers and the existing enrolled-device signer.
- Platform hardware-backed protection depends on device/OS Keystore support and
  is not asserted universally. Key export, key envelopes, X25519 agreement,
  authenticated envelope encryption/decryption, collection key lifecycle,
  rotation/re-encryption, backup/recovery, and conflict resolution remain open.
- No build or tests were run, consistent with the deferred verification phase.


### M26E — Client-side encrypted key envelopes

- Added X25519 shared-secret derivation on Android. The device private scalar is
  decrypted from its Keystore-wrapped record only for the operation and is
  zeroed afterward; malformed or unavailable identity state fails closed.
- Added per-recipient envelope encryption using a fresh ephemeral X25519 key pair,
  HKDF-SHA256 context derivation, and AES-256-GCM authenticated encryption.
- Envelope associated data binds owner, sender device, recipient device,
  collection, epoch, and format version. AAD mismatch or ciphertext tampering
  causes authenticated decryption to fail.
- The opaque envelope format contains a version byte, ephemeral public key,
  random GCM nonce, and authenticated ciphertext. The client computes SHA-256
  over the exact envelope bytes for the existing server integrity contract.
- Android repository composition now encrypts a collection key for a selected
  recipient public key and submits the opaque envelope through the device-bound
  API. The receiving client can decrypt using its local X25519 identity and the
  sender device ID returned with the envelope record.
- This is key-envelope crypto, not yet collection-data encryption. The sync
  ciphertext format still needs explicit epoch binding and a separate
  authenticated data-encryption implementation. Sender-device attribution at
  envelope creation is authenticated by the device-bound API session; the
  opaque envelope itself is not independently signed.
- Key generation/rotation lifecycle, secure recovery and backup, revocation
  handling for already-copied keys, multi-device conflict UX, desktop parity,
  and end-to-end acceptance verification remain outstanding. No builds/tests
  were run because verification is deferred.


### M26E — Epoch-bound encrypted collection synchronization

- Migration 62 adds an explicit encryption epoch to current sync state and
  append-only sync history. Existing pre-encryption rows are marked epoch 0;
  clients must treat those rows as legacy/untrusted plaintext-format data and
  must not attempt to decrypt them as versioned encrypted payloads.
- New sync writes require a positive epoch and an active device with a
  registered X25519 identity plus a key envelope for that exact collection,
  epoch, and current recipient key version. Missing envelope or key identity
  fails closed.
- The server rejects writes that move a collection's encryption epoch
  backwards. Version conflicts remain explicit and include the current epoch.
- Android now encrypts actual collection bytes with HKDF-SHA256 and
  AES-256-GCM. The payload format is version byte + 64-bit epoch + 96-bit
  nonce + authenticated ciphertext/tag. The SHA-256 digest covers the complete
  encoded payload.
- GCM associated data binds owner, collection, epoch, and format version, but
  intentionally does not bind a device ID so the same encrypted collection
  can be decrypted by another enrolled device after it receives the matching
  collection key envelope.
- Android repository helpers now encrypt-and-sync payloads and verify the
  digest/format/epoch before decrypting. The server stores ciphertext only.
- Legacy epoch-0 records cannot be decrypted by the new client path. A user-
  approved migration/re-encryption flow is required; no silent fallback to
  plaintext or automatic key regeneration is permitted.
- Epoch binding is implemented, but coordinated key rotation/re-encryption,
  recovery/backup, key revocation propagation, conflict merge UX, desktop
  cryptographic parity, and end-to-end verification remain open.
- No tests or builds were run; the project has deferred verification.


### M26E — Coordinated collection-key rotation foundation

- Added an owner-scoped key-rotation readiness endpoint. It reports which
  active devices with registered encryption identities have a current-key-
  version envelope for a requested collection epoch.
- Encrypted sync now requires epoch envelopes for every active registered
  device, including a self-envelope for the writer. This prevents a writer
  from advancing the shared collection to an epoch that another registered
  device cannot decrypt.
- A collection may remain at its current epoch or advance exactly one epoch;
  skipped generations and rollback are rejected. Rotation readiness is checked
  inside the sync write transaction before the collection version advances.
- Android repository now provisions a fresh collection key as distinct
  ephemeral-X25519/HKDF/AES-GCM envelopes to each supplied device public key,
  including the sender's own device, and verifies server readiness.
- Android repository now offers a guarded rotation operation: it validates
  and decrypts the previous payload using the old key/epoch, verifies that
  every active registered device has a new-epoch envelope, encrypts the
  plaintext under the new key/epoch, and submits the new ciphertext through
  ordinary version-checked sync.
- Plaintext buffers are zeroed after the re-encryption operation. Collection
  keys remain caller-owned byte arrays and must be cleared by the caller when
  no longer needed.
- This is a rotation primitive, not a complete recovery/revocation system.
  Old envelopes and keys are intentionally immutable/retained; devices that
  previously copied an old key cannot be made to forget it. Revocation requires
  a new epoch, exclusion of the revoked device from provisioning, and a policy
  for data that was already decrypted/copied. Concurrent rotation coordination,
  durable key custody/recovery, key-version replacement recovery, UX, desktop
  parity, and end-to-end acceptance checks remain open.
- No tests or builds were run because verification is deferred.

### M26E — Recovery, resumable rotation, device revocation and desktop parity

- Migration 63 adds immutable opaque recovery-backup snapshots and serialized
  collection rotation intents. One prepared rotation per owner/collection is
  enforced by a partial unique index. The intent records the initiating device,
  source/target epochs, and a snapshot of active registered device IDs and key
  versions. It is owner-scoped and resumable; the new encrypted collection
  write commits the matching intent in the same database transaction.
- Existing collections cannot advance an epoch without a prepared intent.
  Initial collection creation at epoch 1 remains possible without a rotation
  intent. Rotation remains exactly one epoch at a time.
- Migration 64 introduces versioned immutable recipient envelopes keyed by
  device key version and copies existing envelope rows forward. This permits
  a device whose X25519 identity has been legitimately rotated/recovered to
  receive a new envelope for the same collection epoch without mutating or
  deleting historical envelopes.
- Device revocation continues to use the existing device registry's atomic
  revocation/session invalidation. Revoked devices are excluded from active
  key lists and rotation readiness and cannot fetch envelopes or encrypted
  collection state. Previously copied keys/plaintext cannot be remotely erased.
- Recovery backups are client-encrypted with Argon2id v1 (64 MiB, 3 iterations,
  parallelism 1), AES-256-GCM, random 16-byte salt and 12-byte nonce. The server
  validates bounds and SHA-256 but stores only opaque ciphertext. Backup
  creation requires an active device-bound session; retrieval is owner-scoped
  so a newly recovered device can restore using the user-held recovery phrase.
  The recovery phrase is never sent to the server. The archive contains
  collection IDs, epochs and 256-bit collection keys.
- Android repository now supports creating/storing and restoring encrypted
  recovery archives, creating/resuming rotation intents, provisioning only
  missing current-key-version envelopes, all-device readiness checks, guarded
  re-encryption, legacy epoch-zero migration from independently recovered
  plaintext, and owner-review-only conflict snapshot loading. Device listing
  and revocation are exposed for device-management UI.
- Desktop now has matching X25519 envelope and epoch-bound sync payload
  primitives, Argon2id recovery archive encryption/decryption, a local
  passphrase-protected X25519 identity vault, device/key-envelope/recovery/
  rotation/sync API methods, all-device envelope provisioning, guarded
  rotation and explicit epoch-zero migration, and conflict snapshot loading.
  Desktop key registration accepts the existing enrolled Ed25519 private key
  as a signer; it does not invent a replacement enrollment identity.
- Conflict responses remain owner_resolution_required. Android and desktop
  helpers fetch/decrypt the remote snapshot for explicit owner review; neither
  automatically merges or overwrites local data.
- Recovery of a lost device requires a new enrolled signing device, a new
  X25519 identity, retrieval/decryption of the owner recovery archive, and
  provisioning a fresh envelope for the recovered device's current key version.
  Old device keys and copied plaintext are not revoked cryptographically;
  server-side access is denied by device status.
- This remains an integration foundation rather than a finished polished
  settings screen. App navigation, recovery phrase confirmation/print-safe
  export, background sync scheduling,
  key custody UX, desktop UI integration, and cross-platform acceptance evidence remain outstanding.
- Tests, Android/desktop builds and end-to-end checks remain deliberately
  deferred per project direction. No production-readiness claim is made.

#### M26E follow-up integration

- Desktop identity enrollment now creates and locally encrypts an Ed25519 signing
  identity plus X25519 encryption identity, enrolls the device through the
  existing pending-device/proof protocol, and obtains a device-bound session.
  Existing enrolled devices can renew a device-bound session with a fresh
  challenge. X25519 public-key attestation uses the same Ed25519 identity.
- Both Android and desktop now expose explicit first-time encrypted collection
  initialization. A recovery archive containing the new key is stored before
  the first encrypted sync write; plaintext buffers are cleared after use.
- Both clients refresh the recovery archive by decrypting the latest archive,
  retaining other collection keys, replacing the rotated collection's key
  record, and uploading a new encrypted snapshot. A rotation therefore does
  not silently discard recovery material for unrelated collections.
- Both clients can retrieve the current-version key envelope for a newly
  recovered device and decrypt it locally. Versioned envelope persistence
  supports re-provisioning after an X25519 key-version change.
- Both clients skip recipients that already have the target key-version
  envelope. This makes a retry after a lost HTTP response idempotent at the
  orchestration layer; callers must restore the same pending collection key
  from the encrypted recovery archive before resuming a partially provisioned
  rotation.


#### Android device enrollment integration

- Android now has an Ed25519 signing identity whose seed is encrypted under an
  Android Keystore AES-GCM wrapping key. It fails closed on partial/corrupt
  records or missing Keystore material; it does not silently replace an
  enrolled signing identity.
- Android repository implements pending device enrollment, public-key
  registration, signed enrollment challenge verification, device-bound session
  issuance, and later session renewal. The device ID is retained locally so an
  interrupted pending enrollment can resume instead of creating a duplicate.
- The Account security screen now exposes secure-device setup, lists enrolled
  devices, and supports explicit device revocation with a warning that copied
  local keys/plaintext cannot be erased remotely.
- After device enrollment, the Account flow registers the X25519 encryption
  identity using the same Ed25519 signing key and switches the active session
  to the device-bound token required by M26E endpoints.
- The Ed25519 seed is software-held in process memory while signing and
  encrypted at rest under Android Keystore; this is not a claim that every
  device provides hardware-backed Ed25519 signing.


- The Android Account security screen now includes a recovery-passphrase field
  and restore action. It retrieves the newest owner backup, decrypts it locally,
  and provisions only missing current-key-version envelopes for the active
  devices. Collection keys are cleared from temporary byte buffers after each
  provisioning operation. The UI never sends the recovery phrase to the server.


- Desktop UI now exposes a Devices & sync workflow: unlock/create the encrypted
  Ed25519/X25519 identity vault, enroll or resume the device, issue a
  device-bound session, attest the X25519 key, list enrolled devices, revoke
  selected devices, and restore collection keys from the newest encrypted
  recovery archive using the owner-held passphrase.


## M26 implementation follow-through — client controls and lifecycle cleanup

The following implementation work extends the foundations above:

- Android now exposes owner-scoped workflow listing, scheduled-run listing, explicit activate/pause/archive controls, owner review, and a Personal automation screen. The screen creates a bounded one-node typed DAG as a draft, requires a separate activation action, lets the owner accept/reject due proposals, prepares immutable step intents, and creates ordinary gateway authorization requests for eligible steps.
- Desktop now exposes the same workflow/run API operations and a Personal automation workspace for draft creation, activation/pause/archive, scheduled-run review, step preparation, and optional gateway authorization-request creation.
- A background reconciliation worker periodically projects the authoritative tool-request ledger onto accepted prepared workflow steps. It can advance dependency gates only from definitive completed results. It does not authorize, dispatch, retry, or resolve outcome_unknown; normal gateway/passkey and provider reconciliation remain authoritative.
- Account deletion now explicitly erases M26 workflow definitions/graphs/runs/step intents, proposals, trigger consent/events, sync ciphertext/history, device encryption identities, key envelopes, recovery archives, and rotation intents after account tombstoning and before device deletion. Immutable-event deletion guards therefore remain intact for normal operation and allow erasure only in the account-deletion lifecycle.

## M26 status boundary after this follow-through

Implemented foundations are not the same as M26 acceptance completion. The following work remains deliberately open:

1. **M26B execution:** the new worker only reconciles. Workflow step dispatch is still not connected to a lease/fencing-controlled runner. Stable per-step workflow keys are not yet propagated as provider-enforced idempotency keys through the registered external provider contract. Provider execution, compensation and automatic retry remain disabled; unknown outcomes must be resolved by the existing tool reconciliation path.
2. **M26C review UX:** coordinator-backed proposals are available through the backend route, but Android/Desktop do not yet provide a complete coordinator-plan-to-typed-graph mapping/review experience. Provider identity attestations are not inferred from planner labels.
3. **M26D trigger lifecycle:** signed source events are authenticated and stored, but accepted trigger events do not yet create workflow review proposals. Calendar and integration provider verifiers remain unregistered until concrete provider-specific signature, replay, credential-rotation and revocation adapters are configured. No generic webhook trust is assumed.
4. **M26E collection integration:** Android/Desktop implement encrypted collection primitives and recovery/rotation APIs, but a background sync coordinator is not yet bound to every real AIBrain memory/settings/conversation collection. Conflict snapshots require explicit owner review; there is no automatic merge.
5. **Recovery UX:** backup restore exists, but recovery phrase confirmation/export and recovery-phrase lifecycle UX still need product-level completion.
6. **Acceptance evidence:** all backend tests, Android/Desktop builds, cryptographic interoperability checks, migration checks, emulator/device tests, multi-device recovery/revocation scenarios and CI acceptance remain deferred by explicit project direction. No test/build/CI pass is claimed.

All of this remains M26. Do not start M27 until the remaining implementation and later acceptance gates are closed.


## M26B follow-through — explicit read-only step execution

An owner can now explicitly execute a workflow step only after the step has a normal gateway-created request, the request is approved under the existing policy, and every dependency is definitively completed. The API delegates execution to the existing ToolExecutionGateway and checks the registered tool contract is READ_ONLY. Android and desktop expose an explicit owner action for this path. State-changing and consequential workflow steps remain non-executable until the full human/passkey execution lifecycle and trusted runner/dispatcher are implemented; workflow acceptance never substitutes for those controls.

## M26B follow-through — fenced execution lease recovery

- Explicit owner-triggered read-only workflow execution now acquires a persistent execution lease, renews it around gateway execution, and releases it after completion.
- Lease ownership is fenced by a monotonic token. A stale worker cannot renew or release a lease after another worker has reclaimed it.
- A supervised lease-recovery worker clears expired step leases and emits an audit event. It does not dispatch, approve, retry, compensate, or infer provider outcomes.
- State-changing and consequential workflow dispatch remain disabled. Read-only execution remains inside the existing gateway and tool contract lifecycle.
- Regression cases cover direct fenced execution and expired-lease reclamation without dispatch.

## M26B follow-through — crash-safe execution attempts

- Workflow execution attempts are durable records associated with the owner, run, immutable step, tool request, stable idempotency key, worker incarnation and fencing token.
- Starting, completing or recovering an attempt requires the active lease and matching worker/token. Attempt identity and authorization bindings are immutable.
- Worker termination conservatively preserves `outcome_unknown` for uncertain operations. Recovery never retries or dispatches and never converts disappearance into a provider failure.
- Recovery reconciles attempts only from the authoritative tool-request ledger: completed, failed or outcome-unknown states advance only according to the ledger. Cancelled runs cannot be revived.
- Concurrent recovery scans use conditional transitions and stale fencing rejection. Recovery scans are bounded and account deletion erases attempt records.
- State-changing dispatch, compensation and automatic retry remain disabled.

## M26 follow-through — trigger proposals and local collection-key custody

- Trigger consent can now be explicitly bound to one owner-activated workflow. The consent record is owner-scoped and source-specific; a paused or archived workflow does not receive new run proposals.
- A cryptographically verified device trigger event is persisted and, when its active consent is bound to an active workflow, atomically creates a pending-review run proposal from the immutable workflow snapshot. Event insertion, proposal insertion and the event-to-run link share one transaction. Review-queue limits are enforced before commit. This path still does not execute tools.
- Added owner-scoped APIs to list agent proposals and trigger consents. Android now supports coordinator-plan mapping, agent proposal approval/rejection, device trigger consent creation, signed event submission, consent revocation and trigger review-queue visibility. Desktop supports coordinator proposal creation, agent proposal review, device trigger consent creation, signed event submission and consent revocation.
- Added Android Keystore-backed local storage for per-owner/per-collection/per-epoch 256-bit keys. Added desktop passphrase-encrypted local collection-key storage using the same Argon2id parameters as the recovery archive. Restored keys are persisted locally before envelope provisioning; initialization, legacy migration and rotation helpers persist new epoch keys. Same-epoch key replacement is rejected.
- Added Android and desktop helpers that load local collection keys for encrypted sync/decryption and zero transient key buffers. These are collection-level primitives; background synchronization is not yet bound to every actual AIBrain memory, settings and conversation repository.

## Updated M26 remaining implementation boundaries

- The typed workflow system still does not own a lease/fencing-controlled dispatch worker. Each step can create a normal gateway authorization request and the reconciliation worker projects its ledger state, but the generic tool gateway intentionally does not dispatch arbitrary state-changing tools. Provider-enforced workflow idempotency propagation and compensation remain blocked on the trusted runner/dispatcher lifecycle.
- Calendar and integration trigger providers remain fail-closed until provider-specific signed-event verifiers are implemented and registered. Android and desktop now support enrolled-device signed event submission and explicit consent revocation.
- Recovery phrase creation/confirmation/export UX and background binding of encrypted sync to actual AIBrain collections remain product work.
- No tests, builds, CI, emulator or cross-device acceptance checks have been run. Verification remains deferred by explicit project direction.


### Account-erasure and scheduler hardening follow-through

- Account deletion now explicitly removes trigger-event-to-run links and scheduled automation run rows, in addition to the M26 workflow, graph, step, proposal, consent, event, sync, device-key, envelope, recovery and rotation records. Deletion remains in the same tombstoning transaction so immutable-row deletion guards are only bypassed through the intentional account-erasure lifecycle.
- Added an account-erasure regression test that creates a scheduled workflow run plus representative trigger consent, event and event-to-run link records, then asserts all related owner rows are erased. The test is authored but has not been run.
- PostgreSQL scheduler scans now use FOR UPDATE SKIP LOCKED inside the transaction so multiple API replicas claim distinct due workflows rather than racing the same schedule cursor. SQLite continues to rely on its immediate transaction for scan serialization.


### M26E recovery backup owner experience

- Android Personal Automation now exposes explicit encrypted recovery-backup creation for a locally stored collection key and epoch. It merges the selected key into the latest archive rather than replacing other collection records.
- Desktop Devices & Sync now exposes the equivalent create-backup action. Both clients require the owner to enter and confirm a passphrase of at least 16 characters before backup creation.
- The passphrase is used locally for Argon2id/AES-GCM archive encryption and is never included in API requests. Temporary passphrase and key buffers are cleared on success and error paths. Recovery remains impossible if the owner loses the passphrase.
- Android account recovery now owns its collection-key store instance explicitly, avoiding a missing local-store reference in the restore path.
- Backup creation requires the selected collection/epoch key to already exist locally. It does not invent a key or silently create a new encryption epoch.


### M26C follow-through — atomic proposal approval

- Added migration 66 with a unique proposal-to-workflow binding. The binding is owner-validated and immutable after creation.
- Proposal approval now creates the draft workflow, immutable typed graph, workflow audit events, approval status and binding inside one immediate database transaction. Concurrent reviewers serialize on the proposal row; failure rolls back the entire approval instead of leaving a half-approved proposal or orphaned graph.
- Repeating an already successful approval returns the same linked draft. Rejection remains a terminal review decision and creates no workflow.
- The workflow remains a draft: approval does not activate a schedule, authorize a tool, or execute an action.
- Regression coverage is planned for concurrent approvals, repeated approval, rollback on workflow-capacity failure, and rejection. Verification remains deferred; no tests or migrations were run.


### M26B follow-through — persistent step leases and fencing

- Added migration 67 with one durable lease row per owner/run/node, a monotonic fencing token, worker identity, expiry and owner-integrity guard.
- Added bounded lease acquisition, renewal and release operations. Acquisition is limited to accepted runs whose step is already marked ready and has a gateway request binding; it never creates or approves a tool request.
- Competing workers cannot take an unexpired lease. Reclaim after expiry increments the fencing token; renewal/release from an older worker generation is rejected. Successful acquisitions and releases are audit events.
- This is a coordination substrate only. No workflow dispatcher consumes the lease yet, no provider side effect is enabled, and state-changing/consequential execution remains disabled until fencing is enforced end-to-end by the authorized runner/provider boundary.
- Added an unrun regression test covering busy lease rejection, expiry/reclaim, token increment and stale-worker renewal/release rejection. Tests/builds/CI remain deferred.

### M26B execution/cancellation race hardening

- Run cancellation and execution-lease acquisition now serialize on the owner-scoped workflow-run row on PostgreSQL; SQLite continues to serialize through its immediate write transaction.
- Cancellation refuses to mark a run cancelled while any step lease is still active. This prevents owner cancellation from hiding a live execution attempt whose step projection has not yet been reconciled from the gateway ledger.
- Lease acquisition rechecks that the run remains accepted after taking the same run lock. A cancellation that wins the lock therefore prevents a subsequent lease claim; a lease claim that wins prevents cancellation until it is released or expires.
- Added regression coverage for refusal during an active lease and successful cancellation after release. The test is authored but intentionally unrun.

### M26B execution-attempt crash recovery — bounded processing

- The existing tool_execution_attempts ledger remains authoritative for interrupted tool claims. Recovery distinguishes a durable external binding with no dispatch_started marker (definitively not dispatched) from a dispatch marker or generic execution (provider outcome may be unknown).
- Recovery never retries or redispatches. Uncertain outcomes remain outcome_unknown until the established provider lookup or explicit reconciliation lifecycle resolves them.
- Stale candidate discovery is now bounded to a method-level batch limit (default 100, maximum 500), ordered by claim time and stable owner/request identifiers. Each candidate is still revalidated while holding the normal owner/request transaction locks, so concurrent recovery workers cannot transition the same attempt twice.
- The supervised recovery worker passes its bounded batch size on every sweep. Subsequent sweeps drain remaining stale candidates; already terminal attempts are not selected again.
- Regression coverage has been added for bounded batch draining, invalid limits, and worker batch propagation. Tests remain intentionally unrun.

### M26B workflow-to-tool attempt fencing

- Workflow read-only execution now passes its exact run, node, worker identity and fencing token into the ordinary tool execution gateway. The gateway carries this fence into the authoritative tool-request claim, completion and failure transitions.
- The tool-request repository validates that the request is bound to the named workflow step, the run remains accepted, and the lease owner/token is current and unexpired inside the same transaction as each durable tool-attempt transition.
- PostgreSQL locks the workflow-run and lease rows while validating the fence, serializing claim/completion/failure with lease reclamation and workflow cancellation. SQLite relies on the existing immediate write transaction.
- A stale worker cannot claim a tool request or commit a success/failure after its lease generation changes. If the provider operation may already have happened before a lease is lost, the durable tool attempt remains unresolved for conservative recovery; no retry is triggered.
- Non-workflow tool execution retains its existing behavior when no workflow fence is supplied. State-changing and consequential workflow execution remain disabled.
- Regression coverage is authored for stale-generation rejection before tool claim; tests and other verification remain deferred.

### M26B provider idempotency retention and lookup safety

- Provider outcome lookup is now bounded by the immutable dispatch-binding creation time and the exact provider-declared idempotency retention window. The dispatcher refuses lookup when the binding timestamp is missing, malformed, timezone-naive, or outside the provider's declared retention window.
- This prevents an expired provider idempotency key from being treated as reliable evidence that an operation did or did not occur. Expiry does not trigger a retry or a replacement key; the operation remains uncertain and requires an independently authoritative reconciliation path.
- Existing external dispatch remains one-shot: the request ID is the stable idempotency key, payload mismatch and concurrent same-key deduplication are required for provider-enforced mode, and transport errors remain `outcome_unknown` with no automatic retry.
- Production adapter readiness continues to require provider-enforced idempotency, outcome lookup support, and matching trusted conformance evidence. No production adapter or workflow state-changing dispatcher is enabled by this change.
- Regression coverage is authored for expired and malformed binding timestamps; tests remain intentionally unrun.

### M26B explicit provider-outcome reconciliation

- A provider lookup remains an immutable observation/audit event; it does not itself change the tool request or execution-attempt state.
- The repository now supports a separate owner-confirmed reconciliation transition. It requires the exact lookup authorization, a still-`outcome_unknown` request and attempt, a definitive `succeeded` or `failed` observation, and a non-empty provider evidence reference.
- Successful lookup observations retain the bounded provider result for owner review. Only after explicit owner confirmation does one transaction move the tool request to `completed`/`failed`, the authoritative tool attempt to `succeeded`/`failed`, and append an `outcome_reconciled` audit event.
- An `unknown` lookup, missing evidence, missing success result, mismatched authorization, stale request state, or absent owner confirmation cannot resolve the attempt. No retry, compensation, or external side effect is triggered by reconciliation.
- Workflow progress continues to consume only the authoritative tool request state. Once the owner confirms a definitive outcome, the existing workflow reconciliation path may project that state onto the workflow step; provider lookup alone cannot complete a workflow.
- The repository/dispatcher primitive is implemented, but no user-facing API or Android/Desktop review surface is wired yet. Regression coverage is authored and remains unrun.
