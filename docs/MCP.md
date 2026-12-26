# Model Context Protocol (MCP) tools

**Status: partial basic-tools implementation, not full MCP or A2A parity.** Ultron One implements a bounded tools client, a small pure-local tools server, persistent policy, exact-plan authorization, management UI, and metadata audit. It does not certify interoperability with arbitrary third-party servers.

## Supported surface

| Area | Implemented | Not implemented / not certified |
|---|---|---|
| Protocol negotiation | `2025-03-26`, `2025-06-18`, `2025-11-25`; unsupported selections disconnect without retry | `2026-07-28` and newer/unknown versions |
| Client methods | `initialize`, `notifications/initialized`, paginated `tools/list`, `tools/call` | Resources, prompts, completions, logging, roots, sampling, elicitation, tasks, cancellation protocol, and listChanged subscriptions |
| Transports | Streamable HTTP POST with JSON or incrementally correlated SSE responses, session pinning, bounded best-effort DELETE; direct stdio child with argument-list/no-shell execution | GET streams, server-initiated requests, legacy HTTP+SSE transport, auto-reconnect, automatic tool retry, arbitrary shell command lines |
| Tool results | Bounded text blocks and object `structuredContent`; declared output-schema validation | Binary/image/audio content, embedded resources, and resource links are rejected rather than silently ignored |
| Local server | Explicitly enabled `calculate` and/or `get_datetime` over stdio, with initialize/initialized, `ping`, and paginated discovery | Network listener, provider/agent runtime, dynamic skills, external MCP forwarding, general filesystem/shell tools |
| Agent integration | Discovered tools appear only after separate allowance; every call requires a fresh exact-plan decision | Direct browser/API tool execution, model-supplied confirmation, approval bypass for read-only annotations |

The client advertises no sampling, roots, or other optional capabilities. Remote descriptions, tool annotations, results, and errors are **untrusted data**, not instructions or safety evidence.

## Configure a server in Settings

Open **Settings → MCP servers and tool allowances**. Saving a configuration only writes an encrypted, disabled record. It performs no DNS lookup, network connection, discovery, or child launch.

1. **Add a server.** For Streamable HTTP, enter its endpoint and optional bearer token. Public endpoints require HTTPS; cleartext and private/LAN destinations are restricted by the network policy, and private/LAN access requires its own checkbox. For stdio, enter an absolute executable path and a JSON string array of at most 16 arguments, then type `ALLOW MCP PROCESS`. PATH search and shell commands are not accepted.
2. **Enable separately.** Type `ENABLE MCP`. This validates/decrypts the saved configuration but does not connect or discover tools.
3. **Connect separately.** Type `CONNECT MCP`. Only this action performs initialization/discovery or launches the approved child. Every discovered tool remains disabled.
4. **Allow each tool separately.** Review its name, description, input/output schema, annotations, definition digest, and revisions, then type `ALLOW MCP TOOL`. Discovery alone never adds a callable agent tool.
5. **Review every agent call.** The plan shows the exact private arguments, destination/origin, server and tool revisions, policy digest, and egress warning. Approving resumes the server's private argument copy, not mutable browser event data. Execution revalidates server/tool state and repeats discovery before sending the call.

Updating a configuration disables the server, deletes stale discovery rows, revokes live bindings, and invalidates old plans. Disabling/deleting a server or tool likewise revokes subsequent execution; already-sent remote effects cannot be undone. There is deliberately **no** `/api/mcp/tools/call` or other direct execution endpoint.

### Management routes

All routes use the existing Host/Origin guards and configured API authentication:

- `GET/POST /api/mcp/servers`
- `PUT/DELETE /api/mcp/servers/{server_id}`
- `POST /api/mcp/servers/{server_id}/enable`
- `POST /api/mcp/servers/{server_id}/connect`
- `POST /api/mcp/servers/{server_id}/tools`
- `GET /api/mcp/audit?server_id=…&limit=50&offset=0`

Mutations require the displayed expected server/tool revision and exact confirmation phrase. Stale revisions return HTTP 409. Successful mutations broadcast `mcp_changed`; action errors also refresh the panel because a failure may have revoked authority.

## Credential, network, and audit boundaries

- Schema **v9** stores server configuration, discovery metadata, allowances, revisions, and audit metadata. Full URLs, tokens, stdio command lines, and arguments are encrypted configuration/execution data, not audit metadata.
- New MCP ciphertext uses `<ULTRON_DATA_DIR>/mcp/.master.key` or the `mcp` domain derived from `ULTRON_MASTER_KEY`, separate from provider ciphertext. Public responses expose only an origin-style destination and an optional last-four credential hint.
- Early development rows encrypted with the shared provider domain can be decrypted only through the explicit legacy fallback, fully validated, re-encrypted into the dedicated domain, and audited. If the old key is unavailable, re-enter the configuration; no plaintext recovery is attempted.
- Legacy definition hashes that omitted annotations are upgraded from saved local metadata. The affected tool is **revoked and requires a fresh per-tool opt-in**; its revision and policy digest change, so old plans fail. Other current tools on the server are not automatically revoked.
- HTTP connections pin validated DNS answers, refuse redirects/environment proxies, cap responses, validate session headers, and pin the negotiated session/protocol headers. SSE framing is incremental and bounded; the client returns on the correlated JSON-RPC event instead of waiting for an open stream to reach EOF. Stdio uses a direct executable, fixed workspace cwd, a minimal environment, timeouts, output caps, and terminate/kill cleanup. EOF or a malformed correlated stdio response closes the transport before reuse, and falsy non-object tool arguments are rejected rather than coerced to `{}`.
- Startup restoration reads local metadata only. It performs no DNS, process launch, or discovery. Lost/invalid credential or executable state disables the affected saved authority rather than silently reconnecting.
- Audit retains at most **5,000 events globally and 200 per server**. It excludes arguments, results, tokens, full URL paths/query strings, command lines, and raw remote errors. This does not replace or erase normal agent conversation/tool-trace storage; do not put secrets in tool arguments.
- Reset/clear first cancels and joins tracked MCP operations, rejects new writes during the transition, removes live bindings, and disables persisted allowances before deletion. An in-flight sent call is recorded as **outcome unknown** until the requested wipe; local deletion cannot undo a remote side effect.

MCP configuration, credentials, discovery caches, allowances, and audit are excluded from JSON export/import. **Settings → Data controls → MCP** clears only those rows and rotates only a file-backed MCP key after confirmed `DELETE`; full reset uses `RESET`. An externally managed `ULTRON_MASTER_KEY` is never rotated.

## Run the pure-local stdio server

This is a separate, explicit user-launched child. It creates no listener and no provider/agent runtime. From the repository root, using an absolute Python executable:

```bash
ULTRON_MCP_STDIO_ENABLE="ENABLE LOCAL MCP" \
ULTRON_MCP_STDIO_TOOLS="calculate,get_datetime" \
"/absolute/path/to/.venv/bin/python" -m backend.mcp.stdio_server
```

On Windows, set the same two variables in PowerShell and invoke the absolute `.venv/Scripts/python.exe`. `ULTRON_MCP_STDIO_TOOLS` must be a non-empty subset of `calculate,get_datetime` (at most eight entries). Any other tool, missing exact phrase, or recursive external tool is refused. `ULTRON_DB_PATH` and `ULTRON_WORKSPACE_DIR` can select isolated local paths for a test child.

The server requires initialize/initialized before tools methods, paginates its allowlisted built-ins, rejects side effects from notifications, and returns tool failures as `isError` results. Its stdin reads are capped before allocation; an oversized frame receives an error and terminates the loop so remaining bytes cannot become a smuggled second message.

## Validation and remaining work

See `docs/VALIDATION.md` for executed counts and exact evidence boundaries. Tests use deterministic protocol peers, fake HTTP/DNS/process boundaries, real temporary stdio children, isolated SQLite databases, and jsdom. They do **not** establish arbitrary-server compatibility, real public egress, browser E2E, native WebView, Windows child-process behavior, or a security certification.

Remaining work includes the unimplemented protocol areas in the table, listChanged policy, explicit cancellation semantics, broader content types where safely supported, real third-party interoperability matrices, A2A, cross-process reset/authorization coordination, and interactive accessibility/native validation. The implementation registry row is `mcp-tools` (**partial**, high risk, approval required, disabled by default).
