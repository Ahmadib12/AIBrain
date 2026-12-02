# AIBrain Desktop — M22

A native desktop client for Windows, macOS, and Linux built on Kotlin/JVM and
Swing. It talks only to AIBrain's versioned backend APIs; provider credentials,
authorization policy, memory policy, and consequential-action decisions remain
server-owned.

## Build and run

Requires JDK 17 or newer and Gradle 8.10.2 or newer.

```bash
cd desktop
gradle test
gradle run
# Build a native application image (JDK jpackage)
gradle installDist
jpackage --type app-image --input build/install/aibrain-desktop/lib --name AIBrain --main-jar aibrain-desktop-0.1.0.jar --main-class com.aibrain.desktop.DesktopMainKt --dest build/package
```

Configure the API origin before launch:

```bash
AIBRAIN_API_BASE_URL=https://your-aibrain-api.example gradle run
```

HTTPS is mandatory. Plain HTTP is accepted only for localhost development.
The default API URL is intentionally invalid.

## Implemented desktop foundation

- Desktop sign-in and account registration against the shared auth API.
- Authenticated chat with backend SSE streaming and enabled-provider selection.
- Bounded in-memory multi-turn context (last 12 user/assistant messages); conversation text is not persisted to the session vault and both context and transcript are cleared on logout, session expiry, or account switching.
- Account profile and active-session listing, with confirmation before revoking another owned session (the current session must be ended through logout).
- Passkey inventory, recovery-code count, recent session security events, and password-reauthenticated passkey revocation.
- Multi-agent plan creation using backend-provided specialist roles and 2–3 explicit subtasks, saved-plan history/status, review before execution, and explicit confirmation before execution or cancellation.
- Personal-memory consent status, explicit consent grant, retention updates, record listing, export, individual/all-record deletion, and consent revocation with optional purge.
- Explicit logout and server-side session revocation attempt.
- Explicit account deletion with typed confirmation and immediate local-session invalidation.
- Cancellation of active SSE chat streams; cancelled or stale responses are not added to conversation history.
- Native OS credential-store integration for Windows Credential Manager, macOS Keychain, and Linux `secret-tool` Secret Service.
- Encrypted AES-256-GCM vault fallback for native-store-unavailable, locked, or inaccessible conditions.
- Atomic vault writes and owner-only POSIX file permissions where supported.
- Real passkey registration and sign-in ceremonies in the system browser, followed by backend challenge and credential verification.
- Multi-agent plan status refresh/polling, execution confirmation, cancellation confirmation, subtasks, dependencies, and saved-plan history.
- Memory editing, history, candidate review/approval/rejection, export, deletion, retention, and owner-scoped refresh.
- CI builds a native application image for each runner OS (Windows, macOS, Linux) and publishes it as a short-lived unsigned workflow artifact.
- Local logout invalidates the in-memory session immediately; server-side revocation is confirmed asynchronously so the UI does not block on network failure.
- 401 handling clears the encrypted local session.
- No provider API keys, account passwords, or bearer tokens are written to logs.
- Backend remains authoritative for authorization and model/provider routing.

## Security and current boundaries

The vault passphrase is not stored. Users must enter it to unlock a saved
session. Protect the OS user account and home directory; the vault is not a
substitute for full-disk encryption. On Windows, file ACLs are inherited from
the user profile directory. Do not use an untrusted shared workstation.

The desktop passkey prototype uses a loopback-only local callback and the system browser to invoke `navigator.credentials.create/get`. Its callback uses an ephemeral localhost port, while WebAuthn RP ID and origin validation are enforced by both the browser and backend. This does not yet align with the backend's configured production RP ID/allowed-origin contract, so desktop passkey registration and sign-in are not accepted as production-ready. A stable, trusted origin bridge is still required; no client-side verification bypass is used.

Remaining release gates include physical Windows/macOS passkey and native-keychain acceptance, macOS/Windows application-image startup, keyboard and accessibility acceptance on each OS, clean-install acceptance, signed installers, and updater trust. No signing credentials are inventoried or embedded. CI app-images are unsigned and are not release-ready installer packages.

The M22 CI matrix exercises desktop API/vault tests, compilation, and native
application-image packaging on Ubuntu, Windows, and macOS. The Linux job also
smoke-launches the packaged image under Xvfb. This does not establish
accessibility, installer, signing, or clean-install acceptance. Local
verification may also require the configured JDK 17 toolchain.
