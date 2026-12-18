# Backup-time validation — 2026-12-18

This note describes evidence, not aspirational status.

## Passed on the Linux build host

- `npm run build`: TypeScript checking and Vite production build passed for both `index.html` and `hud.html`.
- `npm test`: **31 tests passed**. Coverage includes preference-inflection recall, strict demo/export JSON serialization, pending evolution approval, provider-error redaction, mocked OpenAI-compatible/Anthropic/Gemini transports, BYOK encryption and export exclusion, custom `/models` discovery with sorted/deduplicated model IDs, safe opt-in failover before tool execution, selected text/PDF/DOCX/PPTX indexing/search/removal, compressed document safety limits, invalid binary handling, and extension validation, safe export/import merge with pending-only skills and tool-trace exclusion, persisted credential-key restart/decrypt behavior, desktop feature gates, system telemetry, reminder persistence/cancellation, one-shot due delivery, mocked Open-Meteo mapping, API-token enforcement, and CORS preflight.
- Python compilation passed for backend modules, tests, runtime entry, and build scripts.
- Original PNG/ICO/SVG icons were generated locally and their file formats inspected.

A reminder test initially exposed a stale `scheduled` status in the due-event payload. `ReminderService.pop_due()` was corrected to return the committed `delivered` state, and the complete suite then passed.

## Incomplete or not verified

- The Windows-target Rust `cargo check` was stopped during dependency compilation. It produced **no final compile result**. Do not treat the native shell as compiled.
- The PyInstaller sidecar builder has not yet been executed end to end.
- The Windows GitHub Actions workflow has not run; no MSI, NSIS installer, or Windows executable has been produced.
- No interactive browser test, real external AI-provider request, microphone test, tray test, global-shortcut test, autostart test, native notification test, UI-automation test, or Windows hardware test has been completed.
- Full parity is not claimed. The registry contains 84 entries: **11 ready, 16 partial, 57 planned**. “Ready” describes this implementation's current status, not complete equivalence to every upstream behavior.
- Native voice, Voice ID, Pilot/input control, screen vision, gestures, camera/sentry, IoT, messaging, network scanning, and most workstation modules remain partial or planned.

## Restore/build note

This archive contains source, lockfiles, tests, icons, and documentation. It intentionally excludes `.venv`, `node_modules`, `frontend/dist`, `src-tauri/target`, generated sidecars, runtime data, credentials, caches, and workspace user content. Reinstall dependencies and rebuild generated artifacts using the README.
