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
| `ULTRON_MASTER_KEY` | Unset | Optional externally managed credential-vault secret. If unset, the vault creates or reuses `<ULTRON_DATA_DIR>/.master.key`. Provider keys remain encrypted; neither source is returned by diagnostics. An external key is never rotated or rewritten by Ultron One. |
| `ULTRON_NATIVE_SHELL` | `0`/unset | Trusted process marker owned by supervised native launchers. It is not a browser header or a Settings toggle. Leave it unset for ordinary browser development. |
| `ULTRON_TIMEZONE` | `America/Chicago` | Valid IANA timezone used as the default for new settings and date/time behavior. An invalid zone fails startup. A user's saved Settings timezone is separate persistent preference data. |
| `ULTRON_API_DOCS` | `0` | Enables `/docs`, `/redoc`, and `/openapi.json` only when explicitly true. Disabled by default. |

Boolean variables accept `1/0`, `true/false`, `yes/no`, and `on/off`, case-insensitively. Blank uses the documented default; any other value fails startup rather than being silently treated as false.

### Credential-key custody

The local `.master.key` fallback protects against casual database copying; it is not an OS keychain, enterprise secret manager, or substitute for disk encryption. Back up the local key separately from a database backup if encrypted provider credentials must remain recoverable. If an external `ULTRON_MASTER_KEY` is lost or changed, saved credentials may become undecryptable. Clearing providers can rotate a file-backed local key only after credential removal; it never rotates an external key. Windows DPAPI, macOS Keychain, Linux Secret Service, and migration between key backends remain planned.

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

## What the two reference projects do—and what Ultron One does not adopt

A fresh static follow-up inspection covered OpenUltron `main` at `655b514d8ec42af41abf13d066d8156e2bfff2e7` and AbuZar/Ultron `main` at `1f16aa19e15e160fd434132c965aded489029a9d`. No reference application or risky action was executed, and no unresolved-license code/assets were copied.

| Reference finding | Ultron One disposition |
|---|---|
| OpenUltron uses `~/.openjarvis/config.toml`, `OPENJARVIS_HOME`/XDG path selection, `OPENJARVIS_CONFIG`, and `ultron init`/`ultron config`. | These paths, commands, and variables are **not read** here. Use the table above and the Settings checklist. A compatible TOML importer/editor is not implemented. |
| OpenUltron has SQLite-backed `once`, `interval`, and `cron` scheduling with pause/resume/cancel tools. | Ultron One currently has persistent **one-shot** reminders/timers with edit/snooze/cancel and an acknowledged due outbox. Recurrence, timezone/DST series semantics, missed-run policy, and atomic concurrent recurrence behavior remain backlog; no autonomous scheduled prompt execution was added. |
| AbuZar has `config/api_keys.json.example` and provider-specific fields in `memory/config_manager.py`; its example and manager do not use identical provider/model naming. | These JSON files and provider-specific key names are **not read** here. Do not assume reference provider keys work. Ultron One retains encrypted BYOK rather than adopting plaintext JSON credential storage. |
| AbuZar reminders generate OS-scheduled scripts and its quick timer sleeps in a daemon thread. | Those one-shot mechanisms are not recurrence evidence and were not copied wholesale. Ultron One keeps its durable due outbox and explicit acknowledgment. Generated OS scripts and autonomous scheduled prompts remain excluded. |

OpenUltron attribution remains under `licenses/`. AbuZar's README claims MIT, but its tree has no license file and GitHub reports no detected license; reuse remains unresolved.

## Still not configured or certified by this slice

- Recurring reminders/workflows, connector OAuth, reference-specific configuration compatibility, and a general environment editor
- OS credential stores and key-backend migration
- Arbitrary native-development listener propagation
- Real provider egress, browser E2E, native WebView, Windows hardware, installer, microphone, tray, notification, and Pilot certification
- The much larger feature backlog in `docs/FULL-FEATURE-INTEGRATION.md` and `docs/MASTER-ROADMAP.md`

See `docs/VALIDATION.md` for executed checks and their limits. Upstream README claims and successful upstream checks are not Ultron One validation.
