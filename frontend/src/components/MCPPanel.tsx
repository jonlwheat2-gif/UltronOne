import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  LoaderCircle,
  Plus,
  RefreshCw,
  Server,
  ShieldCheck,
  Trash2,
} from 'lucide-react'
import { api } from '../api'
import type {
  MCPAuditList,
  MCPServer,
  MCPServerCreate,
  MCPServerList,
  MCPServerUpdate,
  MCPTransportName,
} from '../types'

interface MCPPanelProps {
  dataVersion?: number
  notify: (message: string, kind?: 'success' | 'error') => void
}

interface EditorState {
  name: string
  transport: MCPTransportName
  url: string
  command: string
  args: string
  token: string
  allowPrivate: boolean
  clearToken: boolean
}

const emptyEditor: EditorState = {
  name: '',
  transport: 'streamable_http',
  url: '',
  command: '',
  args: '[]',
  token: '',
  allowPrivate: false,
  clearToken: false,
}

function parseArguments(value: string, editing: boolean): string[] | undefined {
  if (editing && !value.trim()) return undefined
  let parsed: unknown
  try {
    parsed = JSON.parse(value || '[]')
  } catch {
    throw new Error('Arguments must be a JSON array of strings, for example ["--config", "server.json"].')
  }
  if (!Array.isArray(parsed) || parsed.length > 16 || parsed.some(item => typeof item !== 'string')) {
    throw new Error('Arguments must be a JSON array of at most 16 strings.')
  }
  return parsed as string[]
}

function EditorFields({ value, onChange, editing }: {
  value: EditorState
  onChange: (value: EditorState) => void
  editing: boolean
}) {
  const update = (patch: Partial<EditorState>) => onChange({ ...value, ...patch })
  return <>
    <div className="form-row">
      <label className="field"><span>Display name</span><input value={value.name} onChange={event => update({ name: event.target.value })} minLength={2} maxLength={80} required /></label>
      <label className="field"><span>Transport</span><select value={value.transport} onChange={event => update({ transport: event.target.value as MCPTransportName })}><option value="streamable_http">Streamable HTTP</option><option value="stdio">Local stdio process</option></select></label>
    </div>
    {value.transport === 'streamable_http' ? <>
      <label className="field"><span>Endpoint URL <em>{editing ? 'Blank keeps the saved endpoint; only its origin is displayed' : 'HTTPS recommended; paths and query strings are encrypted'}</em></span><input type="url" value={value.url} onChange={event => update({ url: event.target.value })} placeholder="https://example.com/mcp" minLength={editing ? undefined : 8} maxLength={2000} required={!editing} /></label>
      <label className="field"><span>Bearer token <em>{editing ? 'Blank keeps the saved token' : 'Stored encrypted; never shown again'}</em></span><input type="password" value={value.token} onChange={event => update({ token: event.target.value })} autoComplete="new-password" maxLength={20000} placeholder={editing ? 'Leave blank to keep saved token' : 'Optional bearer token'} /></label>
      {editing && <label className="mcp-check"><input type="checkbox" checked={value.clearToken} onChange={event => update({ clearToken: event.target.checked, token: '' })} /> Clear the saved bearer token</label>}
      <label className="mcp-check"><input type="checkbox" checked={value.allowPrivate} onChange={event => update({ allowPrivate: event.target.checked })} /> Allow private/LAN network destinations</label>
      {value.allowPrivate && <p className="field-warning"><AlertTriangle size={14} /> Private-network access is a separate explicit trust boundary. DNS rebinding checks remain enforced; use only for a server you trust.</p>}
    </> : <>
      <label className="field"><span>Absolute executable path <em>{editing ? 'Blank keeps the saved executable' : 'No PATH search and no shell'}</em></span><input value={value.command} onChange={event => update({ command: event.target.value })} placeholder="/absolute/path/to/server" maxLength={1000} required={!editing} spellCheck={false} /></label>
      <label className="field"><span>Arguments as a JSON string array <em>{editing ? 'Blank keeps saved arguments; [] clears them' : 'Encrypted at rest and visible to the child process'}</em></span><textarea value={value.args} onChange={event => update({ args: event.target.value })} rows={3} placeholder='["--config", "server.json"]' required={!editing} spellCheck={false} /></label>
      <p className="muted-copy">Saving a stdio server does not launch it. The exact executable size and modification time are approved; replacing the file revokes access. Connecting launches the child only after typed confirmation.</p>
    </>}
    {editing && <p className="field-warning"><AlertTriangle size={14} /> Replacement disables this server, removes every live tool binding, and invalidates old plan approvals.</p>}
  </>
}

export default function MCPPanel({ dataVersion = 0, notify }: MCPPanelProps) {
  const [servers, setServers] = useState<MCPServer[]>([])
  const [policy, setPolicy] = useState('')
  const [versions, setVersions] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [creating, setCreating] = useState(false)
  const [createForm, setCreateForm] = useState<EditorState>(emptyEditor)
  const [editingId, setEditingId] = useState('')
  const [editForm, setEditForm] = useState<EditorState>(emptyEditor)
  const [audit, setAudit] = useState<{ serverId: string; data: MCPAuditList } | null>(null)

  const load = useCallback(async (showSpinner = true) => {
    if (showSpinner) setLoading(true)
    try {
      const result: MCPServerList = await api.mcpServers()
      setServers(result.servers)
      setPolicy(result.policy)
      setVersions(result.supported_protocol_versions)
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not load MCP servers.')
    } finally {
      if (showSpinner) setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load, dataVersion])

  const run = async (key: string, action: () => Promise<boolean | void>, success: string) => {
    setBusy(key)
    setError('')
    try {
      const changed = await action()
      if (changed === false) return
      await load(false)
      notify(success)
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : 'MCP request failed.'
      // Failures can revoke authority server-side (stale discovery, legacy
      // migration, or reset), so refresh before presenting the action error.
      await load(false)
      setError(message)
      notify(message, 'error')
    } finally {
      setBusy('')
    }
  }

  const createServer = async (event: FormEvent) => {
    event.preventDefault()
    await run('create', async () => {
      const payload: MCPServerCreate = {
        name: createForm.name,
        transport: createForm.transport,
        allow_private_network: createForm.allowPrivate,
      }
      if (createForm.transport === 'streamable_http') {
        payload.url = createForm.url
        if (createForm.token) payload.token = createForm.token
      } else {
        const confirmation = window.prompt('Saving a stdio server does not launch it. Type ALLOW MCP PROCESS exactly to save this executable and arguments.')
        if (confirmation === null) return false
        payload.confirmation = confirmation
        payload.command = createForm.command
        payload.args = parseArguments(createForm.args, false)
      }
      await api.createMCPServer(payload)
      setCreateForm(emptyEditor)
      setCreating(false)
      return true
    }, 'MCP server saved disabled. No connection or process was started.')
  }

  const setEnabled = async (server: MCPServer) => {
    const enabled = !server.enabled
    const expected = enabled ? 'ENABLE MCP' : 'DISABLE MCP'
    await run(`enabled:${server.id}`, async () => {
      const confirmation = window.prompt(`${enabled ? 'Enable saved configuration without connecting.' : 'Disable the server and revoke every tool.'} Type ${expected} exactly.`)
      if (confirmation === null) return false
      await api.setMCPServerEnabled(server.id, enabled, server.revision, confirmation)
      return true
    }, enabled ? 'Server enabled. Connect separately to discover tools.' : 'Server disabled and tool bindings revoked.')
  }

  const connect = async (server: MCPServer) => {
    await run(`connect:${server.id}`, async () => {
      const confirmation = window.prompt('This performs network discovery or launches the saved child process. Old tool allowances are revoked. Type CONNECT MCP exactly.')
      if (confirmation === null) return false
      await api.connectMCPServer(server.id, server.revision, confirmation)
      return true
    }, 'Discovery finished. Every discovered tool remains disabled until separately allowed.')
  }

  const setTool = async (server: MCPServer, remoteName: string, enabled: boolean, toolRevision: number) => {
    const expected = enabled ? 'ALLOW MCP TOOL' : 'DISABLE MCP TOOL'
    await run(`tool:${server.id}:${remoteName}`, async () => {
      const confirmation = window.prompt(`${enabled ? 'Allow this exact discovered definition. Every call still requires exact-plan approval.' : 'Revoke this tool and invalidate its old approvals.'} Type ${expected} exactly.`)
      if (confirmation === null) return false
      await api.setMCPToolPolicy(server.id, remoteName, enabled, server.revision, toolRevision, confirmation)
      return true
    }, enabled ? 'Tool allowed for approved agent plans only.' : 'Tool revoked. No further call can use its old approval.')
  }

  const beginEdit = (server: MCPServer) => {
    setEditingId(server.id)
    setEditForm({
      ...emptyEditor,
      name: server.name,
      transport: server.transport,
      args: '',
      allowPrivate: server.allow_private_network,
    })
  }

  const updateServer = async (event: FormEvent, server: MCPServer) => {
    event.preventDefault()
    await run(`update:${server.id}`, async () => {
      const confirmation = window.prompt('Replacement disables the server and revokes all tools and old approvals. Type UPDATE MCP exactly.')
      if (confirmation === null) return false
      const payload: MCPServerUpdate = {
        expected_revision: server.revision,
        confirmation,
        name: editForm.name,
        transport: editForm.transport,
        allow_private_network: editForm.allowPrivate,
      }
      if (editForm.transport === 'streamable_http') {
        if (editForm.url) payload.url = editForm.url
        if (editForm.token) payload.token = editForm.token
        if (editForm.clearToken) payload.clear_token = true
      } else {
        if (editForm.command) payload.command = editForm.command
        const args = parseArguments(editForm.args, true)
        if (args !== undefined) payload.args = args
      }
      await api.updateMCPServer(server.id, payload)
      setEditingId('')
      setEditForm(emptyEditor)
      return true
    }, 'Configuration replaced. The server is disabled and all previous tool approvals were revoked.')
  }

  const deleteServer = async (server: MCPServer) => {
    await run(`delete:${server.id}`, async () => {
      const confirmation = window.prompt('Delete the saved configuration and discovered tools? Redacted audit metadata is retained until its clear scope is used. Type DELETE MCP exactly.')
      if (confirmation === null) return false
      await api.deleteMCPServer(server.id, server.revision, confirmation)
      if (audit?.serverId === server.id) setAudit(null)
      return true
    }, 'MCP server configuration deleted and live bindings revoked.')
  }

  const loadAudit = async (serverId: string, offset = 0) => {
    setBusy(`audit:${serverId}`)
    setError('')
    try {
      const data = await api.mcpAudit(serverId, 50, offset)
      setAudit({ serverId, data })
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : 'Could not load MCP audit metadata.'
      setError(message)
      notify(message, 'error')
    } finally {
      setBusy('')
    }
  }

  return <section className="panel settings-section mcp-panel" aria-labelledby="mcp-heading">
    <div className="panel-heading"><div><div className="eyebrow">EXTERNAL TOOL BOUNDARY · UNTRUSTED BY DEFAULT</div><h3 id="mcp-heading">MCP servers and tool allowances</h3></div><Server size={19} /></div>
    <p className="muted-copy">{policy || 'Disabled by default. No startup network/process activity; every external tool call requires exact-plan approval.'}</p>
    <div className="mcp-boundary-grid"><span><ShieldCheck size={15} /> Separate server opt-in</span><span><ShieldCheck size={15} /> Separate per-tool opt-in</span><span><ExternalLink size={15} /> Exact arguments disclosed before egress</span><span><AlertTriangle size={15} /> Remote content and annotations are untrusted</span></div>
    <p className="muted-copy">Supported lifecycle versions: {versions.length ? versions.join(', ') : 'loading…'}. This slice supports basic tools over Streamable HTTP POST and direct stdio. It does not claim OAuth, tasks, resources, prompts, sampling, elicitation, GET streaming, A2A, or 2026 protocol compatibility.</p>
    <div className="mcp-panel__toolbar"><button type="button" className="secondary-button" onClick={() => setCreating(current => !current)}><Plus size={15} /> Add MCP server</button><button type="button" className="secondary-button" onClick={() => void load()} disabled={loading || Boolean(busy)}><RefreshCw size={15} className={loading ? 'spin' : ''} /> Refresh MCP servers</button></div>
    {error && <p className="field-warning" role="alert">{error}</p>}
    {creating && <form className="mcp-editor" onSubmit={event => void createServer(event)}><h4>Add MCP server</h4><EditorFields value={createForm} onChange={setCreateForm} editing={false} /><div className="mcp-editor__actions"><button className="primary-button" type="submit" disabled={Boolean(busy)}>{busy === 'create' ? <LoaderCircle className="spin" size={15} /> : <Plus size={15} />} Save disabled server</button><button className="secondary-button" type="button" onClick={() => { setCreating(false); setCreateForm(emptyEditor) }}>Cancel</button></div></form>}
    {loading && <p className="muted-copy"><LoaderCircle className="spin" size={15} /> Loading local MCP policy…</p>}
    {!loading && servers.length === 0 && !creating && <div className="mcp-empty"><Server size={22} /><p>No external MCP servers are configured. Built-in and approved local tools continue to work independently.</p></div>}
    <div className="mcp-server-list">{servers.map(server => <article className="mcp-server" key={server.id} data-testid={`mcp-server-${server.id}`}>
      <div className="mcp-server__heading"><div><div className="eyebrow">{server.transport === 'stdio' ? 'LOCAL CHILD PROCESS' : 'NETWORK SERVER · UNTRUSTED'}</div><h4>{server.name}</h4><code>{server.destination}</code></div><span className={`status-pill ${server.enabled ? 'status-pill--warning' : ''}`}>{server.enabled ? 'Enabled' : 'Disabled'}</span></div>
      <div className="mcp-server__meta"><span>Revision {server.revision}</span><span>Connection: {server.connection_state}</span><span>{server.has_saved_token ? `Token saved ${server.credential_hint}` : 'No saved token'}</span>{server.last_error_kind && <span className="field-warning">Last error: {server.last_error_kind}</span>}</div>
      <div className="mcp-server__actions">
        <button type="button" className="secondary-button" disabled={Boolean(busy)} onClick={() => void setEnabled(server)}>{busy === `enabled:${server.id}` ? <LoaderCircle className="spin" size={14} /> : <ShieldCheck size={14} />}{server.enabled ? `Disable ${server.name}` : `Enable ${server.name}`}</button>
        <button type="button" className="secondary-button" disabled={Boolean(busy) || !server.enabled} onClick={() => void connect(server)}>{busy === `connect:${server.id}` ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />}Connect {server.name}</button>
        <button type="button" className="secondary-button" disabled={Boolean(busy)} onClick={() => beginEdit(server)}>Edit {server.name}</button>
        <button type="button" className="secondary-button" disabled={Boolean(busy)} onClick={() => void loadAudit(server.id)}>View audit for {server.name}</button>
        <button type="button" className="secondary-button danger-button" disabled={Boolean(busy)} onClick={() => void deleteServer(server)}><Trash2 size={14} />Delete {server.name}</button>
      </div>
      {editingId === server.id && <form className="mcp-editor" onSubmit={event => void updateServer(event, server)}><h4>Replace {server.name} configuration</h4><EditorFields value={editForm} onChange={setEditForm} editing /><div className="mcp-editor__actions"><button className="primary-button" type="submit" disabled={Boolean(busy)}>{busy === `update:${server.id}` ? <LoaderCircle className="spin" size={15} /> : <ShieldCheck size={15} />}Review replacement</button><button className="secondary-button" type="button" onClick={() => { setEditingId(''); setEditForm(emptyEditor) }}>Cancel</button></div></form>}
      <div className="mcp-tools"><h5>Discovered tools <span>{server.tools.length}</span></h5>{server.tools.length === 0 && <p className="muted-copy">No reviewed discovery snapshot. Enable and connect explicitly; failed discovery enables nothing.</p>}{server.tools.map(tool => {
        const stale = tool.discovered_revision !== server.revision
        return <div className="mcp-tool" key={tool.remote_name}>
          <div className="mcp-tool__heading"><div><strong>{tool.title || tool.remote_name}</strong><code>{tool.remote_name}</code><small>Registry: {tool.public_name}</small></div><span className={`status-pill ${tool.enabled ? 'status-pill--warning' : ''}`}>{tool.enabled ? 'Allowed' : 'Not allowed'}</span></div>
          <p>{tool.description || 'No remote description supplied.'}</p>
          <p className="field-warning"><AlertTriangle size={13} /> Description, schema, and annotations came from an untrusted server. “Read-only” is only a hint and never bypasses approval.</p>
          <details><summary>Review definition and annotations</summary><pre>{JSON.stringify({ inputSchema: tool.input_schema, outputSchema: tool.output_schema, annotations: tool.annotations }, null, 2)}</pre><small>Definition digest: {tool.definition_digest}</small></details>
          <div className="mcp-tool__footer"><span>Tool revision {tool.revision} · discovery revision {tool.discovered_revision}{stale ? ' · reconnect required' : ''}</span><button type="button" className="secondary-button" disabled={Boolean(busy) || !server.enabled || stale} onClick={() => void setTool(server, tool.remote_name, !tool.enabled, tool.revision)}>{tool.enabled ? `Revoke ${tool.remote_name}` : `Allow ${tool.remote_name}`}</button></div>
        </div>
      })}</div>
    </article>)}</div>
    {audit && <section className="mcp-audit" aria-label="MCP audit metadata"><div className="mcp-audit__heading"><div><div className="eyebrow">REDACTED LOCAL METADATA</div><h4>Audit for {servers.find(server => server.id === audit.serverId)?.name || 'deleted server'}</h4></div><button type="button" className="secondary-button" onClick={() => setAudit(null)}>Close audit</button></div><p className="muted-copy">{audit.data.note}</p>{audit.data.events.length === 0 ? <p>No audit events in this page.</p> : <div className="mcp-audit__events">{audit.data.events.map(event => <div className="mcp-audit__event" key={event.id}><div><strong>{event.event}</strong><span className="status-pill">{event.outcome || 'recorded'}</span></div><code>{event.tool_name || event.remote_name || event.server_name}</code><small>Revision {event.revision} · {event.destination || 'local configuration'} · {new Date(event.created_at).toLocaleString()}{event.run_id ? ` · run ${event.run_id}` : ''}</small></div>)}</div>}<div className="mcp-editor__actions"><button type="button" className="secondary-button" disabled={audit.data.offset === 0 || Boolean(busy)} onClick={() => void loadAudit(audit.serverId, Math.max(0, audit.data.offset - audit.data.limit))}>Newer</button><span>Page offset {audit.data.offset} of {audit.data.total}</span><button type="button" className="secondary-button" disabled={audit.data.offset + audit.data.limit >= audit.data.total || Boolean(busy)} onClick={() => void loadAudit(audit.serverId, audit.data.offset + audit.data.limit)}>Older</button></div></section>}
    <p className="mcp-no-execute"><CheckCircle2 size={15} /> There is deliberately no direct remote-tool execution button or endpoint. Allowed tools appear in agent plans with their exact arguments, destination, and policy digest for fresh review.</p>
  </section>
}
