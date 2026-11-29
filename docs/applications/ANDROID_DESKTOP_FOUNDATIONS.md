# Android and Desktop Application Foundations

The Android application is implemented under `android/`. The first desktop application slice is implemented under `desktop/` as part of M22; desktop parity and release acceptance are still in progress.

## Shared backend contract

Future clients should use:

- `/api/v1/auth/*` for registration, login, session, and account operations.
- `/api/v1/personal/*` for memory and learning controls.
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
Swing. It uses the shared authentication, provider-catalog, and chat endpoints.
The local session vault uses PBKDF2-HMAC-SHA256 key derivation and AES-256-GCM;
the vault passphrase is never persisted. HTTP redirects are disabled and the
client requires HTTPS except for loopback development.

The first desktop slice is not a complete Android feature-parity release.
Streaming, native OS keychain integration, passkeys, multi-agent workflows,
personal-memory controls, accessibility validation, signed installers, and
offline synchronization require implementation and acceptance before M22
can close.
