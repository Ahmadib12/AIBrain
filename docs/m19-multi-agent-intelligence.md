# M19 — Multi-Agent Intelligence and Coordination

## Architecture

M19 uses the existing owner-scoped agent identities, capability grants,
agent task leases, agent runs, tool authorization, provider router, and
memory repositories. It adds a coordination plan ledger for decomposition,
dependency ordering, execution history, and conflict/cancellation state.

## Roles

The role registry is extensible and includes general, research, planning,
reasoning, coding, cybersecurity, communication, productivity, and memory
roles. Roles describe required/preferred model capabilities; they do not grant
permissions or capabilities.

## Execution

A plan is decomposed into bounded subtasks. Independent subtasks execute in
parallel with a configured concurrency limit. Dependency ordinals gate later
subtasks. Execution uses M18's provider-independent router; tool execution
remains in the existing authorization and run fencing systems.

Plans are owner-scoped, append-only audited, cancellable, and protected against
duplicate execution once a plan is running. Conflicting or failed subtasks do
not grant permissions or silently authorize retries.

## Memory and security

Task context is persisted only in owner-scoped coordination records. Existing
memory consent remains the user-controlled memory database. Account deletion
removes coordination plans, subtasks, and audit events.
