# M20 — Personal Memory and Digital Twin

## Existing foundation

M20 extends the existing consent-gated `MemoryRepository`, memory context
assembler, owner export/delete APIs, and explicit-only digital-twin projection.
It does not create a separate user-memory store.

## Memory intelligence

Candidates are proposed separately from confirmed records. Candidate records
carry confidence, importance, provenance, duplicate references, and
contradiction references. Approval creates a versioned memory record; rejection
does not. Inferred and candidate facts are excluded from the digital-twin
confirmed projection unless explicitly approved.

## Synchronization

The sync foundation uses stable memory identity, base/current versions, device
identity, append-only change evidence, and version-conflict rejection.
Actual Android and desktop clients are not claimed to exist.

## Security

Agent candidates require an active owner-owned agent identity. Memory is
owner-scoped and consent-gated. Candidate, approval, rejection, deletion,
export, and sync operations emit audit evidence. Memory content remains
untrusted context and cannot grant permissions or approval.
