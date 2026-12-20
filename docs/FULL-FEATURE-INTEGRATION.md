# Full reference-feature integration target

**Target:** every user-facing capability and developer-platform subsystem found in the inspected OpenUltron and AbuZar-Ansarii/Ultron trees, implemented incrementally in ULTRON ONE. This is a target map, not a parity claim. The implementation-status source of truth remains `backend/desktop/catalog.py`; executed evidence remains in `docs/VALIDATION.md`.

**Inspected references (2026-12-18):**

- OpenUltron `997ff412572217bbee62c4a698f50a8ea821abe8` (`main`, 2026-12-17). Apache-2.0 metadata and LICENSE/NOTICE are present. The package classifies itself as **Alpha**. The inspected commit had 11 successful GitHub checks, including Windows/Python and security jobs.
- AbuZar-Ansarii/Ultron `1f16aa19e15e160fd434132c965aded489029a9d` (`main`, 2026-10-24). Its README claims MIT, but no license file was present and GitHub reported no detected license. Treat reuse/attribution as unresolved until verified.

The assessment used source inventories, targeted implementation reading, static AST parsing, dependency/workflow inspection, and GitHub check metadata. Reference applications and their risky actions were **not executed**. OpenUltron contains about 1,483 Python files and 688 test files; AbuZar/Ultron contains 86 Python files and no test suite or CI checks. AbuZar/Ultron has **54 action files: 51 `TOOL` declarations plus `background_monitor`, `proactive`, and `system_monitor` helpers**. All 54 action files parsed successfully; parsing is not a runtime or safety certification.

## Non-negotiable implementation rules

1. Preserve user-selected providers/models, BYOK, custom compatible endpoints, and visible provider/model attribution. Never introduce a hard-coded cloud brain or silent local-to-cloud failover.
2. Risky actions are disabled and opt-in. Approval must come from the authenticated UI, be single-use, expire, bind to the exact action/arguments, and be audited. A model-supplied `confirmed=yes` is not approval.
3. Screen, camera, microphone, clipboard, biometric, private-file, and connector data require explicit scope and visible state. Local processing is the default for sensitive capture; every egress must be disclosed.
4. No arbitrary generated Python hot-loading in the desktop process. Use declarative skills, allowlisted tools, versioning, review, and sandboxed workers. Shell/REPL/code-interpreter capabilities, if enabled, belong in a separate resource-limited sandbox with explicit approval.
5. No false success. A tool reports success only after the OS/provider confirms the requested effect. Unsupported platforms and unavailable devices return an honest error.
6. Windows is the first validation target. Cross-platform names do not establish cross-platform support; each OS driver needs its own tests. No signed-installer, hardware, microphone, tray, notification, or Pilot claim without evidence.
7. Each delivered slice includes implementation, API/UI where applicable, tests, documentation, and an evidence-based catalog update. Adding a roadmap row or changing a label alone is not delivery.

## What is usable from the references

| Reference capability | Useful part | What not to copy unchanged | Target |
|---|---|---|---|
| OpenUltron speech backends | Lazy backend discovery, health/errors, backend-specific voice IDs, Windows temp-file handling, route tests | Automatic fallback to another provider without consent; unbounded audio upload | W1/W6: browser controls now; explicit native STT/TTS adapters later |
| AbuZar audio-device picker | Enumerate input/output devices, resolve at open time, test the actual transport | Silent fallback to system default when a saved device disappears; unconsented input probes; name-only ambiguous identities | W6: stable device identity, explicit missing-device error, user-approved test |
| AbuZar wake word/STT/TTS | Optional imports, bounded audio queue, local model adapters, sentence chunking | Runtime pip installs/downloads without a clear approval boundary; unverified offline claims | W6: separate opt-in models, visible listening state, measured latency |
| OpenUltron memory service/store | Provenance tiers, hostile-fact quarantine, recall filtering, cross-process write tests | Legacy empty trust being recallable; regex scanning treated as complete prompt-injection defense | W2: schema-versioned provenance, quarantine UI, fail-closed recall and tests |
| OpenUltron hybrid retrieval | BM25/vector rank fusion, metadata filters, source/thread context | Brute-force vector assumptions without corpus limits or retrieval evals | W2: optional user-selected embeddings, bounded corpus, citations and evals |
| OpenUltron sensitive-file policy | Case-insensitive credential names, symlink-chain checks, Windows alias handling | Filename blocking as a substitute for workspace confinement | W2/W7: combine with resolved-path sandbox and explicit user selection |
| OpenUltron approval store/routes | Persistent pending actions, expiry, permission tiers | Routes/store without atomic state transitions or proof of authenticated UI approval; broad “remember approval” for risky actions | W5: single-use exact-action approval journal |
| AbuZar `core/confirm.py` | Interface-issued confirmation callable and fail-closed headless behavior | One global volatile slot, limited action coverage, no durable exact-action audit | W5: redesign rather than import |
| AbuZar `core/undo.py` | Bounded history and action-specific inverse operations | Act-first policy for risky work, volatile closures, dropping failed undo entries | W5/W7: persistent resource journal, preview, recoverable trash |
| OpenUltron scheduler/workflows | Persistent once/interval/cron tasks, DAGs, run logs, safe-condition concept | Duplicate execution risk, unbounded expressions/parallelism, automatic prompt execution without policy | W3/W5: atomic claiming, DST tests, bounded declarative workflows |
| OpenUltron connectors/OAuth | Incremental sync, refresh-on-401, revocation, connector tests | Combined broad Google scopes; Gmail callback saving a code as a token; plaintext token files | W9: per-connector least scopes, PKCE/state, encrypted tokens, draft-first effects |
| OpenUltron Pilot | UIA element names, double-Esc/mouse stop, idle timeout, untrusted screen text | Hard-coded NVIDIA model, streamed actions before a complete plan, implicit provider fallback | W8: selected provider, dry-run plan, per-step gates, global stop |
| AbuZar local system/network inventory | psutil metrics and listening-socket classification | Active scans by default, unreliable fallback parsing, “infrastructure secure” conclusions from uptime | W3: explicit read-only local inventory; separate owner-authorized active checks |
| AbuZar workspace presets | Declarative apps/URLs/settings and aliases | Shell command construction, automatic power/lighting changes, opaque mood automation | W8: editable preview with exact effects and undo |
| AbuZar procedural audio/DSP | Optional local synthesized UI sounds and voice effects | Path-like custom sound names, success before playback, effects on safety confirmations | W6: allowlisted assets, bounded synthesis, verified playback, safety audio unaffected |
| OpenUltron framework | Presets, skills, evals, traces, MCP/A2A, sandboxes, CLI, learning research | Wholesale dependency/code drop or autonomous self-modification | W5/W10: narrow contracts with deterministic tests and explicit trust |

### Clear non-reuse findings

- AbuZar `open_app`, `workspace_matrix`, `war_room`, `macro_protocol`, and parts of `computer_settings`/`dev_agent` construct shell commands; `open_app` accepts arbitrary input with `shell=True`.
- AbuZar `media_controller` can return “Volume set” after an exception or on a platform where no action occurred. `quick_timer` uses a daemon thread and disappears on restart. Our fixed-alias launcher and persistent reminder store are safer bases.
- AbuZar `core/llm_client.py` can auto-start Ollama, hide model-check errors, and has text paths that do not consistently honor the selected provider. Our provider adapters remain authoritative.
- OpenUltron Pilot contains a hard-coded NVIDIA default and executes model lines as they stream. OpenUltron Gmail has an explicitly incomplete callback, and its shared Google scopes exceed our least-privilege requirement.
- OpenUltron’s AST expression interpreter is a useful allowlist pattern but still needs expression-depth, exponent, collection-size, output, and time limits. It is not automatically safe for untrusted workflow expressions.

## Delivery waves and complete current-catalog mapping

Every current catalog ID is assigned below. “Current” status is intentionally not repeated here because it changes only with implementation evidence.

| Wave | Current catalog IDs | Required outcome |
|---|---|---|
| **W0 — Release foundation** | `floating-orb`, `global-shortcut`, `autostart`, `auto-update` (native portions) | Reproducible clean install; diagnostic Windows CI; signed/install/test/uninstall plan; no native claim without artifacts and real-machine smoke tests |
| **W1 — Browser voice** | `browser-voice` | Editable dictation, click/hold modes, language/voice/rate/pitch settings, interruption, unavailable-browser fallbacks, privacy disclosure, real browser/microphone validation |
| **W2 — Memory and data trust** | `cerebro-memory`, `memory-trust`, `workspace-recall`, `data-export` | Provenance/quarantine, exact review, edit/dedupe, hybrid retrieval evals, sensitive-file policy, encrypted-memory option, versioned backup/recovery |
| **W3 — Read-only workstation and scheduling** | `system-monitor`, `network-auditor`, `proactive-monitor`, `quick-timer`, `reminder` | Explicit local metrics/listener inventory, user-created watches, persistent edit/snooze/repeat, atomic due claiming, DST/restart tests, validated native notifications |
| **W4 — Provider/model independence** | `byok`, `provider-adapters`, `openai-compatible`, `ollama`, `local-model-lifecycle`, `model-failover`, `provider-observability` | Capability metadata, diagnostics, arbitrary model IDs, local model lifecycle, OS credential stores, usage visibility, ordered opt-in routing with server-enforced local-only policy |
| **W5 — Agent, approvals, skills, and development** | `agent-loop`, `agent-approvals`, `sessions`, `local-demo`, `self-evolution`, `macro-protocol`, `dev-agent`, `code-helper`, `git-sentinel`, `drone-swarm`, `undo` | Restart-safe runs, inspectable plans, exact-action approvals, versioned declarative skills/macros, read-only developer agent first, bounded subagents, persistent undo, deterministic evals |
| **W6 — Native voice, audio, and HUD** | `reactive-hud`, `humanoid-mode`, `hud-workspace-modes`, `offline-wake-word`, `offline-stt`, `neural-tts`, `voice-id`, `voice-matrix`, `audio-matrix`, `video-player`, `youtube-video` | Explicit device/model selection, single listener, local STT/TTS/wake word, measured performance, consented Voice ID with non-biometric fallback, optional DSP/SFX, accessible reactive orb/avatar and user-selected playback |
| **W7 — Files, documents, and grounded web** | `file-controller`, `file-processor`, `clipboard-control`, `purge-protocol`, `web-search`, `bounty-hunter`, `flight-finder`, `weather-report`, `cloud-watchtower` | Selected-path sandbox, preview/trash/undo, explicit clipboard access, bounded parsers/citations, source freshness/filtering, explicit watches and SSRF-safe bounded health checks |
| **W8 — Desktop, capture, browser, and Pilot** | `pilot`, `ghost-pilot`, `computer-control`, `pilot-emergency-stop`, `pilot-confirmation`, `screen-vision`, `screen-mind-read`, `optical-hud`, `gesture-control`, `chronos`, `process-manager`, `system-utility`, `system-command`, `computer-settings`, `open-app`, `media-controller`, `war-room`, `desktop-control`, `workspace-matrix`, `browser-control`, `web-autopilot`, `meeting-scribe`, `sentry-protocol`, `biometric-sentinel`, `network-scanner`, `airspace-sentinel`, `game-updater` | Opt-in drivers with visible state, exact-scope plans, dry run, approval, audit, emergency stop and undo; local/redacted capture by default; isolated browser profile; owner-authorized network targets; no general shell in normal chat |
| **W9 — Accounts, communication, and devices** | `morning-brief`, `google-calendar`, `gmail`, `telegram`, `send-message`, `phone-link`, `omni-telepathy`, `android-bridge`, `iot-overlord` | Individually connected least-scope connectors, encrypted revocable tokens, pairing/allowlists, read/draft first, confirmed effects, sync/deletion/retention controls |
| **W10 — Extensibility and developer platform** | `plugin-loader` | Versioned signed manifests, sandbox workers, resource limits, MCP/A2A trust, CLI/daemon, workflows/presets/evals/learning, signed updates; Pearl mining only as a separate explicit high-resource/high-risk opt-in |

## AbuZar/Ultron: complete action-file disposition

All 54 action files are accounted for. “Clean-room” means use the capability as a specification and implement against our policy/runtime rather than importing the module.

| Source file(s) | Wave | Implementation disposition |
|---|---|---|
| `self_evolution.py` | W5 | Clean-room declarative, reviewed, versioned skills; no arbitrary Python synthesis/hot-load |
| `chronos_predictive.py`, `background_monitor.py`, `proactive.py` | W3/W8 | Opt-in local signals and suggestions; no automatic power-plan, memory-cleaning, or setting changes |
| `gesture_control.py` | W8 | Explicit camera session, local processing, visible indicator, non-camera fallback |
| `cerebro_memory.py`, `workspace_recall.py` | W2 | Local provenance/quarantine, exact editing/suppression, candidate/approved/conflict edges, and bounded two-hop trusted recall now have a clean-room slice; citations, broader conflict semantics, semantic embeddings, and measured evals remain |
| `iot_overlord.py` | W9 | User endpoint/token, allowlisted entities/scenes, preview and confirmation |
| `voice_matrix.py`, `audio_matrix.py` | W6 | Optional bounded local DSP/SFX with allowlisted assets and verified output |
| `workspace_matrix.py`, `war_room.py`, `desktop.py` | W8 | Declarative editable presets, exact-effect preview, approval and persistent undo |
| `macro_protocol.py` | W5 | Approved allowlisted skill composition; no shell macros |
| `network_auditor.py` | W3 | Start with explicit read-only local listeners/metrics; separate consented DNS/TLS checks with bounded I/O |
| `network_scanner.py`, `airspace_sentinel.py` | W8 | Owner-authorized narrow targets, rate limits, local reports; no exploit/persistence or default LAN/RF scan |
| `sentry_protocol.py`, `biometric_sentinel.py` | W8 | Privacy/liveness review, informed enrollment/deletion, secure templates, visible recording and non-biometric fallback |
| `ghost_pilot.py`, `computer_control.py` | W8 | UIA/input driver behind plan approval, credential-field blocks, watchdog and physical stop; no stealth mode |
| `computer_settings.py`, `system_utility.py`, `system_command.py`, `process_manager.py` | W8 | Exact resource/action approval and verified results; shell only in a separate sandboxed advanced module |
| `git_sentinel.py`, `dev_agent.py`, `code_helper.py` | W5 | Repository read/search/explain first; patch/test/apply/commit each require explicit review |
| `cloud_watchtower.py` | W7/W9 | User-selected endpoints, SSRF policy, response limits, honest health evidence without security claims |
| `web_autopilot.py`, `browser_control.py` | W8 | Isolated profile, domain scope, untrusted-content isolation, download policy and final-effect approval |
| `bounty_hunter.py`, `flight_finder.py` | W7/W9 | Explicit sources/watches and citations; research/draft only until separate purchase approval |
| `drone_swarm.py` | W5 | Bounded concurrency, isolated context, budgets/timeouts, shared cancellation and parent review |
| `screen_processor.py`, `optical_hud.py` | W8 | Explicit window/region capture, local default, redaction and per-use upload consent |
| `omni_telepathy.py`, `android_bridge.py` | W9 | Secure pairing, short-lived scoped tokens, revocation and per-capability consent |
| `media_controller.py` | W8 | Native media/audio APIs with actual result verification; no simulated success |
| `video_player.py`, `youtube_video.py` | W6/W7 | User-selected local/direct playback, codec/error reporting and source-terms handling |
| `meeting_scribe.py` | W6/W8 | Explicitly started recording, visible indicator, local transcription, retention/deletion controls |
| `send_message.py` | W9 | Official scoped APIs, recipient/content preview and separate send approval |
| `weather_report.py` | W7 | Preserve explicit-location Open-Meteo behavior; add tested forecast options/citations |
| `game_updater.py` | W8/W9 | User-selected client and patch-note monitoring; no automatic download/install |
| `open_app.py` | W8 | Expand the existing fixed-alias allowlist and executable resolution; never arbitrary shell input |
| `file_controller.py`, `file_processor.py`, `clipboard_control.py`, `purge_protocol.py` | W7 | Selected scope, bounded parsing, sensitive-data protection, preview, recoverable trash and undo |
| `reminder.py`, `quick_timer.py` | W3 | Extend persistent store with edit/snooze/repeat, restart/DST recovery and validated native delivery |
| `system_monitor.py` | W3 | Read-only metrics and user thresholds; suggestions never execute automatically |
| `web_search.py` | W7 | Bounded multi-mode search with citations/freshness and untrusted-result handling |

## AbuZar/Ultron: core and support subsystems

| Source area | Wave | Target |
|---|---|---|
| `core/action_loader.py`, `core/plugin_loader.py`, `plugins/` | W10 | Signed/versioned manifests, explicit permissions, compatibility tests, sandbox and revocation |
| `core/audio_devices.py` | W6 | Stable input/output identity, honest unavailable-device errors and consented transport tests |
| `core/stt.py`, `core/tts.py`, `core/wake_word.py`, `core/echo.py` | W6 | Optional local adapters, bounded queues, single listener, explicit model download and measurable offline behavior |
| `core/confirm.py`, `core/undo.py` | W5/W7 | Authenticated exact-action approvals and persistent reversible-action journal |
| `core/llm_client.py`, `core/gemini.py` | W4 | Retain our provider-independent adapters; add compatibility tests rather than provider-specific fallback logic |
| `core/avatar*.py`, `core/ultron_avatar.py`, `core/task_animator.py`, `core/viseme.py`, `ui.py` | W6 | Optional original/cosmetic HUD and lip-sync states with reduced-motion support; no sentience claim |
| `core/hotkey.py`, `core/installer.py`, `main.py` | W0/W6 | Validated native shortcut/lifecycle/install behavior and recovery |
| `core/telegram_bot.py`, `dashboard/` | W9 | Authenticated pairing and loopback-first companion access; no exposed unauthenticated dashboard |
| `memory/config_manager.py`, `memory/cerebro_graph.py` | W2 | Validated settings, optional encryption, provenance, export and deletion |

## OpenUltron: additional capability coverage

These capabilities are not all represented by distinct rows in the current 90-entry implementation catalog. They are target scope and must be added to the implementation catalog only with their actual slice.

| Area | Capabilities included in the target | Wave |
|---|---|---|
| Browser/desktop experience | WebGL2 neural orb states, classic sphere option, humanoid look, full-screen HUD, floating orb/tray, one-listener arbitration, instant local commands, local name substitution, secret scrubbing, custom wake-word support only if implemented and validated here | W0/W2/W6/W8 |
| Google/account connectors | Google Calendar, Gmail, Google Drive, Contacts, Tasks; per-product least scopes rather than one broad consent | W9 |
| Other knowledge connectors | Dropbox, Notion, Obsidian, Slack connector, News RSS, Hacker News, GitHub Notifications, Granola, Outlook, IMAP/Gmail-IMAP, WhatsApp connector | W9 |
| Apple connectors | Apple Calendar, Contacts, Health, Music, Notes, iMessage | W9; each macOS permission/driver tested separately |
| Media/fitness connectors | Spotify, Strava, Oura, Apple Health/Music | W9 |
| Connector platform | OAuth/PKCE/state, encrypted token store, refresh/revoke, attachments, chunking, embeddings, incremental cursors, deletion propagation, sync scheduler, retrieval and bounded hybrid search | W2/W9 |
| Chat/channel adapters | BlueBubbles, Discord, Email, Feishu, Gmail, Google Chat, iMessage, IRC, LINE, Mastodon, Matrix, Mattermost, Messenger, Nostr, Reddit, Rocket.Chat, Sendblue, Signal, Slack, Teams, Telegram, Twilio SMS, Twitch, Twitter/X, Viber, webchat, webhook, WhatsApp/Baileys, XMPP, Zulip | W9; each is independently opt-in, authenticated, scoped, rate-limited and tested |
| Inference engines | Existing OpenAI-compatible/cloud/Ollama plus LiteLLM, MLX, vLLM, NVIDIA NIM, Nexa, Gemma.cpp, Apple Foundation Models, multi-engine routing and model catalog/capability metadata | W4; platform-specific engines remain optional and honestly labeled |
| Agent patterns | Simple/ReAct/native loops, deep research, proactive/monitor operatives, morning digest, hybrid conductor/advisors/minions/skill and tool orchestras, channel agents, OpenHands/OpenCode/Claude Code integrations | W5/W9; external coding agents run only with explicit scope and sandbox/approval |
| Presets and operations | Chat-simple, code-assistant, deep-research, morning-digest variants, scheduled-monitor, full-system-access preset only behind the same gates, recipes, operators, correspondent/inbox/news/repo/sentinel/Twitter recipes | W5/W8/W9 |
| Skills | Backup, calendar prep, lint, test generation, document comparison, daily digest, data analysis, dependency audit, email draft, file dedupe/organization, knowledge extraction, meeting notes, PDF summary, search/index, security scan, todo extraction, topic research, translation and web summary | W5/W7/W9 as declarative reviewed skills |
| Tool platform | File read/write, apply-patch, Git, browser/accessibility tree, audio/image/PDF, HTTP request, knowledge search/SQL, storage/retrieval, memory/profile/skill management, digest/channel/LLM tools, calculator/weather/search | W2/W5/W7/W8 with per-tool policy |
| Advanced execution | Code interpreter, Docker shell/code execution, REPL, shell execution, WASM and Docker sandboxes | W10 only; disabled by default, resource-limited, isolated and explicitly approved; never normal-chat arbitrary shell |
| Scheduling/workflows | Once/interval/cron scheduler, persistent store, DAG engine, conditions/transforms/loops, loop guards, digest schedules and atomic run history | W3/W5 |
| Memory backends | Local facts, extraction/provenance, BM25, FAISS, Colbert, PDF memory, hybrid retrieval and context budgeting | W2; embedding provider and egress explicitly selected |
| MCP/A2A | Clients, servers, transports, loaders, protocol models, tool adapters and per-server/agent trust | W10 |
| CLI/daemon | Terminal chat/ask/init/doctor, memory/scheduler/workflow/digest commands, GUI/serve lifecycle and shared authentication/policy | W10 |
| Evals/traces/analytics | Datasets, scorers, backends, comparisons, benchmarks, tracing, token/latency/energy/cost reporting where actually measured | W4/W10 |
| Learning/research | Heuristic/learned routing, reward/complexity models, ACE/DSPy/GEPA/skill optimization, SFT/LoRA/GRPO, spec search and multi-session orchestration | W10; explicit datasets, budgets, review and no silent self-modification |
| Hardware/energy | NVIDIA/AMD/Apple energy and GPU metrics with unavailable-sensor reporting | W3/W10 |
| Pearl mining | CPU, Apple MPS and vLLM Pearl providers, discovery/doctor, Docker/build-from-pin, gateway metrics and proof submission | W10 last; separate explicit opt-in with hardware, disk, network, resource, reward and financial-risk disclosure; always off in normal assistant mode |
| Deployment/update | Windows prerequisites/installers, desktop packaging, signed update manifest/approval/rollback and reproducible release channels | W0/W10 |

## Definition of done for every row

A row can move to **ready** only when its narrow claimed behavior is implemented in this repository and supported by repeatable tests. For native/external capabilities, also record the exact OS/hardware/account/mock boundary. A mock test proves protocol/logic behavior, not real Windows, microphone, camera, OAuth, provider, or device interoperability. Partial implementations remain partial, with missing behavior named in the catalog and validation document.

The full target is therefore tracked without pretending it is already delivered. The sections below preserve the earlier **W1 browser voice**, **W2 memory trust, correctness controls, and review-gated agentic curation**, and W4 provider/model checkpoints, then identify the earlier W8 Pilot slice and current agent-approval increment separately. The W2 checkpoint included: atomic schema-v5 migrations, fail-closed legacy demotion, exact-content/document-revision review, pending-by-default writes, exact-revision editing, persistent exact-text suppression, trusted-only lexical and approved-graph recall, bounded feedback ranking, and persistent link/deduplicate/forget/narrow-conflict suggestions with inline review UI. Automatic organization is opt-in and only creates local suggestions; it never applies them, deletes rows, or makes another provider call. W2 remains incomplete for revision history/undo, semantic forgetting, broader conflict handling, hybrid retrieval and evals, sensitive-file policy, encrypted storage, background model-backed extraction, and recovery testing.

The earlier **W4 provider/model-independence checkpoint was partial**. It adds bounded discovery metadata with explicit unknown/truncation states, measured test diagnostics, inspectable user-ordered opt-in failover, DNS-pinned local-only enforcement across calls/tests/discovery, fail-closed malformed-policy handling and confirmed reset, visible fallback attribution, bounded metadata-only usage aggregates with exact-confirmation clearing, and explicit read-only local model inventory. Inventory uses user-selected Ollama `/api/tags`/`/api/ps` or LM Studio-compatible `/models` requests, always refuses public targets, caps responses at 1 MB and 200 models, retrieves no saved keys, persists no results, and labels running state unknown when unavailable. Provider row/policy writes are transactional; deletion/reset cleans associated routing and telemetry state; routing/failover/local-only choices are excluded from export/import. Local evidence is **155 backend + 24 frontend tests**, Ruff, compileall, launcher/YAML/diff checks, and a 1,855-module frontend build. The catalog adds partial `provider-observability` and `local-model-lifecycle` rows and remains **89 entries = 11 ready / 22 partial / 56 planned**. Per-model/per-request routing profiles, persistent pre-send capabilities, full compatibility and real-provider/runtime matrices, local model pull/manage and disk/license workflows, OS credential stores/migration, and interactive UI certification remain open. No real external provider, local runtime inventory, startup, pull, or deletion operation was executed.

The earlier **W8 Pilot guarded-execution slice is partial**. It adapts OpenUltron's numbered-control and command-review interaction pattern with typed `ENABLE PILOT INSPECTION` approval, supervised-native-Windows/`uiautomation` availability gates, exact handle + title selection, bounded metadata, sensitive-field redaction, optional text exclusion by default, four expiring in-memory snapshots, and complete-plan digest validation. Strict requires separate digest-bound approval for every action; Autonomous requires exact `ENABLE AUTONOMOUS PILOT` acceptance of the reviewed window, plan, and risks. The Windows adapter implements fresh unique-target/foreground checks, bounded SendInput, second target validation before typing, and partial/uncertain-input reporting. Schema v6 adds a 5,000-row redacted local action log with 100-row pages and lifecycle clearing; export uses v6 but excludes the log from export/import. Explicit Stop, a 300-second watchdog, and double-Esc/physical-mouse hooks during approved input share latched state; Stop prevents further actions but cannot undo in-flight input, re-enable is refused during retirement, and hook faults require restart. There is no active-window fallback, screenshot capture, model call, streamed action, foreground stealing, or agent-tool registration. Local evidence is **200 backend + 32 frontend tests**, Ruff, compileall, launcher/YAML/diff checks, and a 1,856-module frontend build. The catalog is **89 entries = 11 ready / 25 partial / 53 planned**, with `pilot`, `pilot-confirmation`, and `pilot-emergency-stop` partial. Fake-UIA/driver/port tests and eight jsdom panel regressions, including active-run recovery, do not certify real Windows interoperability, UIA/COM packaging, SendInput, global hooks, physical interruption, multi-monitor/DPI behavior, or native interactive rendering; those validations remain open.

The current **W5 plan-first tool-approval increment is partial**. It adds an opt-in Settings mode while preserving automatic mode as the default, whole-batch schema/allowlist validation before side effects, exact-argument review, SHA-256 binding to run/session/skill scope and call content, private-copy resume, fresh review for every later batch, and execution-time allowlist enforcement for hidden/dynamic tools. Rejection, expiry, Stop, and restart fail closed; earlier approved effects are not undone. Sixteen pending plans, 64 retained decisions, eight calls per batch, and a five-minute TTL bound the single-process store. Startup marks orphaned runs failed. Authenticated run/plan/review/cancel routes and deduplicated HTTP polling with transient-failure backoff avoid holding fallback chat requests open during review; the compact HUD directs approval to the main window. Confirmed clear and lifespan shutdown invalidate pending authorization. Local evidence is **213 backend + 41 frontend tests**, including App-level HTTP/WebSocket recovery and explicit-decision regressions with mocked transport, Ruff, and a 1,858-module production build. The catalog adds partial `agent-approvals` and totals **90 entries = 11 ready / 26 partial / 53 planned**. Durable approval journaling, per-tool policy tiers/opt-ins, argument editing, real-provider matrices, browser E2E, and native/interactive certification remain open. Pending authorization and the mode choice are not imported; existing conversation tool-trace export semantics still apply to call arguments. Direct demo commands and separate Pilot authorization are unchanged.

The earlier local **W3** working-tree slice added partial read-only inventory and persistent reminder delivery: explicit due acknowledgment, transactional once-only activity, bounded retries, database-reopen recovery, edit/snooze/cancel controls, main/HUD recovery UI, and a typed-approval, opt-in local psutil inventory with no active checks and opt-out result invalidation. It had **131 backend + 18 frontend** local passing tests at that checkpoint, but no interactive/native certification. Real OS notifications, process restart/sleep/wake and DST behavior, repeat rules, real inventory interoperability, and browser-level UI tests remain open. **W0 Windows installer diagnosis remains a parallel release blocker.**
