# M22 Desktop Client Closeout

## Verified implementation

- Kotlin/JVM Swing desktop client for Linux, Windows, and macOS.
- Native credential storage is implemented behind OS-specific backends:
  - Windows Credential Manager through the Windows Credential API scripts.
  - macOS Keychain through `/usr/bin/security`.
  - Linux Secret Service through `secret-tool`.
- Native storage is never used as an implicit success bypass. The client falls back to the existing AES-256-GCM encrypted vault only when native storage is unavailable or inaccessible.
- A loopback browser ceremony invokes `navigator.credentials.create/get` and submits assertions to backend verification. The current ephemeral localhost origin does not align with the configured production RP ID/allowed-origin contract; a stable, trusted origin bridge is still required before desktop passkeys can be accepted as production-ready.
- Multi-agent plans use existing owner-scoped plan APIs, retain proposal review and explicit execute/cancel confirmation, poll status, and display subtask/dependency state and saved history.
- Personal memory uses existing consent, edit, history, candidate, export, deletion, and retention endpoints. Candidate resolution remains explicit and account-owner scoped.
- Chat cancellation, stale-response suppression, session expiry invalidation, logout invalidation, account switching, and account deletion local invalidation are preserved.

## Runtime and test verification

- Desktop unit/API/vault tests: 32 passed.
- Targeted backend WebAuthn, memory, and multi-agent regressions: 108 passed.
- Desktop build and `installDist`: passed with JDK 17.
- Linux unsigned app-image packaging: passed with `jpackage`.
- Linux Xvfb startup smoke: not executed locally because `Xvfb`/`xvfb-run` is unavailable in the container.

## Unsigned artifact boundary

CI app-images are not signed installers. They do not establish clean-install, upgrade, uninstall, updater, accessibility, or hardware passkey acceptance. Signing credentials and identity are not invented or stored in the repository.

## Cross-platform acceptance gaps

- Physical Windows/macOS native credential-store and passkey acceptance, plus a trusted desktop WebAuthn origin bridge compatible with the backend RP ID/allowed-origin contract.
- Windows and macOS packaged application startup.
- Keyboard navigation, focus, screen-reader, and high-contrast acceptance on each OS.
- Clean installation, upgrade, uninstall, and relaunch after native-store lock/recovery events.
- Signed MSIX/MSI/DMG/PKG installer acceptance with user-supplied certificates.
- Production WebAuthn RP ID and allowed-origin configuration for a stable, trusted desktop ceremony origin.

## Security boundaries

- Backend bearer authorization remains authoritative.
- Provider credentials remain server-owned.
- No client-side passkey success bypass exists.
- No bearer token or account password is logged or persisted in plaintext.
- Native credential-store and vault failures fail closed to the required passphrase/reauthentication boundary.
- Chat and session state are isolated across account switches and invalidated on logout/account deletion.
