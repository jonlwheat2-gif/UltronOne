# ULTRON ONE

A personal, local-first agent workstation combining ideas from OpenUltron and AbuZar-Ansarii/Ultron. The current implementation uses a React frontend, a loopback FastAPI runtime, SQLite persistence, encrypted BYOK credentials, provider-independent HTTP adapters, and a Tauri 2 native shell with a packaged Python sidecar.

**This is an incomplete implementation, not a claim of full feature parity or a certified Windows release.** See `docs/VALIDATION.md` for validation evidence, `docs/FULL-FEATURE-INTEGRATION.md` for the complete reference-feature target and delivery waves, `docs/MASTER-ROADMAP.md` for the consolidated gap analysis, and `backend/desktop/catalog.py` for the capability-by-capability implementation registry.

## Current experience

- Persistent conversations, local memory/search/graph inspection, user-selected TXT/Markdown/CSV/RST/JSON/PDF/DOCX/PPTX document indexing, activity events, and cancellable agent runs.
- Atomic schema-v7 memory storage with trusted, pending, and quarantined provenance; exact-content and exact-document-revision review; fail-closed legacy migration; and trusted-only agent/tool/demo recall. New manual, demo, agent, import, legacy, and document rows require review before provider context.
- Exact-revision memory editing that does not carry old trust, feedback, or approved relations into new text. Persistent do-not-remember choices quarantine every exact normalized copy and block future exact saves until explicitly allowed; retention preserves them, while an explicit memory wipe/full reset clears them.
- Agentic local memory curation: idempotent helpful/not-helpful ranking feedback, an opt-in post-run or on-demand organizer, and persistent link/deduplicate/forget/narrow-conflict suggestions bound to exact target revisions. Suggestions never auto-apply or delete. Lexical and conflict edges are not traversable; only approved related edges are traversable, capped at two trusted hops.
- Deterministic local demo mode that requires no provider key or network model.
- Opt-in **plan-first and per-tool approval** for model-proposed batches. Automatic mode remains the default; global plan-first holds every batch, while selected tools add review in automatic mode. One selected call holds the whole batch, and structured review reasons are bound into the plan digest. Every plan displays exact arguments and requires an explicit decision before any call runs; malformed or unknown local approval policy fails closed. Later batches need fresh approval, rejection/expiry/Stop prevents the pending batch, and skill allowlists are re-checked at execution time. HTTP fallback uses run/plan polling rather than holding the chat request open. Pending authorization is process-local, limited to 16 plans and five minutes, and never survives restart. Both automation policy keys are excluded from portable export/import; durable approval journaling, risk-tier policies, argument editing, real-provider matrices, and interactive/native certification remain incomplete. Direct demo commands and the separate Windows Pilot approval flow are not replaced by these settings.
- BYOK adapters for OpenAI-compatible services, Anthropic, Gemini, and Ollama through its OpenAI-compatible API. Custom compatible endpoints can list available models from `/models`, while manual model IDs remain supported for providers with nonstandard catalogs. Discovery normalizes up to 200 models with context/tool/vision/streaming/structured-output metadata when supplied, reports truncation, and labels missing evidence **Unknown** rather than guessing. Optional user-ordered provider failover retries before any tools run and never applies to a manually selected chat provider.
- Inspectable provider routing includes per-provider local-only egress policy, enforced after DNS resolution for chats, failover, tests, and discovery. Local-only primaries cannot fail over to public backups; skipped candidates are disclosed. A confirmed reset disables failover and makes every provider local-only. Unsaved diagnostics cannot loosen a saved local-only policy.
- Explicit read-only local model inventory supports user-selected Ollama `/api/tags` + `/api/ps` inspection and LM Studio-compatible `/models` catalogs. It always refuses public targets, uses DNS-pinned GET requests with 1 MB response and 256-level JSON nesting limits, does not retrieve saved keys or persist results, and labels unavailable running state as unknown. No automatic scan, startup, pull, deletion, or inference is performed; real runtime interoperability remains unverified.
- Local provider usage shows call outcomes, latency, reported tokens, and fallback counts without inferring cost. At most 5,000 metadata events are retained; prompts, responses, tool arguments, credentials, raw errors, and connectivity tests are excluded. Clearing usage requires `CLEAR USAGE` and refuses active runs. Capability/metadata UI is compile-checked but not interactively certified; persistent pre-send capability profiles remain incomplete.
- Supervised, declarative skill proposals with execution-time tool allowlist enforcement; generated Python is not hot-loaded.
- Desktop telemetry, fixed-alias application launching, explicit-location Open-Meteo weather, persistent reminders, and timers. One-shot reminders retain edit/snooze/cancel, database-reopen recovery, bounded retries, terminal delivered acknowledgment, overdue-edit prefills, and a due outbox that remains until explicit acknowledgment. Schema v7 also supports explicit elapsed minute/hour/day intervals and local daily/weekly series with a stored IANA timezone, defined DST gap/fold behavior, missed-run coalescing, and atomic revisioned acknowledgment. A recurring row stays due until acknowledged, then advances once to a future occurrence; edit/snooze re-anchors it and cancel stops it. Stale queued events are rejected, tray dismissal is only visual, and the compact HUD keeps a due-count link. Arbitrary cron, generated OS scripts, and autonomous scheduled prompts are not added; native notification and real restart/sleep/wake validation remain open.
- Opt-in, on-demand read-only local network inventory for interfaces, listening/bound sockets, cumulative OS I/O counters, and optionally established connections. Enabling requires typed `ENABLE NETWORK INVENTORY` approval; changing the connection choice or disabling the feature clears displayed results and invalidates in-flight captures. It is not an agent tool or security audit: no packets, DNS queries, reachability scans, subprocesses, configuration changes, or active fallback scans are used.
- Opt-in **partial Windows Pilot** on a supervised native Windows runtime with the Windows desktop `uiautomation` dependency. Typed `ENABLE PILOT INSPECTION` approval unlocks explicit exact-window listing and bounded UIA metadata inspection; every executed plan then requires separate digest-bound approval. **Strict** requires complete-plan approval plus per-action approval. **Autonomous** requires typing `ENABLE AUTONOMOUS PILOT` to accept the exact window, complete plan, and listed risks before skipping repeated prompts. Sensitive password/payment fields, likely secrets, unsupported shortcuts, fresh exact-target/foreground checks, action bounds, redacted durable logs, a 300-second watchdog, explicit/global Stop, double-Esc, and physical-mouse interruption remain mandatory. Input uses fresh UIA validation and bounded SendInput—never streamed model actions, foreground stealing, active-window fallback, screenshots, or agent tools. Stop prevents further actions but cannot undo in-flight input; re-enable is refused until retiring input and hooks exit, shutdown waits up to five seconds for retirement, and hook lifecycle faults require a runtime restart. Real Windows UIA/COM, SendInput, multi-monitor, global-hook, native-webview, and interruption validation remains pending, so this is not a certified autonomous-control release.
- Responsive main UI plus a separate floating-HUD entry point; selected text, PDF/DOCX, and PowerPoint files can be indexed into local memory search, and versioned JSON exports can be merged back without importing credentials or replayable tool traces.
- Native source for sidecar supervision, tray, single instance, global shortcut, autostart, notifications, and main/HUD windows.
- Optional browser dictation with editable transcripts, click/hold-to-talk modes, language selection, and clear vendor-processing disclosure; optional browser speech replies with voice/rate/pitch selection and interruption. Real microphone and speech-output validation is still pending.
- Loopback host/origin guards, HTTP/WebSocket authentication when configured, per-provider private/LAN opt-in, DNS-pinned provider/discovery/search/weather transports, opt-in retention, confirmation-gated data clears, and file-backed credential-key rotation.
- Validated process-start ports/booleans/timezones, synchronized backend/Vite development and preview listeners, explicit native-development mismatch rejection, and an authenticated **Settings → Configuration checklist** with non-secret effective state. `.env` is not auto-loaded; tokens, master keys, and provider credentials are never returned by the diagnostic endpoint. See `docs/CONFIGURATION.md` and `.env.example`.
- An explicit 91-capability implementation catalog: **11 ready / 27 partial / 53 planned**. The broader reference-feature target is tracked separately in `docs/FULL-FEATURE-INTEGRATION.md`.

Outside the partial, explicitly approved Windows Pilot panel, high-risk mouse/keyboard control, arbitrary shell execution, credential reading, general file deletion, camera/sentry, messaging, and network scanning are not exposed as autonomous agent tools. Their separate opt-in modules, licensing review, confirmation gates, privacy controls, and emergency-stop behavior remain implementation work.

## Development

Prerequisites: Node.js 22.12+, Python 3.12+, and Rust stable for native work. Windows native builds also require Microsoft C++ Build Tools and WebView2.

```bash
npm ci
npm ci --prefix frontend
python -m venv .venv
# Activate .venv using your shell's normal convention, then:
python -m pip install --upgrade "pip>=26.1.2,<27" "setuptools>=84.1,<85"
python -m pip install -r requirements-dev.txt
npm run lint
npm test
npm run audit:python
npm run dev
```

`npm run dev` starts the browser-oriented FastAPI runtime on `127.0.0.1:8765`, Vite development on strict port 5173, and uses the same configured backend port for HTTP/WebSocket proxies. Vite preview defaults to strict port 4173. `ULTRON_PORT`, `ULTRON_VITE_PORT`, and `ULTRON_VITE_PREVIEW_PORT` support validated browser-development overrides; the launcher passes one normalized environment to both children and adds the actual local origins. `npm run runtime` starts only FastAPI. `.env.example` is a safe reference, not an auto-loaded file; see `docs/CONFIGURATION.md` for every supported variable and PowerShell examples.

`npm run tauri:dev` uses a wrapper that generates a per-launch token shared by the backend, Vite proxy, and Rust development state; do not bypass it with a direct `tauri dev` invocation. Native development currently requires fixed backend/Vite coordinates (`127.0.0.1:8765` and `127.0.0.1:5173`) and rejects conflicting listener overrides rather than silently mismatching Rust and Vite. The native path has not yet been compile- or hardware-validated.

Non-loopback hosting is opt-in and fails closed without a token of at least 32 characters and explicit host/origin allowlists (`ULTRON_ALLOWED_HOSTS` and `ULTRON_CORS_ORIGINS`). Non-loopback Vite additionally requires `ULTRON_DEV_HOST`, `ULTRON_VITE_ALLOWED_HOSTS`, `ULTRON_CORS_ORIGINS`, and a trimmed `ULTRON_API_TOKEN` of at least 32 characters. The full Vite cluster always refuses a non-loopback backend proxy target. Packaged CLI `--host`/`--port` values are validated before Uvicorn starts, using the same effective listener. API documentation routes are disabled unless `ULTRON_API_DOCS` is explicitly enabled.

## Windows build

On Windows, from the project root with the virtual environment's Python available through `scripts/python.mjs`:

```powershell
npm ci
npm ci --prefix frontend
py -m venv .venv
.venv/Scripts/python.exe -m pip install --upgrade "pip>=26.1.2,<27" "setuptools>=84.1,<85"
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt -r desktop-requirements-windows.txt
npm run lint
npm test
npm run audit:python
npm run build
npm run tauri:build -- --bundles msi,nsis
```

Pilot inspection and guarded input additionally require the supervised native Windows runtime. Windows desktop requirements include `uiautomation>=2.0.20,<3`, and the sidecar build bundles UIA and its COM backend. For an existing development venv, run `.venv/Scripts/python.exe -m pip install -r requirements-dev.txt -r desktop-requirements-windows.txt`. Pilot is disabled by default and requires typed Desktop approval, separate List/Inspect/Review actions, and digest-bound Strict or Autonomous execution approval. Installing the package enables neither the feature nor mouse/keyboard execution; the approved window must remain foreground.

The sidecar script builds and smoke-tests a self-contained Python executable before Tauri bundles it. Generated executables are intentionally not stored in Git. `.github/workflows/windows-desktop.yml` defines the Windows CI build and uploads unsigned MSI/NSIS artifacts, with bounded failure annotations and full diagnostic logs. PR #18 code commit `33c3de8` passed both remote Linux and Windows checks, including Rust compilation and MSI/NSIS packaging; the unsigned installer artifact uploaded successfully.

The CI packages have not been interactively installed or validated on Windows hardware. Installer signing, Microsoft SmartScreen behavior, microphone, tray, global shortcut, autostart, notifications, UI automation, and actual Windows sidecar startup still require validation on Windows.

## Data and credentials

Runtime data defaults to `data/` in development. Packaged launches receive per-user data/workspace paths from the Rust supervisor. Provider keys are encrypted with Fernet using `ULTRON_MASTER_KEY` or a local `data/.master.key`; the local-key fallback is not an enterprise secret manager. Packaged API tokens are generated per launch and held in webview memory rather than persisted by the frontend.

Public provider endpoints require HTTPS. Loopback model servers are allowed; private/LAN endpoints require a separate per-provider opt-in. Metadata, reserved, multicast, and transition-tunneled destinations are blocked. Provider completion/discovery, web search, and weather disable redirects and environment proxies and pin connections to validated DNS answers. Per-provider local-only policy additionally rejects every public/resolved address; absent policy preserves legacy behavior, while malformed present policy fails closed. Future network adapters must apply the same policy explicitly. Local routing, failover, and per-provider local-only choices are excluded from export/import. Provider usage clearing is separate from conversation/activity clearing and removes only `provider_telemetry` events.

Retention is off by default. Settings provides opt-in conversation/memory retention and typed-confirmation clears for bounded app data. Clear/reset cancels active runs only after confirmation and does not delete dedicated workspace files. Clearing providers rotates a file-backed local key after credential removal; an externally managed `ULTRON_MASTER_KEY` is never changed. Imports do not enable retention, provider failover, plan-first tool approval, or the automatic memory organizer, and do not restore providers, credentials, routing/local-only policy, active skills, tool traces, memory trust, feedback, curation history, graph edges, or pending plan authorization. Export schema v7 also carries exact-text suppression restrictions so a backup cannot silently re-enable forgotten saves; matching memory imports are skipped, while all other imported memories remain pending until exact review. Local Pilot action logs are neither exported nor restored by import. Only fresh non-traversable lexical candidates may be computed locally. Reminder/timer rows, including recurrence rules and acknowledgment revisions, remain local runtime data and are not included in the current JSON export/import format.

Network inventory is disabled by default and requires typed Desktop approval plus a separate capture button. Established connections are excluded unless their checkbox is selected for that capture. IP addresses, ports, PIDs, and process names returned by this feature are displayed as local observations; the inventory feature itself does not transmit them to a provider or remote service.

Do not upload `data/`, `.env`, `.master.key`, virtual environments, or runtime databases to a shared backup. The Drive archive script excludes them.

## References and licensing

Reference commits and licensing caveats are recorded in `THIRD_PARTY_NOTICES.md`; OpenUltron's Apache-2.0 license and NOTICE are preserved under `licenses/` for the adapted Pilot interaction patterns. A fresh static configuration follow-up inspected OpenUltron `655b514d8ec42af41abf13d066d8156e2bfff2e7` and AbuZar `1f16aa19e15e160fd434132c965aded489029a9d`; their configuration/scheduler findings and unsupported key names are compared in `docs/CONFIGURATION.md`. No reference application was executed or unresolved-license code/assets copied. Reference clones and reference media assets are not included in the source archive. In particular, AbuZar-Ansarii/Ultron's README claims MIT but no license file was found during inspection; do not assume that license is verified. Review attribution and asset licenses before distributing derived code or assets.
