# ULTRON ONE — Master implementation plan

**Purpose:** one consolidated gap analysis for the next complete implementation phase. This plan is based on the current root-level codebase, its 89-entry implementation catalog, the inspected OpenUltron and AbuZar-Ansarii/Ultron repositories, and the validation evidence recorded in `docs/VALIDATION.md`. `docs/FULL-FEATURE-INTEGRATION.md` is the broader target map for every discovered reference capability, including connectors, channels, engines, and developer-platform subsystems not yet represented in the implementation catalog. These are plans, not claims that upstream README capabilities work here.

## 1. Current baseline

The current application is a personal, local-first desktop agent with a React/Vite interface, FastAPI sidecar, SQLite persistence, Tauri 2 native shell source, a cancellable model/tool loop, demo mode, encrypted BYOK keys, OpenAI-compatible/Anthropic/Gemini adapters, Ollama compatibility, custom `/models` discovery, explicit-location weather, reminders/timers, local memory search and graph, user-selected TXT/Markdown/CSV/RST/JSON/PDF/DOCX/PPTX document chunk indexing, declarative reviewed skills, desktop telemetry, fixed-alias app launching, and JSON data export with safe merge import. Import currently skips credentials, provider activation, tool traces, and active-skill state.

Provider setup supports manual model IDs and discovered IDs with bounded capability normalization and explicit unknown/truncation states. Opt-in provider failover retries another saved provider only when the active provider fails before any tool executes; it is disabled by default and does not apply to manually chosen providers. The earlier W4 slice added user-ordered backups, server-enforced per-provider local-only policy, fail-closed routing recovery, diagnostic latency/policy attribution, bounded metadata-only usage aggregates with confirmed clearing, and read-only local model inventory. The current W8 slice adds a **partial** Pilot guarded-execution layer: typed opt-in, exact-window UIA metadata reads, sensitive-field redaction, expiring snapshots, complete-plan digest review, Strict per-action approval or typed Autonomous approval, fresh target/foreground validation, bounded SendInput, redacted durable logs, a watchdog, explicit Stop, and double-Esc/physical-mouse hooks during approved input. Real Windows UIA/COM, SendInput, hooks, interruption, multi-monitor/DPI, and native interactive behavior remain unverified.

At the current catalog snapshot: **89 capabilities — 11 ready, 25 partial, 53 planned.** “Ready” describes the narrow implementation in this repository, not parity with either upstream project. Linux tests and frontend builds do not establish Windows desktop readiness. The source-only native app has not yet been proven as a signed or installable Windows release.

## 2. Research findings from the reference projects

### OpenUltron

Its current README emphasizes hands-free voice, offline wake word/STT, spoken replies, instant local commands, weather/search/reminders, calendar/Gmail, memory, file and clipboard operations, screen vision, browser automation, Windows UIA Pilot, a floating orb/HUD, Voice ID, local Ollama fallback, and Telegram. The repository is substantially larger than that desktop feature list: it contains OpenJarvis-style CLI and agent/runtime packages, multiple inference engines and routing, skills/presets, connectors, channel adapters, workflow/scheduler, MCP and A2A components, evals/benchmarks, memory backends, deployment tooling, and a broad test tree. These are distinct subsystems—not safe to infer from README claims alone or port wholesale without dependency, maturity, security, and license review.

### AbuZar-Ansarii/Ultron

Its README presents 51 auto-discovered actions grouped around self-evolution, predictive/proactive monitoring, gesture/camera, graph memory, IoT, voice DSP, workspace presets/multi-monitor control, security/network inspection, desktop and browser automation, code assistance, swarms, phone bridges, files/clipboard, messaging, media, weather, reminders, and system utilities. The repository has matching action modules, a PyQt/HUD core, plugins, voice assets, and local SQLite memory. Those are upstream descriptions, not independent evidence that every tool works safely or cross-platform. The reference repo did not have a verified license file in the earlier review; do not copy its code or assets until counsel/maintainers confirm licensing.

### Integration principle

`docs/FULL-FEATURE-INTEGRATION.md` now maps the current catalog, all 54 AbuZar action/helper files, and OpenUltron's additional connectors, channels, engines, tools, and developer-platform subsystems into delivery waves. The source review found both reusable patterns and concrete reasons not to import modules unchanged, including shell construction, false-success returns, volatile timers/undo, broad OAuth scopes, an incomplete Gmail callback, hard-coded Pilot routing, and unbounded expression risks. README action counts and upstream checks must not be treated as completed integrations here.

Use upstream projects as capability and UX references. Continue the safer design already in this project: declarative skills instead of executing generated Python; allowlisted tools; provider choice visible to the user; no implicit cloud fallback; local-only processing for sensitive screen/audio/biometric data unless explicitly approved; and human confirmation before irreversible actions.

## 3. Consolidated backlog, ordered by prerequisites

### A. Release foundation and reliability — do first

1. **Make clean installs reproducible.** Validate `npm ci`, Python dependency installation, `npm test`, frontend build, and packaged runtime startup from a clean checkout on supported OSes. Repair environment selection so the documented development command reliably uses the project virtual environment.
2. **Prove native Windows packaging.** Build the Python sidecar and Tauri app in Windows CI; test launch, shutdown, restart, one-instance behavior, data directories, log locations, and upgrades. Produce unsigned test artifacts first; then document code signing, installer signing, and SmartScreen requirements.
3. **Test native OS behaviors on real Windows.** Tray, show/hide shortcut, autostart opt-in, notifications, main/HUD windows, window focus, restart recovery, and DPI/display behavior need real-machine tests. Mark each capability honestly until passed.
4. **Add browser-level end-to-end tests.** Cover onboarding/demo, provider creation/edit/delete/activation, model discovery/manual entry, chat/tool traces, cancellation, memory, reminders, evolution approval/rejection, export, and error states. Include accessibility/keyboard checks and responsive layouts.
5. **Harden runtime boundaries.** Threat-model loopback API authentication, CORS/origin allowlists, native sidecar token handling, websocket auth, URL/SSRF policy, secret redaction, file/workspace boundaries, database migration/backup, and local key custody. Test auth in packaged and browser modes.
6. **Add data lifecycle controls.** User-visible clear/reset, per-session delete/retention, portable backup/restore, schema migrations, and recovery from corrupt DB/key files. Imports must validate a versioned schema and never restore credentials or execute imported content.
7. **CI quality gates.** Linux tests/build; Windows package smoke tests; dependency and license inventory; secret scan; static checks; artifact size limits; release notes and reproducible versioning.

**Exit criteria:** a clean machine can install, start, use demo mode, configure a provider, persist data, and uninstall without orphaning secrets; CI produces a Windows artifact and reports its validation limits.

#### Current hardening increment — implemented locally, release validation still open

This branch adds an incremental A5/A6/A7 slice rather than declaring those roadmap items complete:

- Loopback-first Host/Origin guards, optional API documentation, token checks for HTTP and WebSocket, authentication before socket registration, non-loopback bind requirements, and removal of the spoofable browser-native header. Native development now has an explicit token-sharing launcher; packaged launches retain per-launch tokens.
- Per-provider private/LAN opt-in, public-HTTPS rules, blocked metadata/reserved/tunneled destinations, redirect/environment-proxy refusal, and DNS-pinned provider, discovery, search, and weather transports. Future adapters still need explicit onboarding to this policy.
- Schema-v2 migration scaffolding, memory last-used timestamps, opt-in session/memory retention, typed-confirmation scoped/full clears, active-writer cancellation after confirmation, dynamic-skill deactivation on full reset, and file-backed key rotation after credential removal. Workspace files and external master keys are not deleted or rotated.
- Retention/reset/provider-permission UI, bounded dependency-free search-result parsing, focused Ruff checks, Python/npm audits, and Linux/Windows CI gate definitions. The Windows workflow now installs test requirements before invoking pytest.
- Evidence at the PR #6 merge: 77 backend tests, frontend build, Ruff, compileall, and point-in-time Python/npm audits passed on Linux/Python 3.11. PR #6 and post-merge Windows runs then passed remote tests and packaged-sidecar smoke testing but failed the MSI/NSIS installer step. The remote annotations did not expose the bundler root cause. PR #7's Linux job `155508370560` passed on Python 3.12/Node 22; Windows job `155508371161` again passed tests and sidecar smoke, failed MSI/NSIS bundling, and uploaded diagnostic artifact `17271979472`. The sandbox artifact download still ended in EOF, so the root cause remains unknown rather than guessed. Rust compilation, Tauri launch, real external providers, interactive UI, installers, and Windows hardware behavior remain unverified. See `docs/VALIDATION.md`.

These changes do not satisfy the clean-machine/native exit criteria. Catalog counts change only with separate capability-level evidence.

#### Earlier full-feature slice — browser voice and complete target map

The user-selected target is all discovered capabilities from both references, delivered through the waves in `docs/FULL-FEATURE-INTEGRATION.md`. The first capability slice adds validated voice settings, editable interim/final transcripts, click and hold-to-talk modes, dictation language, browser voice/rate/pitch selection, stale-session protection, interruptible replies, permission/network error messages, and explicit vendor-processing disclosure. It does not record dictation audio or send transcripts automatically. The npm development/preview scripts no longer override Vite's loopback-only host, and root `npm test` now runs backend and frontend tests.

At the earlier W4 checkpoint, cumulative local evidence was **155 backend tests plus 24 frontend tests**, a TypeScript/Vite production build, Ruff, and compileall. Fresh W4 npm/Python audits also reported zero known vulnerabilities; these are point-in-time advisory/resolution checks, not Windows/runtime certification. Browser voice remains **partial**: no real microphone, browser-vendor recognition, speech output, interactive UI, or Windows hardware test has occurred. Native offline STT/TTS, wake word, and Voice ID remain planned.

The memory slice now uses atomic database schema v6. Provenance (`trusted`, `auto`/pending, and `untrusted`/quarantined), fail-closed demotion of every pre-v3 row, exact-content and SHA-256 document-revision review, and separate trusted-only recall are covered by migration failure, stale-content, same-count document-edit, and unknown-tier regressions. New manual, demo, agent, import, legacy, and document rows all start pending; local inspection remains available without updating model-use timestamps. Narrow heuristic risk flags can quarantine text but are not a complete injection defense.

Agentic memory behavior is real but review-gated: idempotent helpful/not-helpful feedback adjusts bounded ranking without changing trust; an opt-in post-run or on-demand local organizer creates persistent link, exact-deduplicate, forget, and narrow cue-conflict suggestions; and typed review bound to exact target content, trust, and feedback applies or dismisses them. Link approval promotes a lexical candidate to an approved relation, deduplicate/forget/conflict resolution quarantines rather than deletes, and pending suggestions are capped at 200. Conflict detection covers only simple opposing preference/frequency cues with shared-topic thresholds; it is not verified semantics. Model recall traverses only approved `related` edges between trusted rows, with a total-result cap and maximum depth two.

Exact-revision editing demotes old trust and clears old feedback/approved relations. Do-not-remember suppression quarantines every exact normalized non-document copy in bounded batches and blocks future exact saves even after row deletion or retention; explicit exact trust or allow-again reverses it, and explicit memory wipe/full reset clears it. Export schema v6 includes curation history and suppression restrictions for audit/portability, but import never restores trust, feedback, curation state, graph edges, local Pilot action logs, or the automatic-organizer opt-in. Matching suppressed memory imports are skipped; other imports remain pending and only fresh non-traversable lexical candidates may be computed. Memory trust and curation remain **partial** pending interactive/native review and real provider-egress validation. At that W3 checkpoint the catalog was **87 entries: 11 ready / 20 partial / 56 planned**, not a parity claim. PR #12 added partial `provider-observability` (88 entries); the W4 read-only inventory increment added partial `local-model-lifecycle` (89 entries).

#### Earlier W3 slice — persistent reminders and read-only local inventory

The working tree now keeps reminder rows `due` until explicit user acknowledgment instead of marking them delivered on broadcast. Transactional activity insertion, new-first 20-row retry batches, database-reopen recovery, scheduled/due edit/snooze/cancel routes, terminal delivered acknowledgment, future prefills for overdue edits, main-tray/Desktop controls, status-aware queued-revision ordering, notification deduplication, and a compact HUD due indicator are implemented with local tests. Native OS notifications, real process restart/sleep/wake behavior, DST transitions, repeat rules, per-reminder notification settings, and interactive UI remain open.

The `network-auditor` catalog row is now **partial**, not ready: a typed-approval, opt-in Desktop button reads bounded local psutil interface/listener tables and cumulative counters, with established connections separately opt-in. Changing connection scope or disabling the feature clears displayed results and invalidates in-flight captures. It performs no packets, DNS, subprocesses, reachability scans, configuration changes, active fallback, or security verdict and is not registered as an agent tool. Real OS/native behavior and interactive rendering remain unverified. These additions are local W3 evidence, not Windows-release certification.

### B. Provider and model independence — core product requirement

1. **Provider profiles and discovery.** Preserve BYOK custom endpoints and manual model entry. Improve endpoint/model discovery with capability metadata (context size, tool calling, vision, streaming, structured output) where safely available; graceful handling for nonstandard `/models` responses; per-provider test diagnostics; no API key in logs/events.
2. **Routing policies.** Make failover opt-in, inspectable, and configurable by user order. Add per-model routing profiles (quality/latency/local-only), per-request override, and clear provider/model attribution in every run. Never move data from local to cloud silently; local-only policy must be enforced server-side.
3. **Compatibility test matrix.** Mock and eventually test OpenAI, OpenRouter, Ollama, LM Studio, vLLM, Anthropic, and Gemini; stream/tool-call variations; malformed schemas; timeouts, rate limits, context errors, cancellation, retry/backoff, and safe error redaction.
4. **Model capabilities and UI.** Show unsupported features before sending (e.g. tools, vision, structured output); allow a model to be selected even if metadata is unknown, but disclose that uncertainty. Add controls for temperature/token limit only after provider semantics are normalized.
5. **Local model lifecycle.** Detect running Ollama/LM Studio-compatible endpoints and list installed models; optional pull/manage UI with disk-space and license warnings. No automatic download or cloud escalation.
6. **Credential security.** Add Windows DPAPI/macOS Keychain/Linux Secret Service backend with encrypted local-vault fallback; key rotation and migration; explicit forget/export behavior. The current local master-key file is convenient, not a hardened secret manager.
7. **Usage visibility.** Per-provider latency, tokens/cost if reported, error rate, and successful fallback records; user can clear telemetry. Do not infer cost where provider pricing is unavailable.

**Earlier W4 checkpoint evidence and remaining gap:** discovery normalization, arbitrary IDs, test diagnostics, ordered opt-in routing, local-only enforcement/reset, attribution, bounded usage metadata/clearing, and explicit read-only local model inventory have backend/API regressions and compiled React controls. Inventory supports user-selected Ollama installed/running metadata and LM Studio-compatible catalogs with unknown running state, DNS pinning, 1 MB response limits, and no saved-key retrieval or persistence. Local gates pass **155 backend + 24 frontend tests**, Ruff, compileall, launcher/YAML/diff checks, and a **1,855-module** TypeScript/Vite build. This is not complete W4: per-model quality/latency profiles and per-request overrides, persistent pre-send capability profiles, the full stream/tool/malformed/timeout/rate-limit/cancellation matrix, real-provider/runtime interoperability, Ollama/LM Studio pull/manage and disk/license workflows, and Windows DPAPI/macOS Keychain/Linux Secret Service backends with migration remain open. No automatic scan, model download, startup, deletion, or cloud escalation was added. The `provider-observability` and `local-model-lifecycle` rows are **partial**; interactive rendering and real provider/runtime measurements are unverified.

**Exit criteria:** any compatible custom endpoint can be used with an arbitrary model ID; supported catalog endpoints provide selectable IDs; user can see and govern where each prompt is sent.

**Current W8 Pilot guarded-execution increment — partial:** the Desktop UI follows OpenUltron's numbered-control/command-review interaction pattern without copying its streamed execution or hard-coded model routing. A supervised native Windows runtime with the Windows desktop `uiautomation` dependency and exact `ENABLE PILOT INSPECTION` approval can explicitly list up to 50 visible window titles, select by matching handle + title, and inspect at most 100 named elements from 500 visited controls. Optional text is separately opt-in and bounded; password/payment-like fields are hidden, and inspection returns no coordinates or screenshots. At most four random-ID snapshots remain in memory for 60 seconds and bind digest-reviewed plans to the inspected window. Plans are complete before review, capped at 12 actions and 500 typed characters, require a final `done`, redact typed text, mark risky controls/shortcuts, and block sensitive fields and likely secret/card input. Strict requires complete-plan preparation plus a digest-bound approval for every action; Autonomous requires exact `ENABLE AUTONOMOUS PILOT` acceptance of the window, plan, and risks. The Windows adapter freshly validates exact targets and foreground, uses bounded SendInput, revalidates after a focusing click before typing, and reports partial/uncertain input. Schema v6 adds a 5,000-row redacted local action log with 100-row pages and lifecycle clearing; export uses v6 but excludes the log from export/import. Explicit Stop persists opt-out and prevents further actions but cannot undo in-flight input; re-enable is refused during retirement, and hook faults require restart. Double-Esc/physical-mouse hooks and the 300-second watchdog are implemented but not physically validated. Local evidence is **200 backend + 32 frontend tests**, Ruff, compileall, launcher/YAML/diff checks, and a **1,856-module** TypeScript/Vite build. The `pilot`, `pilot-confirmation`, and `pilot-emergency-stop` rows remain **partial**. Tests use fake UIA/driver/port objects plus eight jsdom panel regressions, including active-run recovery; no real window was read, no physical input/hook occurred, and real Windows UIA/COM, SendInput, multi-monitor/DPI, native rendering, interruption, and packaging remain unverified.

### C. Agent quality, planning, and safe evolution

1. **Run/task lifecycle.** Persist run state, cancellation, timeout, tool approvals, retry history, and provider attribution consistently across restart. Prevent duplicate concurrent writes for a session and test cancellation during network waits and tools.
2. **Inspectable plans.** Add optional plan/execute/verify mode: show proposed steps, tools, risks, and expected side effects; allow user to approve/edit/deny; report completed vs skipped steps. Do not claim an action completed without tool evidence.
3. **Tool policy/approvals.** Central policy registry with read/write/network/device risk levels, scopes, per-tool opt-in, and a uniform confirmation UX. Require stronger gating for send/delete/install/purchase/system-change actions.
4. **Skills and macros.** Version declarative skills, validate schema and tool allowlists, preview a dry run, capture test cases, explain changes, rollback versions, and provide audit history. Keep arbitrary generated Python disabled unless a separately sandboxed, reviewed plugin system exists.
5. **Parallel subagents.** Add only after run isolation and resource controls: bounded concurrency, per-agent scopes/budgets/timeouts, shared cancellation, isolated context, provenance/citations, and parent review. No recursive unbounded swarm.
6. **Developer agent.** Start read-only: repository map, search, explain, test-plan suggestions. Later add patch proposal in a temporary worktree, diff review, test execution in a sandbox, and explicit apply/commit approval. No general shell access from normal chat.
7. **Evaluations.** Golden tasks for tool choice, memory, refusal, prompt injection, provider compatibility, latency, and task completion; regression harness with deterministic mock providers and documented model-specific variability.

### D. Memory and knowledge ingestion

1. **Memory correctness and controls.** Add revision history/undo, semantic rather than exact-text forgetting, and measured conflict precision/recall. The current build supports exact-revision editing, persistent exact-text do-not-remember suppression, inspection/deletion, source/provenance and usage dates, retention controls, explicit versus inferred pending writes, feedback, and review-gated dedupe/forget/conflict suggestions.
2. **Search quality.** Add hybrid lexical + embeddings retrieval behind user-selectable local/remote embedding providers; local-only default for private data; chunking, ranking, citations, and measured retrieval evals.
3. **Knowledge graph.** Extend the current schema-v6 candidate/approved/conflict edges and bounded two-hop trusted retrieval with recency handling, measured conflict/retrieval evals, and richer source-linked relations. Do not imply “infinite” memory; disclose limits and allow full wipe.
4. **Documents/workspace RAG.** User-selected files/folders only, visible indexing scope, supported formats, progress/cancel/delete, path traversal/symlink protections, prompt-injection treatment, and references back to source pages/lines. No background whole-disk scanning.
5. **Encrypted memory option.** At-rest DB encryption or field-level encryption with key lifecycle/recovery documentation; backups remain user-controlled.

### E. Voice and multimodal interface

1. **Browser voice.** Improve current optional browser speech replies and dictation with mic selection, permission state, transcript preview/edit, push-to-talk, interruption, and robust unavailable-browser fallback.
2. **Native offline STT/TTS.** Select maintainable models with platform support and licenses; package/download separately; benchmark CPU/GPU, memory, latency; explicit opt-in and visible microphone/listening status.
3. **Wake word.** Local detector, sensitivity/threshold, custom wake word only if model/licensing permits, false-activation controls, mic mute, single active listener, and no audio retention by default.
4. **Voice identity.** Defer until privacy/legal review, informed enrollment/deletion, liveness/spoof considerations, secure template storage, opt-out fallback, and measurable false accept/reject testing. Never make biometrics the only access control.
5. **TTS voices/audio effects.** User-selectable voices and local DSP with clear rights/attribution; do not clone a named performer/character without permission. Effects must be optional and not distort safety confirmations.
6. **Vision/screen context.** Explicit capture button and clear indicator; local model default; selected-window/region scope; never capture password/secure fields; redact screenshots; no image upload without per-use consent. Add model vision capability check.
7. **HUD states.** Wire actual agent lifecycle to idle/listening/thinking/tool/approval/error/speaking states; reduce motion/accessibility options; keep animation decorative and never claim sentience.

### F. Desktop controls and Pilot automation

1. **Safe workstation basics.** Expand fixed alias open-app mapping with platform-aware configuration, allowlist editing, robust executable resolution, and confirmation for unknown apps. Validate system telemetry and timer notifications on Windows.
2. **Window/workspace presets.** Coding/research/focus/media presets as declarative user-editable actions with preview/undo; not opaque “mood” automation. Each action must state affected applications/settings.
3. **Pilot MVP (Windows first).** A partial guarded slice now provides typed opt-in, exact-window UI Automation metadata inspection, bounded/redacted snapshots, complete-plan digest review, Strict per-action or typed Autonomous approval, fresh foreground/target validation, bounded SendInput, a redacted durable action log, watchdog timeout, explicit Stop, and global double-Esc/manual-mouse hooks during approved input. Keep it partial until real Windows interoperability, physical interruption, hook cleanup/faults, foreground races, multi-monitor/DPI coordinates, native UI recovery, and packaging pass interactive validation. Stop cannot undo input already sent. Do not use screenshots unless the user approves; never target password/payment fields.
4. **Browser automation.** Dedicated isolated browser profile or user-authorized existing session; domain allowlist, prompt-injection isolation, safe download policy, no credential extraction, no posting/purchase/submission without explicit final approval, and stop/undo where possible.
5. **Undo/history.** Transaction-like reversible actions, preview, exact affected resources, rollback test; destructive operations get reversible trash rather than permanent deletion.
6. **Cross-platform support.** Separate Windows UIA/macOS Accessibility/Linux AT-SPI drivers with permission disclosures; do not label “cross-platform” until each has tests.

### G. Integrations and communication

1. **Calendar and email.** Google OAuth with least scopes, local token store, connect/revoke status, read/search and draft first; creating events and sending messages require explicit confirmation. Add Microsoft/Apple only as separate tested connectors.
2. **Messaging channels.** Telegram first as a user-owned bot, pairing/auth, allowlisted chat IDs, rate limits, privacy scopes, revocation, and no file/voice retention by default. Add other channels only with supported official APIs and terms review.
3. **Phone/Android bridge.** Secure pairing, explicit capability scopes, short-lived tokens, revoke device, signed requests, no implicit camera/clipboard sharing.
4. **Home Assistant/IoT.** User-configured endpoint with SSRF-safe validation, scoped token, allowlisted entities/scenes, state preview, confirmation, audit and emergency disable.
5. **Connector framework.** A consistent OAuth/API credential store, sync scheduler, incremental cursors, source deletion propagation, backoff, test harness, and clear data retention. Integrations are individually opt-in.

### H. Web, files, and workstation intelligence

1. **Grounded web search.** Keep current search tool, improve citations, freshness, query disclosure, domain filtering, and robust source untrusted-data handling. No autonomous purchase or form submission.
2. **Document processing.** PDF/DOCX/PPTX/text parsing through isolated libraries; size/type limits, safe archive handling, no macros/embedded execution, citations and user-visible extracted content.
3. **Files and clipboard.** Start with selected workspace; path sandbox; preview every write/move/delete; recoverable trash/undo; clipboard read only on explicit request; no secrets/password harvesting.
4. **Timers/reminders.** The persistent scheduler now has edit/snooze/cancel, explicit due acknowledgment, bounded retries, and database-reopen recovery. It still needs native notification delivery validation, real restart/sleep/wake and timezone/DST tests, repeat rules, per-reminder notification controls, and interactive UI coverage.
5. **System monitoring/proactive behavior.** Opt-in sensors, visible data inventory, local rules, quiet hours, configurable thresholds; no camera/audio/process monitoring by default; suggestions never change settings automatically.
6. **Network security tools.** A read-only local interface/listener inventory is implemented as a partial, explicitly opt-in feature with no active checks or security verdict. Owner-authorized discovery, active audit/scanning, scoped targets, rate limiting, and threat/legal review remain unimplemented; do not expose offensive scanning or persistence.

### I. Extensibility and platform ecosystem

1. **Plugin contract.** Versioned declarative manifests, explicit permissions, signature/trust status, sandboxed worker, resource/time limits, per-plugin disable/revoke, compatibility tests. Do not hot-load arbitrary Python into the desktop process.
2. **MCP/A2A.** Research protocol compatibility and implement behind per-server/per-agent trust, capability allowlists, user-visible data egress, approval on effects, authentication storage and audit. Network servers are untrusted.
3. **CLI/headless runtime.** Optional local command interface and daemon lifecycle for diagnostics/import/export/serve; share the same auth, policy, and provider code; never expose an unauthenticated network listener by default.
4. **Updates and release channel.** Signed artifacts, update manifest verification, user approval, rollback, staged rollout; updates off until signing and recovery are in place.

## 4. Security, privacy, and product constraints (apply to every feature)

- Keep the desktop runtime loopback-only by default and authenticate all HTTP/WebSocket calls; verify host/origin and DNS-rebinding defenses.
- Label local vs cloud processing at configuration and at the moment data is sent. No silent cloud failover, background capture, or whole-device indexing.
- Treat model output, tools, web pages, documents, memories, and connector content as untrusted data—not instructions.
- Redact API keys and sensitive values from errors, logs, telemetry, exports, screenshots, and crash reports.
- Introduce a documented threat model and privacy/data-flow map before voice identity, screen capture, remote channels, filesystem writes, or system control.
- Use least privilege, exact scope, user approval, event audit, cancellation, timeout, and recovery for side-effecting actions.
- Respect upstream license/attribution. OpenUltron includes Apache 2.0 indicators, but review its current LICENSE/NOTICE and each asset/dependency. AbuZar-Ansarii/Ultron did not have a verified license in the prior inspection; no copying until resolved.

## 5. Suggested full release sequence

1. **Reliability release:** install/build/Windows CI, auth/privacy hardening, data lifecycle, E2E suite, native behavior verification.
2. **BYOK & model release:** provider capability discovery, transparent model profiles, opt-in policies/failover, local model lifecycle, secure credential store.
3. **Agent release:** plans/approvals, safe declarative skill versions, tool audit/cancel, bounded subagents, evaluations.
4. **Knowledge release:** hybrid local memory, selected-document RAG, graph provenance, backup/restore.
5. **Voice/HUD release:** browser voice polish, offline STT/TTS, wake word, accessibility and privacy UX.
6. **Desktop Pilot release:** Windows UIA MVP with emergency stop and approval gates; browser automation under domain scope.
7. **Integrations release:** Google services, Telegram, Home Assistant, phone pairing; each separately consented and tested.
8. **Ecosystem release:** plugin sandbox, MCP/A2A, CLI, signed updates, cross-platform automation.

Do not bundle all reference features into one unreviewed code drop. Each release should ship a complete usable layer with tests, documentation, capability catalog status updates, and explicit limitations. Avoid tiny PRs that only shuffle catalog labels; group implementation, UI, tests, docs, and safety policy for each coherent milestone.
