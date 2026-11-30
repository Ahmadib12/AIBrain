# Android and Desktop Application Foundations

The Android application is implemented under `android/`. The first desktop application slice is implemented under `desktop/` as part of M22; desktop parity and release acceptance are still in progress.

## Shared backend contract

Future clients should use:

- `/api/v1/auth/*` for registration, login, session, account, passkey, and security-event operations.
- `/api/v1/personal/*` for consent, memory, export, retention, and learning controls.
- `/api/v1/multi-agent/*` for owner-scoped specialist roles and coordination plans.
- `/api/v1/tools` for tool discovery.
- `/api/v1/intelligence/process` for bounded request/response intelligence.
- `/api/v1/intelligence/process/stream` for the current SSE-style response foundation.

## Required client boundaries

Android and desktop clients must:

- use secure platform credential storage;
- never store bearer credentials in logs or unencrypted application state;
- present consent and confirmation for consequential actions;
- keep authorization decisions in the backend;
- support session revocation;
- use the shared API schemas without duplicating provider or memory policy;
- disclose whether processing is local or cloud-backed.

## Explicit limitations

This repository has not tested:

- Android device behavior;
- desktop native runtimes;
- microphone or voice capture;
- accessibility APIs;
- ordinary SIM/cellular call capture;
- VoIP application integration.


## M22 desktop implementation boundary

The desktop client is a Kotlin/JVM application using the JDK HTTP client and
Swing. It uses the shared authentication, provider-catalog, streamed chat,
account/session, passkey inventory/revocation, multi-agent coordination, and
personal-memory APIs. The desktop exposes explicit consent and confirmation
before enabling personal-memory retrieval, executing multi-agent plans,
revoking account credentials, or deleting an account. Account deletion
requires typing `DELETE`; the in-memory session and conversation state are
invalidated before the authenticated deletion request, and the encrypted
session file is removed on a best-effort basis. Active SSE chat streams can be
cancelled by closing their response body, and cancelled or stale stream
callbacks are fenced from updating the conversation. Backend error details
are not surfaced directly to the UI. Both the transcript and bounded
conversation context are cleared on logout, session expiry, or account switch.

The local session vault uses PBKDF2-HMAC-SHA256 key derivation and AES-256-GCM;
the vault passphrase is never persisted. Its directory and file permissions are
restricted on POSIX systems. This is an interim encrypted vault, not native OS
keychain integration. HTTP redirects are disabled and the client requires
HTTPS except for loopback development.

M22 is not a complete Android feature-parity release. WebAuthn enrollment and
authentication ceremonies, native OS keychain integration, advanced memory
editing/history and sync, live multi-agent progress/retry, accessibility
validation, signed installers, offline synchronization, and platform runtime
acceptance on Windows and macOS remain release gates. Linux app-image startup
is smoke-tested under Xvfb in desktop CI; this is not clean-install or
accessibility acceptance.
