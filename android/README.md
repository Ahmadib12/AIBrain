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

Run the same checks locally with an Android SDK and an API 35 emulator:

```bash
cd android
./gradlew testDebugUnitTest
./gradlew connectedDebugAndroidTest
```

These are mock-backed contract checks, not proof of a live backend/provider
integration. Set `AIBRAIN_API_BASE_URL` to an explicitly configured backend to
perform real integration testing. No credentials are embedded or logged.

The client contracts use the existing routes: `POST /api/v1/auth/login`,
`POST /api/v1/auth/logout`, passkey authentication options/verify under
`/api/v1/auth/passkeys/authentication/...`, `POST /api/v1/providers/chat`,
`POST /api/v1/providers/chat/stream`, multi-agent roles and plan CRUD/execute/
cancel under `/api/v1/multi-agent/...`, and personal memory consent, retention,
Digital Twin, records, candidates, history, and sync under
`/api/v1/personal/...`.

## Security and integration boundaries

- Session tokens and drafts use AndroidX encrypted preferences backed by an
  Android Keystore master key. Logout clears local data synchronously even if
  the revocation request fails; the UI warns when server-side revocation could
  not be confirmed. HTTP 401 responses clear the local session.
- HTTPS is required in the normal app configuration. Only the debug build
  permits cleartext access to `localhost` for emulator tests. Android backup
  is disabled, sensitive app screens set `FLAG_SECURE`, and OkHttp logging is
  disabled.
- Provider chat/stream requests currently include the bearer token, but the
  backend `/api/v1/providers/chat` and `/api/v1/providers/chat/stream` handlers
  do not currently depend on an authenticated-user dependency. The token is
  therefore not enforced by those backend routes; this must be resolved on the
  backend before treating chat as owner-authenticated in production.
- Passkey sign-in uses Android Credential Manager and the backend's
  challenge/verification flow; a token is stored only after server verification.
  The flow has contract coverage but has not been exercised with a registered
  passkey on a physical device. Session listing/revocation is not yet exposed
  in the client. Session expiry is handled when an authenticated endpoint
  returns HTTP 401.
- Conversation history is not durable on the backend; the client keeps only a
  local encrypted draft and current in-memory response. Offline behavior shows
  connectivity and retains safe drafts, but does not queue/replay operations.
- Memory consent, confirmed Digital Twin records, saved memories, pending
  candidates, provenance, correction/deletion, history, and server sync
  changes are exposed. Offline synchronization/reconciliation and a client
  workflow for resolving sync conflicts are not implemented; no memory writes
  are silently queued.
- The Android acceptance workflow uses test doubles. Live login, provider
  availability, backend authorization, external session revocation, and real
  provider streaming remain unverified without a configured backend and test
  account.
