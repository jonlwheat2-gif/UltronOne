# ULTRON ONE configuration guide

This guide describes settings actually read by this repository. It is not a list of variables borrowed from either reference project. The implementation catalog row is `runtime-configuration` (**partial**): listener/diagnostic correctness is implemented, while a general configuration editor, reference-file compatibility, OS credential stores, and native/interactive certification remain open.

## Start with the safe defaults

```powershell
npm ci
npm ci --prefix frontend
npm run dev
```

The browser-oriented development cluster defaults to:

- FastAPI: `127.0.0.1:8765`
- Vite development: `127.0.0.1:5173`, strict port
- Vite preview: `127.0.0.1:4173`, strict port
- HTTP and WebSocket proxy targets: the configured loopback `ULTRON_HOST` and `ULTRON_PORT`
- Deterministic local demo provider; no provider key or cloud failover

`npm run runtime` starts only FastAPI. `npm --prefix frontend run dev` and `npm --prefix frontend run preview` start only the corresponding frontend process. When running processes separately, give the backend and frontend the same `ULTRON_HOST`/`ULTRON_PORT` and explicitly add each custom browser origin to `ULTRON_CORS_ORIGINS`; automatic custom-origin construction belongs to `scripts/dev.mjs`, not to independent processes.

## Environment files are not auto-loaded

`.env.example` is a commented reference template containing no credentials. **Ultron One does not automatically read `.env`, `.env.example`, OpenUltron TOML, or AbuZar JSON configuration.** Copying the template to `.env` has no effect by itself. Set values through the OS shell, a supervised process manager, or the launcher environment. Do not commit real tokens or keys; `/.env`, runtime data, databases, and master-key files are ignored.

Environment values are process-start inputs. Changing them requires a restart. Settings stored in SQLite are separate user preferences and are not a general environment editor.

## Backend and credential variables

| Variable | Default | Actual consumer and behavior |
|---|---|---|
| `ULTRON_DATA_DIR` | `<repository>/data` | `backend/config.py`, database, and credential vault. Packaged native launches supply a per-user directory instead. |
| `ULTRON_DB_PATH` | `<ULTRON_DATA_DIR>/ultron.db` | SQLite database path. Setting `ULTRON_DATA_DIR` also changes the default database path when this variable is unset. |
| `ULTRON_WORKSPACE_DIR` | `<repository>/workspace` | Root for explicitly workspace-confined file features. Packaged native launches supply a per-user workspace. |
| `ULTRON_HOST` | `127.0.0.1` | Backend bind address and development proxy host. Blank uses the default. Non-loopback binding fails closed without the required token and host allowlist. |
| `ULTRON_PORT` | `8765` | Backend port and Vite HTTP/WebSocket proxy port. Must contain ASCII digits only and resolve to 1–65535. |
| `ULTRON_API_TOKEN` | Unset | Enables Bearer/`X-Ultron-Token` authentication for HTTP and the WebSocket authentication flow. Non-loopback backend binding requires at least 32 characters. Native launchers generate/share their own per-launch token. |
| `ULTRON_ALLOWED_HOSTS` | Empty | Comma-separated additional request Host names. Loopback hosts remain allowed. At least one explicit entry is required for a non-loopback backend bind; invalid entries fail startup. |
| `ULTRON_CORS_ORIGINS` | Empty additions | Comma-separated additional HTTP(S) origins. Built-in origins cover Tauri and loopback Vite development/preview ports. The development launcher also adds its actual custom local ports. Invalid origins fail startup. |
| `ULTRON_MASTER_KEY` | Unset | Optional externally managed credential-vault secret. If unset, provider vault uses `<ULTRON_DATA_DIR>/.master.key` and the separate MCP vault uses `<ULTRON_DATA_DIR>/mcp/.master.key`. An external key derives distinct provider and `mcp` domains. Credentials remain encrypted; diagnostics expose only key-source state, never key material. An external key is never rotated or rewritten by Ultron One. |
| `ULTRON_MCP_STDIO_ENABLE` | Unset | Read only by the explicitly launched `backend.mcp.stdio_server` child. It must equal `ENABLE LOCAL MCP`; setting it in the main desktop process does not enable MCP client connections or any tool. |
| `ULTRON_MCP_STDIO_TOOLS` | Unset | Read only by that local stdio child. Requires a non-empty explicit subset of `calculate,get_datetime` (at most eight entries). No network listener or provider runtime is created. See `docs/MCP.md`. |
| `ULTRON_NATIVE_SHELL` | `0`/unset | Trusted process marker owned by supervised native launchers. It is not a browser header or a Settings toggle. Leave it unset for ordinary browser development. |
| `ULTRON_TIMEZONE` | `America/Chicago` | Valid IANA timezone used as the default for new settings and date/time behavior. An invalid zone fails startup. A user's saved Settings timezone is separate persistent preference data. |
| `ULTRON_API_DOCS` | `0` | Enables `/docs`, `/redoc`, and `/openapi.json` only when explicitly true. Disabled by default. |

Boolean variables accept `1/0`, `true/false`, `yes/no`, and `on/off`, case-insensitively. Blank uses the documented default; any other value fails startup rather than being silently treated as false.

### Credential-key custody

The local `.master.key` fallback protects against casual database copying; it is not an OS keychain, enterprise secret manager, or substitute for disk encryption. Back up each required local key separately from its database backup if encrypted credentials must remain recoverable. Provider clearing rotates only the provider file-backed key; confirmed MCP clearing rotates only `<ULTRON_DATA_DIR>/mcp/.master.key`. Neither operation rotates an external key. Early shared-domain MCP rows have a validated, audited migration path; unavailable old keys require re-entry. If an external `ULTRON_MASTER_KEY` is lost or changed, saved credentials may become undecryptable. Windows DPAPI, macOS Keychain, Linux Secret Service, and migration between key backends remain planned. See `docs/MCP.md` for the client/server policy, reset behavior, and legacy-definition reapproval requirement.

## Frontend and launcher variables

| Variable | Default | Actual consumer and behavior |
|---|---|---|
| `ULTRON_PYTHON` | Project virtualenv when present, otherwise system `python`/`python3` | Optional Python executable used by `scripts/dev.mjs` and `scripts/python.mjs`. Use an absolute path when necessary. |
| `ULTRON_DEV_HOST` | `127.0.0.1` | Vite development/preview listen host. Non-loopback Vite requires a trimmed API token of at least 32 characters, explicit `ULTRON_VITE_ALLOWED_HOSTS`, and explicit `ULTRON_CORS_ORIGINS`. |
| `ULTRON_VITE_PORT` | `5173` | Strict Vite development port. The launcher adds matching loopback browser origins. |
| `ULTRON_VITE_PREVIEW_PORT` | `4173` | Strict Vite preview port. Preview uses the same configured backend HTTP/WebSocket proxy target. |
| `ULTRON_VITE_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1` | Comma-separated Vite Host allowlist. Blank entries are ignored; a blank whole value restores the loopback defaults. This does not replace backend Host/Origin allowlists. |

Ports must be ASCII integers from 1 through 65535. Signed values, exponent notation, fractions, Unicode digits, zero, and values above 65535 are rejected. Vite uses `strictPort`, so an occupied port is an error rather than a silent move to a different origin.

### Custom browser-development ports

PowerShell example:

```powershell
$env:ULTRON_HOST = "127.0.0.1"
$env:ULTRON_PORT = "9876"
$env:ULTRON_VITE_PORT = "5174"
$env:ULTRON_VITE_PREVIEW_PORT = "4174"
npm run dev
```

The same normalized values are passed to the backend and frontend children. Vite proxies `/api` to `http://127.0.0.1:9876` and `/ws` to `ws://127.0.0.1:9876`; custom development and preview loopback origins are added to the backend allowlist. Remove these variables to restore defaults.

### Native development and packaged launches are deliberately different

`npm run tauri:dev` currently has fixed native development coordinates: backend `127.0.0.1:8765`, Vite `127.0.0.1:5173`, and Tauri `devUrl` `http://localhost:5173`. The wrapper rejects conflicting `ULTRON_HOST`, `ULTRON_PORT`, `ULTRON_DEV_HOST`, or `ULTRON_VITE_PORT` values instead of letting Rust and Vite connect to different listeners. Use `npm run dev` for custom **browser-development** ports. Arbitrary native-development port propagation remains unimplemented.

Packaged launches are supervised by Rust: the sidecar receives an explicit loopback listener, per-launch token, and per-user data/workspace paths. Browser-development overrides are not a supported way to reconfigure a packaged installation.

### Non-loopback boundaries

- A non-loopback backend requires `ULTRON_API_TOKEN` with at least 32 characters and an explicit `ULTRON_ALLOWED_HOSTS`; configured origins are validated at startup.
- The full Vite development cluster refuses a non-loopback **backend proxy target**, even if credentials are present. Runtime-only mode leaves non-loopback validation to the backend.
- A non-loopback **Vite listen host** separately requires a strong token, Vite Host allowlist, and explicit CORS origins. This does not permit a remote backend proxy target.
- `runtime_entry.py --host/--port` values override environment listener values **before** `backend.config` is imported. Uvicorn receives the same validated `HOST`/`PORT`; a CLI non-loopback address cannot bypass token/allowlist checks through a different environment default.
- These guards do not make public exposure a recommended default. Keep the normal installation on loopback and use explicit owner-approved network controls for any exception.

## Read-only runtime checklist

Open **Settings → Configuration checklist**, or call authenticated `GET /api/runtime-configuration`. The response and panel report:

- Effective backend host/port and loopback state
- Vite development/preview ports
- Data, database, and workspace paths plus schema version
- Default timezone, active provider ID/count, and failover state
- Native-shell and API-documentation state
- Additional Host and browser-origin allowlists
- Whether an API token is configured and whether the credential key source is external, local-file, or missing
- Listener, authentication, credential-key, storage, provider, and native-shell checklist items

The endpoint uses the existing API-token dependency and Host/Origin middleware and returns `Cache-Control: no-store`. Frontend ports are values in the **backend process environment**, not live inspection of a separately launched Vite process. The endpoint **never returns API tokens, master keys, provider credentials, or key material**. It does not test provider connectivity, change configuration, create missing paths, rotate keys, or prove native/hardware health. Filesystem paths and allowlists are visible to the authenticated local user; protect that session accordingly.

## Latest provider, content, and Pilot configuration notes

- Ollama remains disabled until an explicit compatible provider is configured. Short saved addresses such as `localhost`, `localhost:11434`, `:11435`, and `0.0.0.0` are normalized for this project's OpenAI-compatible `/v1` adapter and separately for read-only inventory `/api/tags` and `/api/ps`. Full ordinary URLs are preserved. Normalization does not disable credential/query rejection, DNS resolution/pinning, private-address checks, or local-only policy. It does **not** start Ollama, select a model, pull/delete models, or make arbitrary network endpoints callable.
- Complete provider responses remove `<think>...</think>` reasoning blocks before adapter return, tool planning, events, and storage. Chat rendering and browser speech apply the same guard to legacy/imported/routed content. This is not a claim of incremental filtering for a future split-chunk transport; real provider responses and speech remain separately validated.
- Provider errors and serialized tool results use bounded redaction for common key/token/cookie/URL-secret forms and the exact active provider credential. The redactor does not read `.env`, key files, or the process environment, and pattern matching cannot guarantee recognition of every unknown secret format. Inputs over **1,000,000 characters** are withheld rather than returned unredacted. HTTP status remains visible while credentials are replaced with `••••`.
- Pilot input is available only through the existing supervised Windows shell, typed inspection opt-in, and separate digest-bound execution approval. Reviewed escaped newlines in exact JSON input can produce paced Enter keypresses; each may submit a form, so multiline actions require confirmation-level review and show this warning. Stop is checked during typing pauses. No model may silently add newlines, choose Shift+Enter, approve pending work by voice, or bypass a sensitive-field block.
- Schema remains **v9**. These hardening changes add no settings file, provider retry/failover policy, checkpoint service, voice biometric, Android bridge, routine executor, or automatic Ollama lifecycle.

## Declarative skill revisions (introduced in schema v8; retained in v9)

Skill proposals remain declarative and review-gated; no generated Python, shell tool, or arbitrary file-write capability is added. Schema v8 added nullable lineage/supersession metadata to the existing proposal rows, and schema v9 retains that contract while adding disabled-by-default MCP persistence. Migration assigns every pre-v8 row its own `lineage_id = id`, preserves its status and version, and creates a unique `(lineage_id, version)` index. It does not activate or deactivate a skill.

- `POST /api/proposals/{id}/revisions` creates a new pending row. It requires `expected_version` for the inspected row and `expected_head_version` for the lineage; stale requests return HTTP 409. Editable fields are optional so omitting them restores the inspected older version as a new draft. Names are immutable within a lineage, one pending head is allowed, and a lineage retains at most 50 versions.
- Creating or editing a revision does not change the live registry. Approving it revalidates the prompt and `SAFE_SKILL_TOOLS` allowlist, atomically marks the prior active row `superseded`, and then rebinds the dynamic tool to the new proposal ID. Rejection leaves any active version untouched. Execution still re-checks the bound row's active status and allowlist.
- `POST /api/proposals/{id}/review` accepts an optional `expected_version` for compatibility with older local clients; the current UI always sends it. Archive accepts the same optional check. Restoring history is never direct activation: it creates another pending revision requiring review.
- Export includes the retained proposal rows and lineage metadata. Import validates every proposal but deliberately ignores imported status, IDs, lineage, and supersession. Duplicate names collapse to one fresh pending root; active status and executable history are never restored. Existing import size/count limits and rollback behavior remain in force.

This is version lifecycle support, not a dry-run execution engine. Captured test cases, automated change explanations, real-provider skill runs, and interactive/native certification remain backlog items.

## Reminder recurrence (introduced in schema v7; retained in v9)

Reminders and timers still use the existing Desktop feature gate and durable SQLite outbox. Schema v7 adds recurrence metadata and a monotonic `revision` to each row; migration leaves every pre-v7 row as `recurrence_type="none"` with revision 1. Creating a timer remains one-shot unless a caller explicitly edits it into a recurring rule.

`POST /api/desktop/reminders` accepts an optional rule alongside `title`, `due_at`, and `kind`:

```json
{
  "title": "Call Mom",
  "due_at": "2026-12-19T18:00",
  "recurrence": {
    "type": "daily",
    "interval": 1,
    "unit": "days",
    "timezone": "America/Chicago"
  }
}
```

The browser sends recurring `datetime-local` values as rule-local wall time plus this zone; one-shot forms continue to send an ISO instant. API clients may send an aware ISO instant instead. A naive API datetime is interpreted in the recurrence zone, and the backend validates that the resulting instant is in the future and no more than five years away.

| Rule | Meaning | Bounds |
|---|---|---|
| `none` | One-shot reminder/timer | Default; interval is normalized to 1 |
| `interval` + `minutes` | Fixed elapsed minutes, preserving the UTC phase | 1–10,080 |
| `interval` + `hours` | Fixed elapsed hours | 1–168 |
| `interval` + `days` | Fixed elapsed 24-hour days, not local calendar days | 1–365 |
| `daily` | Every N local calendar days at the stored wall time | 1–365 |
| `weekly` | Every N local calendar weeks at the stored wall time | 1–52 |

For `daily`/`weekly`, `unit` is canonicalized to `days`/`weeks`; it cannot turn the rule into an elapsed interval. Unknown types, units, payload fields, booleans/floats/strings as intervals, numeric epoch due values, invalid IANA zones, and out-of-range values are rejected. Arbitrary cron expressions are not accepted.

### Delivery, DST, and editing contract

- There is one live row per series. A scheduled→due transition and its single activity insert commit together. Retries remain `due`, do not add activity, and do not advance the series.
- Explicit acknowledgment is still required. One-shot acknowledgment changes the row to terminal `delivered`; recurring acknowledgment atomically changes the same row to `scheduled` at the first occurrence strictly after the acknowledgment time. Missed occurrences coalesce into that one transition—there is no catch-up burst. A concurrent loser cannot advance the row twice.
- Fixed intervals calculate the next phase-aligned instant arithmetically. Daily/weekly rules preserve local wall time. Ambiguous fall-back times use the earlier instant; nonexistent spring-forward times shift forward by the gap (for example 02:30→03:30). The original wall time is stored separately so the following day can return to 02:30 rather than permanently drifting to 03:30.
- Edit and snooze return the row to `scheduled` and re-anchor a changed due time/timezone. Title/frequency-only edits with the same due instant and zone retain the existing wall-time anchor. Cancel marks the series `cancelled`; delivered/cancelled rows cannot be acknowledged or snoozed. Every mutation increments `revision`, and the frontend rejects older queued events.
- Recurrence does not create a model run, prompt, tool call, generated OS script, or new approval path. Acknowledgment remains available to drain the outbox even if the feature is later disabled. Browser/native notifications remain best-effort presentation hints, not acknowledgment.
- Reminder/timer rows and their recurrence/acknowledgment metadata are **not included** in the current JSON export/import format. Use the local database backup procedure for those rows; do not assume a portable export restores a series.

Real OS notification delivery, process sleep/wake, interactive browser/native rendering, and Windows hardware behavior remain unverified even though deterministic service, migration, route, concurrency, and jsdom tests exist.

## What the two reference projects do—and what Ultron One does not adopt

A fresh static follow-up inspection covered OpenUltron `main` at `655b514d8ec42af41abf13d066d8156e2bfff2e7` and AbuZar/Ultron `main` at `1f16aa19e15e160fd434132c965aded489029a9d`. A later safety/provider comparison inspected OpenUltron `f7d3dc40a9453f95abf4affc849601ed48f19f85` (70 commits ahead) and found AbuZar's compare identical at `1f16aa19e15e160fd434132c965aded489029a9d`, with zero new commits/files. No reference application or risky action was executed, and no unresolved-license code/assets were copied. Selective dispositions are recorded in `docs/FULL-FEATURE-INTEGRATION.md`.

| Reference finding | Ultron One disposition |
|---|---|
| OpenUltron uses `~/.openjarvis/config.toml`, `OPENJARVIS_HOME`/XDG path selection, `OPENJARVIS_CONFIG`, and `ultron init`/`ultron config`. | These paths, commands, and variables are **not read** here. Use the table above and the Settings checklist. A compatible TOML importer/editor is not implemented. |
| OpenUltron has SQLite-backed `once`, `interval`, and `cron` scheduling with pause/resume/cancel tools. | Ultron One now has persistent one-shot reminders/timers plus explicit bounded elapsed-interval and local daily/weekly recurrence, with edit/snooze/cancel, DST/missed-run semantics, revisioned atomic acknowledgment, and an acknowledged due outbox. Arbitrary cron, pause/resume workflow tooling, generated OS scripts, and autonomous scheduled prompt execution are not adopted. |
| AbuZar has `config/api_keys.json.example` and provider-specific fields in `memory/config_manager.py`; its example and manager do not use identical provider/model naming. | These JSON files and provider-specific key names are **not read** here. Do not assume reference provider keys work. Ultron One retains encrypted BYOK rather than adopting plaintext JSON credential storage. |
| AbuZar reminders generate OS-scheduled scripts and its quick timer sleeps in a daemon thread. | Those mechanisms were not copied wholesale. Ultron One keeps its durable due outbox, explicit acknowledgment, and bounded database-backed recurrence instead. Generated OS scripts and autonomous scheduled prompts remain excluded. |

OpenUltron attribution remains under `licenses/`. AbuZar's README claims MIT, but its tree has no license file and GitHub reports no detected license; reuse remains unresolved.

## Still not configured or certified by this slice

- Arbitrary cron/workflow scheduling, connector OAuth, reference-specific configuration compatibility, and a general environment editor
- Real recurring-reminder sleep/wake, OS notification, interactive browser/native, and Windows hardware certification
- OS credential stores and key-backend migration
- Arbitrary native-development listener propagation
- Real provider egress, browser E2E, native WebView, Windows hardware, installer, microphone, tray, notification, and Pilot certification
- The much larger feature backlog in `docs/FULL-FEATURE-INTEGRATION.md` and `docs/MASTER-ROADMAP.md`

See `docs/VALIDATION.md` for executed checks and their limits. Upstream README claims and successful upstream checks are not Ultron One validation.
