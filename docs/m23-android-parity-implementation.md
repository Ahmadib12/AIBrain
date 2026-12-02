# M23 Android Parity Implementation

## Implemented

- Multi-agent plans now show their request, subtask roles, goals, status,
  dependencies, and available results in a review dialog before execution.
  Dismissing the dialog does not execute the plan; execution remains an
  authenticated repository request and does not confer backend tool
  authorization.
- Memory consent is granted only after an informed confirmation. The screen
  describes the data involved, retention, revocation, and purge behavior, then
  displays the returned consent state and retention period.
- Memory export waits for Android's document-creation picker before making the
  owner-authenticated export request. Cancellation makes no request; export
  bytes are cleared after writing, including on failure.
- Account security displays only the number of unused recovery codes, or an
  unavailable state. Recovery secrets are never returned by this status view.
- Removed duplicate passkey inventory rendering while retaining the existing
  inventory and revocation flow.

## Regression coverage added (not yet executed)

Repository tests cover consent request/response fields, owner bearer
authorization, export parsing, recovery-status parsing, and both session-token
and conversation-history clearing after unauthorized requests. A repository
regression also checks that logging into another account after logout does not
restore the prior account's conversation history. Additional repository
regressions verify failed consent grant/revoke requests propagate and that a
new login after session expiry has no prior-account conversation history.
Compose
journey tests cover plan review, dismissal and single execution; explicit
consent; export cancellation, empty and populated exports, and network errors;
recovery-status availability and unavailability; and unique passkey inventory
rendering. The plan confirmation test also holds execution in flight and checks
that another review submission is disabled.

Existing repository coverage also verifies memory-consent revocation and
retention routes. These additions and existing tests have not run in this
environment.

## Backend API contracts

- `POST /api/v1/multi-agent/plans` accepts a request string, optional subtasks,
  and a concurrency limit. The authenticated plan response includes a nested
  request object and subtasks with role, goal, status, dependencies, and
  available result details. Android sends
  `POST /api/v1/multi-agent/plans/{planId}/execute` only after the user
  confirms.
- `POST /api/v1/personal/memory/consent` uses the current owner's bearer token
  and sends `{"retention_days": N}`, where `N` is 1–3650 (default 365). The
  response contains `consent` with status, enabled flag, policy version,
  retention days, grant/revocation timestamps, plus a notice string.
- `POST /api/v1/personal/memory/export` uses the current owner's bearer token
  and returns schema version, owner ID, export timestamp, consent, memories,
  and change history. Android requests this only after a document destination
  is selected.
- `GET /api/v1/auth/passkeys/recovery-codes/status` returns only
  `{"remaining": integer}`. The Android screen does not request or display
  recovery-code values.

## Verification status

### Tested and passed

- `git diff --check`

### Not run

- `:app:testDebugUnitTest`: Gradle was invoked but no test cases ran.
- `:app:assembleDebug`: not run.
- `:app:connectedDebugAndroidTest`: not run.
- Backend tests: not run; backend code/contracts were not changed.

### Blocked by environment

Implementation is present, but M23 Android acceptance is **not verified**.
The Android README documents the Gradle wrapper commands and requires an
Android SDK plus an API 35 Google APIs emulator. JVM test/build execution with
the installed supported JDK 17 was attempted with
`cd android && JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 PATH=/usr/lib/jvm/java-17-openjdk-amd64/bin:$PATH ./gradlew :app:testDebugUnitTest`.
Gradle failed before running tests because no Android SDK location is
configured (`ANDROID_HOME`, `ANDROID_SDK_ROOT`, or `android/local.properties`);
`sdkmanager` and `adb` are unavailable on `PATH`. Therefore no Android test
cases passed or failed, and no APK assembly or emulator run completed. No
backend contracts were changed, so backend tests were not run.

### Remaining acceptance gaps

- Configure an approved Android SDK and API 35 Google APIs emulator, then run
  the unit tests, APK assembly, and instrumentation suite.
- No direct UI assertion currently checks that export bytes are zeroed after
  the writer returns or that a document-picker launch exception is surfaced;
  those paths are implemented but unverified.
- Consent grant/revoke failure UI states, document write/close failure UI
  states, temporary export-byte zeroization, and session-expiry/account-switch
  UI isolation are not covered by instrumentation tests.
- Live backend behavior and owner isolation are not integration-tested here.
