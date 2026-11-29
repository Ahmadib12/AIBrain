# M24 — Full Verification and Test Assurance

## Objective

M24 is a verification milestone, not a feature-development milestone. It establishes repeatable evidence that the implementation inherited from M23 and earlier milestones behaves correctly across supported Python, Android, and desktop targets while preserving AIBrain's architecture and security invariants.

M24 does not silently repair or weaken product behavior to make tests pass. A failing check is a defect or an explicitly documented environment limitation until its cause is established.

## Scope and workstreams

### M24A — Backend regression
- Run the complete pytest suite on Python 3.11 and 3.14.
- Compile backend, tests, and scripts.
- Check dependency consistency with `pip check`.
- Exercise PostgreSQL migration/integration tests against a real PostgreSQL service.
- Exercise Redis integration tests against a real Redis service.
- Preserve test reports for diagnosis.

### M24B — Android verification
- Run JVM unit tests.
- Build the debug APK.
- Run connected instrumentation tests on an API 35 Google APIs emulator.
- Retain test reports and APK artifacts.
- Hardware microphone/speaker acceptance remains a separate physical-device gate.

### M24C — Desktop verification
- Run desktop unit tests and build/install distribution on Ubuntu, Windows, and macOS.
- Produce a native application image on each runner.
- Retain test and package artifacts.

### M24D — Security and architecture regression
- Re-run authorization, confirmation, WebAuthn, voice consent, ownership, transport, and provider boundary tests.
- Keep CodeQL as an independent repository security-analysis check.
- No test may bypass server-side authorization, passkey approval, explicit consent, or session ownership.
- No production secrets may be placed in fixtures, logs, test artifacts, or client builds.

### M24E — Device and operational acceptance
These checks require actual supported hardware or a deliberately provisioned deployment and must not be marked passed by emulator/unit tests:
- Android microphone permission grant/denial and revocation.
- Android capture start/stop, speaker playback, audio focus interruption, app background/foreground, logout, and process death.
- Desktop microphone/speaker availability, device removal, interruption, and application shutdown.
- Network loss during upload, recognition, synthesis, and playback; cancellation and reconnect behavior.
- Provider unavailable, invalid credentials, rate limit, and timeout behavior.
- Voice session expiry/revocation and owner isolation under the deployed topology.
- Production multi-worker behavior must remain blocked until sessions/cancellation are coordinated across workers or deployment is constrained to supported sticky routing.

## Required invariants

1. Tests exercise real production entry points where practical; mocks are limited to external systems and deterministic hardware boundaries.
2. Authorization is checked by the server for every consequential action. Speech recognition never grants permission.
3. Audio capture and memory context require separate explicit consent.
4. No audio, transcript, bearer token, or provider secret is persisted or logged by default.
5. Provider selection is explicit; unavailable providers fail closed with no silent fallback.
6. Session ownership, expiry, capacity limits, cancellation, and revocation are enforced.
7. Android and desktop clients do not bypass the existing intelligence/orchestration path.
8. Existing migration, concurrency, recovery, and tool-execution safeguards remain intact.
9. A green CI run is evidence for the checks that ran, not proof of untested physical-device or production behavior.

## Automation

The `M24 Full Verification` GitHub Actions workflow runs:
- Python 3.11 and 3.14 full regression suites, with PostgreSQL and Redis services.
- Android unit tests, APK assembly, and emulator instrumentation.
- Desktop tests, distribution build, and native packaging on Ubuntu, Windows, and macOS.
- A focused security/architecture regression suite.

Artifacts are retained for diagnosis. CodeQL remains a separate required security-analysis workflow.

## Acceptance and reporting

For every gate, record the exact commit SHA, workflow run, platform/runtime version, command, result, and failure evidence. Do not summarize queued, skipped, cancelled, or unavailable checks as passing.

| Gate | Evidence required | Initial status |
|---|---|---|
| Python 3.11 | Full suite + integration services | Not yet run for M24 |
| Python 3.14 | Full suite + integration services | Not yet run for M24 |
| Android | Unit + assemble + emulator instrumentation | Not yet run for M24 |
| Desktop Ubuntu | Unit + build + native package | Not yet run for M24 |
| Desktop Windows | Unit + build + native package | Not yet run for M24 |
| Desktop macOS | Unit + build + native package | Not yet run for M24 |
| Security boundaries | Focused authorization/privacy/voice tests + CodeQL | Not yet run for M24 |
| Physical Android device | Microphone/speaker/permission/interruption/network tests | Manual acceptance required |
| Physical desktop devices | Microphone/speaker/interruption/network tests | Manual acceptance required |
| Production topology | Multi-worker session/cancellation behavior | Deployment acceptance required |

## Exit criteria

M24 can be considered implementation-complete when its automation, evidence retention, and acceptance checklist are present. M24 cannot be declared verification-passed until all automated gates pass on the same final commit and every manual/deployment gate is either passed with evidence or explicitly accepted as a documented release limitation.

A failed test must be fixed at its root cause. Do not weaken assertions, skip failing tests, reduce security controls, change tool authorization semantics, or modify Android Gradle/Kotlin versions without evidence that the change is necessary.

## Branching and release discipline

- M24 branch: `feat/m24-test-verification`.
- Base: `feat/m23-voice-intelligence`.
- Keep the pull request draft and unmerged during implementation and verification.
- M23 remains open and unmerged; M24 does not imply M23 acceptance or merge.
