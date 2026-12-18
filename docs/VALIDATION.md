# Validation evidence

This document records executed checks and explicit limits. It is not a feature-parity or release-readiness claim.

## Current branch — 2026-12-18

### Passed in this Linux environment

Environment: Linux, Python **3.11.2** (the project documentation targets Python 3.12+), Node.js dependencies installed from the lockfiles.

- `npm test`: **77 tests passed** in 2.68 seconds. One Starlette deprecation warning remains. Coverage now includes schema-v2 migration and corrupt/newer database handling; opt-in retention; scoped/full clears; confirmation before run cancellation; credential-key rotation and external-key refusal; Host/Origin/WebSocket guards; private/LAN and metadata policy; DNS classification and connection pinning; original TLS SNI preservation; a real loopback HTTP provider request through the pinned transport; bounded HTML/search parsing; and existing provider, memory, document, import/export, desktop, and reminder behavior.
- `npm run lint`: Ruff correctness checks passed for backend, tests, runtime entry, and scripts.
- `npm run build`: TypeScript checking and Vite production build passed; 1,846 modules transformed, with both `index.html` and `hud.html` outputs.
- `npm run audit:python`: pip-audit reported **no known vulnerabilities** for the resolved development and Windows requirement sets at check time. This is an advisory/resolution check on Linux, not a Windows runtime test or a guarantee about future advisories.
- `npm audit --audit-level=high` and the same command with `--prefix frontend`: both reported **0 vulnerabilities**.
- Python `compileall` passed for backend, tests, runtime entry, and scripts. `node --check` passed for the development launchers. `node scripts/tauri-dev.mjs --help` reached the Tauri CLI help successfully; this did not compile or launch the native shell.
- `git diff --check` passed before the final documentation-only edits and is rerun before commit.

The network tests use deterministic DNS/backend fakes plus a local HTTP server. They do not constitute a real external-provider, public-TLS, proxy, captive-network, or adversarial-network test.

### Not verified in this environment

- Rust/cargo is unavailable here. The Rust native-dev token change has **not** been compiled, formatted with rustfmt, or exercised in Tauri.
- Python 3.12, Windows, PyInstaller sidecar startup, MSI/NSIS production, installer behavior, and the Windows GitHub Actions workflow have not been run for this branch.
- No interactive browser/UI test, real external AI-provider request, microphone/voice test, tray/global-shortcut/autostart/notification test, UI-automation test, or real Windows hardware test was completed.
- GitHub CI checks will provide separate evidence only after they actually run on the pushed branch. Local audits and tests do not prove those jobs passed.
- Full parity is not claimed. The registry remains **84 entries: 11 ready, 16 partial, 57 planned**. Reference inventory and deep feature-by-feature comparison remain incomplete.

## Backup-time baseline — earlier on 2026-12-18

The pre-edit baseline had **31 passing tests**, a successful TypeScript/Vite build, and successful Python compilation. Its coverage included demo/export serialization, provider mocks and BYOK exclusion, model discovery, opt-in failover, document indexing/search/removal, safe import merge, credential-key restart behavior, desktop gates, telemetry, reminders, token enforcement, and CORS preflight. Those baseline results are superseded by the 77-test result above for this branch, but they do not supply Windows or native-shell evidence.

A reminder test previously exposed a stale `scheduled` status in the due-event payload. `ReminderService.pop_due()` was corrected to return the committed `delivered` state.

Original PNG/ICO/SVG icons were generated locally and their file formats inspected. Generated executables, installers, dependencies, runtime data, credentials, caches, and workspace user content are intentionally excluded from Git.
