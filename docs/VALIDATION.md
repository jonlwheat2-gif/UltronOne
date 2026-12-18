# Validation evidence

This document records executed checks and explicit limits. It is not a feature-parity or release-readiness claim.

## Current working tree — 2026-12-18

The browser-voice checkpoint was committed as `1490c902ffba631b61688ceb28371b05e888eaaf` and opened as PR #7. The memory-provenance slice described below was subsequently implemented in the working tree and has separate local evidence; it has not yet been pushed or run in CI.

### Passed in this Linux environment

Environment: Linux, Python **3.11.2** (project documentation targets Python 3.12+), Node.js **22.22.3**, with dependencies resolved from the lockfiles.

- `npm test`: **101 backend tests passed** and **11 frontend tests passed** in three Vitest files. One Starlette deprecation warning remains.
  - Voice coverage includes setting defaults/round trips, invalid types and values, non-finite/overflowing numbers, transcript assembly and bounds, Markdown-to-speech cleanup, voice selection, recognition errors, and the loopback npm-script regression.
  - Memory-trust coverage includes schema-v1/v2 migration to v3, fail-closed legacy rows, trusted-only store recall, unknown future tiers, inspection versus model-use retention timestamps, exact-content typed review, stale-content rejection, risky-write quarantine, document filename/chunk binding, imported-memory review, and the shared agent-prompt/memory-tool policy. Frontend tests cover trust labels, unknown-tier presentation, and exact review phrases.
- `npm run lint`: Ruff correctness checks passed for backend, tests, runtime entry, and scripts.
- `npm run build`: TypeScript checking and Vite production build passed; **1,849 modules** transformed, with both `index.html` and `hud.html` outputs.
- `npm run audit:python`: pip-audit reported **no known vulnerabilities** for the resolved development and Windows requirement sets at check time. This is an advisory/resolution check on Linux, not a Windows runtime test or a guarantee about future advisories.
- `npm audit --audit-level=high` and the same command with `--prefix frontend`: both reported **0 vulnerabilities**. An older Vitest 2.1.9 installation introduced advisories during development and was replaced; the committed runner is Vitest 5.1.2 with Node 22.12+.
- Python `compileall` passed for backend, tests, runtime entry, and scripts. `node --check` passed for the development launchers. Both workflow YAML files parsed with the project Python environment. `git diff --check` passed.
- Assistant messages enter the frontend’s speakable message list on `message_completed`, not on streaming `message_delta` events. This is a source-level event-order check, not an interactive speech test.
- Catalog contents were checked directly: **86 entries = 11 ready / 18 partial / 57 planned**, with unique IDs. The memory slice adds one distinct partial `memory-trust` row.
- The working tree updates checkout/setup-node/setup-python/upload-artifact to their v7 major lines; their inspected `action.yml` files declare Node 24. This removes the known Node-20 action runtime warning only after CI confirms it; the update has not yet run remotely.

The network tests use deterministic DNS/backend fakes plus a local HTTP server. They do not constitute a real external-provider, public-TLS, proxy, captive-network, or adversarial-network test. Speech tests exercise pure logic and settings validation; they do not access a microphone or speech service. Memory tests use isolated SQLite databases and API/test-client fakes; they do not prove interactive rendering, native-webview behavior, or real provider egress.

### Memory behavior and boundaries

- Schema **v3** stores `trust`, `trust_reason`, and `reviewed_at`. Only `trusted` rows are model-recallable. `auto` means pending user review; `untrusted` means quarantined; unknown values fail closed.
- Legacy rows migrate to pending with `legacy_unreviewed`, not silently trusted recall. Agent-derived, imported, and newly indexed document rows also start pending. Narrow heuristic matches start rows quarantined even on an explicit write; a user can subsequently approve the exact text through typed review.
- Local Memory page search is an inspection path and includes pending/quarantined rows. Agent system-prompt construction, the `memory_search` tool, and deterministic demo recall use the separate trusted-only path. Inspection does not update `last_used_at`; actual model recall does.
- Memory review requires `TRUST` or `QUARANTINE` plus the exact displayed content. Document review requires `TRUST DOCUMENT` plus the exact filename and chunk count. The UI uses an inline panel rather than a new native dialog dependency.
- Export schema is **v3**. Imports accept v1/v2/v3 but deliberately do not restore memory trust, credentials, active skills, retention enablement, or replayable tool traces.
- These heuristics are not a complete prompt-injection defense. Trusting content means it may be sent to the user-selected provider when memory retrieval is enabled; the UI states this before confirmation. Revocation applies to subsequent recall, not a promise to rewrite already-sent prompts or conversation history.

### Reference research evidence

`docs/FULL-FEATURE-INTEGRATION.md` records the complete target map and source-review boundaries at OpenUltron commit `997ff412572217bbee62c4a698f50a8ea821abe8` and AbuZar-Ansarii/Ultron commit `1f16aa19e15e160fd434132c965aded489029a9d`.

- OpenUltron had 11 successful checks at the inspected commit. Its package identifies as Alpha. Source review found reusable speech, memory-provenance, file-policy, scheduler, and connector patterns, but also an incomplete Gmail callback, broad shared Google scopes, hard-coded Pilot model routing, streamed Pilot actions, and expression-resource risks.
- AbuZar/Ultron has 54 action files: 51 `TOOL` declarations and three helpers. All 54 parsed statically. It has no repository test suite or CI checks. Source review found shell construction, false-success media results, volatile timers/undo, silent audio-device fallback, and provider inconsistencies. None of these reference applications or risky actions was executed during this assessment.
- The full target includes current catalog capabilities plus additional OpenUltron connectors, channels, engines, tools, workflows, evals, learning, MCP/A2A, sandboxes, CLI, deployment, and separately opt-in Pearl mining. Inclusion in that target is not implementation evidence.

### Remote CI evidence and installer limitation

- PR #6 Linux job `155491032745` passed. Its Windows job `155491031797` passed dependency installation, audits, lint/tests/frontend build, and packaged Python sidecar smoke testing, then failed **Build unsigned MSI and NSIS installers**; artifact upload was skipped.
- Post-merge run `50400354581`: Linux job `155500935780` passed. Windows job `155500933663` reached the same installer step and failed; upload was skipped. Earlier Windows runs also failed at that step, so the failure is not attributable to PR #6 without evidence.
- **PR #7 at commit `1490c90`:** Linux job `155508370560` / run `50402528037` passed on Python 3.12 and Node 22. Windows job `155508371161` / run `50402528358` passed setup, dependencies, audits, lint/tests/frontend build, and packaged sidecar smoke, then failed MSI/NSIS bundling. The new diagnostic step succeeded and uploaded artifact **17271979472**, `ultron-one-windows-installer-diagnostics` (2,898 bytes).
- The sandbox download of that artifact failed with network EOF. The public job page and check annotations exposed only `Process completed with exit code 1` plus the Actions Node-20 deprecation warning, not the bundler error. Therefore the installer root cause is **still unknown**. The artifact is available through GitHub to a normal authenticated connection; no installer fix is claimed.
- The remote PR #7 jobs tested the browser-voice commit, not the later uncommitted memory slice. Current-memory CI evidence does not yet exist.

### Not verified in this environment

- Rust/cargo is unavailable here. Rust native-dev token changes have **not** been compiled, formatted with rustfmt, or exercised in Tauri.
- Local Python 3.12, local Windows, MSI/NSIS production, installer behavior, and real Windows hardware have not run here. Remote Python 3.12 Linux and Windows test/sidecar steps passed at PR #7's voice commit, but no installer has been produced or validated.
- No interactive browser/UI test, real external AI-provider request, microphone/dictation test, browser-vendor recognition test, speech-output test, memory-review rendering test, tray/global-shortcut/autostart/notification test, UI-automation test, or real Windows hardware test was completed.
- Browser voice remains **partial**. Native offline STT/TTS, wake word, Voice ID, native device selection, and single-listener arbitration remain planned. Browser recognition and some speech voices may use vendor services; Ultron One does not save dictation audio and does not auto-send transcripts.
- Memory trust remains **partial** pending interactive/native review and real provider-egress validation. Hybrid retrieval/evals, editing/deduplication, encrypted memory storage, sensitive-file policy, and multi-hop graph traversal remain incomplete.
- Full parity is not claimed. The implementation registry is **86 entries: 11 ready, 18 partial, 57 planned**. The broader target in `docs/FULL-FEATURE-INTEGRATION.md` contains many capabilities not yet implemented or cataloged here.

## Backup-time baseline — earlier on 2026-12-18

The pre-hardening baseline had **31 passing backend tests**, a successful TypeScript/Vite build, and successful Python compilation. PR #6 subsequently recorded 77 passing backend tests; the browser-voice checkpoint recorded 94 backend plus 8 frontend tests. Those results are superseded by the current 101-backend/11-frontend local result above, but none supplies Windows-installer, native-shell, interactive-voice/review, real-provider, or full-parity evidence.

A reminder test previously exposed a stale `scheduled` status in the due-event payload. `ReminderService.pop_due()` was corrected to return the committed `delivered` state.

Original PNG/ICO/SVG icons were generated locally and their file formats inspected. Generated executables, installers, dependencies, runtime data, credentials, caches, and workspace user content are intentionally excluded from Git.
