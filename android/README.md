# AIBrain Android

The Android client uses Kotlin, Jetpack Compose, Retrofit, Kotlin serialization,
AndroidX Security, and Navigation Compose.

Build configuration:

```bash
cd android
./gradlew testDebugUnitTest
```

Set a backend URL without putting credentials in source:

```bash
./gradlew assembleDebug -PAIBRAIN_API_BASE_URL=https://example.invalid/
```

The default URL is an invalid placeholder. This app does not contain provider
API keys or accept them from users. Authentication is bearer-token based and
memory/provider operations remain owner-authorized by the backend.

## Verification

The Android workflow runs JVM unit tests and `connectedDebugAndroidTest` on an
API 35 Google APIs emulator. It covers app startup/activity recreation and a
mock-backed journey through login, SSE response rendering, plan execution,
memory review, and logout. Repository tests cover SSE fragments/errors,
cancellation, expired sessions, logout during network failure, and explicit
request recovery after an interrupted request.

The debug APK packaging failure was reproduced as a Java heap-space failure in
`PackageAndroidArtifact$IncrementalSplitterRunnable`. The Android build now
uses a 1536 MB Gradle heap, a 768 MB Kotlin daemon, and one Gradle worker for
bounded CI/emulator host memory use. No APK split or resource configuration was
disabled to hide the failure.

Run the same checks locally with an Android SDK and an API 35 emulator:

```bash
cd android
./gradlew testDebugUnitTest
./gradlew connectedDebugAndroidTest
```

The workflow uploads JVM reports, instrumentation reports, APK output, and emulator logcat when available. These are mock-backed contract checks, not proof of a live backend/provider
integration. Set `AIBRAIN_API_BASE_URL` to an explicitly configured backend to
perform real integration testing. No credentials are embedded or logged.

The client integrates account registration/login/logout, profile, session
listing/revocation and security events, passkey authentication/enrollment,
authenticated provider catalog, streaming chat, multi-agent roles and plan
CRUD/execute/cancel, and personal memory consent, retention, Digital Twin,
records, candidates, history, and sync APIs.

## Security and integration boundaries

- Session tokens and drafts use AndroidX encrypted preferences backed by an
  Android Keystore master key. Logout clears local data synchronously even if
  the revocation request fails; the UI warns when server-side revocation could
  not be confirmed. HTTP 401 responses clear the local session.
- HTTPS is required in the normal app configuration. Only the debug build
  permits cleartext access to `localhost` for emulator tests. Android backup
  is disabled, sensitive app screens set `FLAG_SECURE`, and OkHttp logging is
  disabled.
- Provider chat, streaming, and the limited enabled-provider catalog require
  a valid authenticated bearer session. Missing, invalid, or expired sessions
  are rejected by the backend before provider execution. Full provider
  inventory, health, and operational endpoints retain their separate
  provider-operator authorization policy.
- Account settings show the authenticated profile, owner-scoped active
  sessions, recent security events, and explicit revocation of other sessions.
  The current session must be ended through logout. Passkeys can be listed and
  revoked by their owner; revocation requires another sign-in method to remain.
- Passkey sign-in and enrollment use Android Credential Manager and the
  backend's challenge/verification flow. Enrollment requires password
  reauthentication; tokens are stored only after server verification. Account
  settings list and revoke owner passkeys without exposing credential IDs or
  public keys; revocation requires password reauthentication. These flows have
  not yet been exercised with a registered
  passkey on a physical device.
- Conversation history is stored locally in encrypted preferences, bounded to
  the most recent 40 turns with a 4,000-character per-turn storage limit.
  Up to 12 prior turns are included as context in chat requests. History is not
  synchronized to the backend and is erased on logout or when the user clears
  it. Offline behavior retains safe drafts, but does not queue/replay operations.
- Memory consent, confirmed Digital Twin records, saved memories, pending
  candidates, provenance, correction/deletion, history, and server sync
  changes are exposed. Offline synchronization/reconciliation and a client
  workflow for resolving sync conflicts are not implemented; no memory writes
  are silently queued.
- The Android acceptance workflow uses test doubles. Live login, provider
  availability, backend authorization, external session revocation, and real
  provider streaming remain unverified without a configured backend and test
  account.
