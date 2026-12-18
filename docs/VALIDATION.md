# Validation evidence

This document records executed checks and explicit limits. It is not a feature-parity or release-readiness claim.

## Current branch — 2026-12-18

### Passed in this Linux environment

Environment: Linux, Python **3.11.2** (project documentation targets Python 3.12+), Node.js **22.22.3**, with dependencies resolved from the lockfiles.

- `npm test`: **94 backend tests passed** and **8 frontend tests passed** in two Vitest files. One Starlette deprecation warning remains. Backend coverage includes the previous security/lifecycle/provider/memory/desktop suites plus voice-setting defaults, round trips, invalid booleans/strings/numbers, non-finite and overflowing numbers, and browser-voice catalog evidence. Frontend coverage includes final/interim transcript assembly, append and message limits, Markdown-to-speech cleanup, long-reply bounds, browser voice identifiers/selection, recognition errors, and the loopback npm-script regression.
- `npm run lint`: Ruff correctness checks passed for backend, tests, runtime entry, and scripts.
- `npm run build`: TypeScript checking and Vite production build passed; **1,848 modules** transformed, with both `index.html` and `hud.html` outputs.
- `npm run audit:python`: pip-audit reported **no known vulnerabilities** for the resolved development and Windows requirement sets at check time. This is an advisory/resolution check on Linux, not a Windows runtime test or a guarantee about future advisories.
- `npm audit --audit-level=high` and the same command with `--prefix frontend`: both reported **0 vulnerabilities**. An older Vitest 2.1.9 installation introduced advisories during development and was replaced; the committed runner is Vitest 5.1.2 with Node 22.12+.
- Python `compileall` passed for backend, tests, runtime entry, and scripts. `node --check` passed for the development launchers. Both workflow YAML files parsed with the project Python environment. `git diff --check` passed.
- Assistant messages enter the frontend’s speakable message list on `message_completed`, not on streaming `message_delta` events. This is a source-level event-order check, not an interactive speech test.

The network tests use deterministic DNS/backend fakes plus a local HTTP server. They do not constitute a real external-provider, public-TLS, proxy, captive-network, or adversarial-network test. Speech tests exercise pure logic and settings validation; they do not access a microphone or speech service.

### Reference research evidence

`docs/FULL-FEATURE-INTEGRATION.md` records the complete target map and source-review boundaries at OpenUltron commit `997ff412572217bbee62c4a698f50a8ea821abe8` and AbuZar-Ansarii/Ultron commit `1f16aa19e15e160fd434132c965aded489029a9d`.

- OpenUltron had 11 successful checks at the inspected commit. Its package identifies as Alpha. Source review found reusable speech, memory-provenance, file-policy, scheduler, and connector patterns, but also an incomplete Gmail callback, broad shared Google scopes, hard-coded Pilot model routing, streamed Pilot actions, and expression-resource risks.
- AbuZar/Ultron has 54 action files: 51 `TOOL` declarations and three helpers. All 54 parsed statically. It has no repository test suite or CI checks. Source review found shell construction, false-success media results, volatile timers/undo, silent audio-device fallback, and provider inconsistencies. None of these reference applications or risky actions was executed during this assessment.
- The full target includes current catalog capabilities plus additional OpenUltron connectors, channels, engines, tools, workflows, evals, learning, MCP/A2A, sandboxes, CLI, deployment, and separately opt-in Pearl mining. Inclusion in that target is not implementation evidence.

### Remote CI evidence and installer limitation

- PR #6 Linux job `155491032745` passed. Its Windows job `155491031797` passed dependency installation, audits, lint/tests/frontend build, and packaged Python sidecar smoke testing, then failed **Build unsigned MSI and NSIS installers**; artifact upload was skipped.
- Post-merge run `50400354581`: Linux job `155500935780` passed. Windows job `155500933663` reached the same installer step and failed; upload was skipped. Earlier Windows runs also failed at that step, so the failure is not attributable to PR #6 without evidence.
- GitHub annotations exposed only `Process completed with exit code 1`, not the bundler error. Attempts to download job logs failed with network EOF/404 responses. The current branch therefore adds verbose tee'd installer output and an on-failure diagnostic artifact. **This is a diagnostic change, not a proven installer fix. Current-branch CI has not yet run.**

### Not verified in this environment

- Rust/cargo is unavailable here. Rust native-dev token changes have **not** been compiled, formatted with rustfmt, or exercised in Tauri.
- Python 3.12, local Windows, MSI/NSIS production, installer behavior, and current-branch GitHub Actions have not run locally. Remote Windows tests and sidecar smoke passed on the merge commit, but no installer has been produced or validated.
- No interactive browser/UI test, real external AI-provider request, microphone/dictation test, browser-vendor recognition test, speech-output test, tray/global-shortcut/autostart/notification test, UI-automation test, or real Windows hardware test was completed.
- Browser voice remains **partial**. Native offline STT/TTS, wake word, Voice ID, native device selection, and single-listener arbitration remain planned. Browser recognition and some speech voices may use vendor services; Ultron One does not save dictation audio and does not auto-send transcripts.
- Full parity is not claimed. The implementation registry is **85 entries: 11 ready, 17 partial, 57 planned**. The broader target in `docs/FULL-FEATURE-INTEGRATION.md` contains many capabilities not yet implemented or cataloged here.

## Backup-time baseline — earlier on 2026-12-18

The pre-hardening baseline had **31 passing backend tests**, a successful TypeScript/Vite build, and successful Python compilation. PR #6 subsequently recorded 77 passing backend tests. Those results are superseded by the current 94-backend/8-frontend result above, but none supplies Windows, native-shell, interactive-voice, or full-parity evidence.

A reminder test previously exposed a stale `scheduled` status in the due-event payload. `ReminderService.pop_due()` was corrected to return the committed `delivered` state.

Original PNG/ICO/SVG icons were generated locally and their file formats inspected. Generated executables, installers, dependencies, runtime data, credentials, caches, and workspace user content are intentionally excluded from Git.
