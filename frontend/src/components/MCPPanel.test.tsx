// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { MCPServer, MCPServerList, MCPToolPolicy } from '../types'
import MCPPanel from './MCPPanel'

vi.mock('../api', () => ({
  api: {
    mcpServers: vi.fn(),
    createMCPServer: vi.fn(),
    updateMCPServer: vi.fn(),
    setMCPServerEnabled: vi.fn(),
    connectMCPServer: vi.fn(),
    setMCPToolPolicy: vi.fn(),
    deleteMCPServer: vi.fn(),
    mcpAudit: vi.fn(),
  },
}))

function tool(overrides: Partial<MCPToolPolicy> = {}): MCPToolPolicy {
  return {
    remote_name: 'remote_read',
    public_name: 'mcp_example_remote_read_1234567890',
    title: 'Remote read',
    description: 'Untrusted remote description',
    input_schema: { type: 'object', properties: { query: { type: 'string' } }, required: ['query'], additionalProperties: false },
    output_schema: null,
    annotations: { readOnlyHint: true },
    annotations_untrusted: true,
    definition_digest: 'd'.repeat(64),
    enabled: false,
    revision: 1,
    discovered_revision: 3,
    last_seen_at: '2026-12-18T00:00:00+00:00',
    ...overrides,
  }
}

function server(overrides: Partial<MCPServer> = {}): MCPServer {
  return {
    id: 'server-one',
    name: 'Example',
    transport: 'streamable_http',
    destination: 'https://example.com',
    allow_private_network: false,
    enabled: false,
    revision: 1,
    connection_state: 'disconnected',
    last_error_kind: '',
    has_saved_token: true,
    credential_hint: '•••• ret',
    created_at: '2026-12-18T00:00:00+00:00',
    updated_at: '2026-12-18T00:00:00+00:00',
    last_connected_at: null,
    tools: [],
    ...overrides,
  }
}

function list(servers: MCPServer[]): MCPServerList {
  return {
    servers,
    policy: 'Disabled by default. No startup network/process activity; every external tool call requires exact-plan approval.',
    supported_protocol_versions: ['2025-03-26', '2025-06-18', '2025-11-25'],
  }
}

beforeEach(() => {
  vi.mocked(api.mcpServers).mockResolvedValue(list([]))
  vi.mocked(api.createMCPServer).mockResolvedValue({ server: server() })
  vi.mocked(api.updateMCPServer).mockResolvedValue({ server: server() })
  vi.mocked(api.setMCPServerEnabled).mockResolvedValue({ server: server({ enabled: true }) })
  vi.mocked(api.connectMCPServer).mockResolvedValue({ server: server({ enabled: true }) })
  vi.mocked(api.setMCPToolPolicy).mockResolvedValue({ server: server({ enabled: true }) })
  vi.mocked(api.deleteMCPServer).mockResolvedValue({ deleted: true, id: 'server-one' })
  vi.mocked(api.mcpAudit).mockResolvedValue({ events: [], total: 0, limit: 50, offset: 0, note: 'Metadata only.' })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

describe('MCPPanel', () => {
  it('keeps discovery and execution separate and reloads on live data versions', async () => {
    vi.mocked(api.mcpServers).mockResolvedValue(list([server()]))
    const notify = vi.fn()
    const view = render(<MCPPanel notify={notify} dataVersion={0} />)
    expect(await screen.findByRole('heading', { name: 'Example' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Connect Example' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Enable Example' })).toBeEnabled()
    expect(screen.getByText(/No startup network\/process activity/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /execute/i })).not.toBeInTheDocument()
    view.rerender(<MCPPanel notify={notify} dataVersion={1} />)
    await waitFor(() => expect(api.mcpServers).toHaveBeenCalledTimes(2))
  })

  it('creates HTTP configuration with transient credentials and clears the form', async () => {
    render(<MCPPanel notify={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: /Add MCP server/i }))
    fireEvent.change(screen.getByLabelText(/Display name/i), { target: { value: 'New server' } })
    fireEvent.change(screen.getByLabelText(/Endpoint URL/i), { target: { value: 'https://example.com/mcp/private' } })
    fireEvent.change(screen.getByLabelText(/^Bearer token/i), { target: { value: 'transient-secret' } })
    fireEvent.click(screen.getByRole('button', { name: /Save disabled server/i }))
    await waitFor(() => expect(api.createMCPServer).toHaveBeenCalledWith({
      name: 'New server',
      transport: 'streamable_http',
      allow_private_network: false,
      url: 'https://example.com/mcp/private',
      token: 'transient-secret',
    }))
    fireEvent.click(screen.getByRole('button', { name: /Add MCP server/i }))
    expect(screen.getByLabelText(/^Bearer token/i)).toHaveValue('')
    expect(screen.getByLabelText(/Endpoint URL/i)).toHaveValue('')
  })

  it('requires stdio confirmation, parses exact arguments, and clears sensitive fields', async () => {
    const prompt = vi.fn(() => 'ALLOW MCP PROCESS')
    vi.stubGlobal('prompt', prompt)
    render(<MCPPanel notify={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: /Add MCP server/i }))
    fireEvent.change(screen.getByLabelText(/Display name/i), { target: { value: 'Child' } })
    fireEvent.change(screen.getByLabelText(/Transport/i), { target: { value: 'stdio' } })
    fireEvent.change(screen.getByLabelText(/Absolute executable path/i), { target: { value: '/opt/mcp/server' } })
    fireEvent.change(screen.getByLabelText(/Arguments as a JSON string array/i), { target: { value: '["--config", "secret.json"]' } })
    fireEvent.click(screen.getByRole('button', { name: /Save disabled server/i }))
    await waitFor(() => expect(api.createMCPServer).toHaveBeenCalledWith({
      name: 'Child',
      transport: 'stdio',
      allow_private_network: false,
      confirmation: 'ALLOW MCP PROCESS',
      command: '/opt/mcp/server',
      args: ['--config', 'secret.json'],
    }))
    expect(prompt).toHaveBeenCalledWith(expect.stringContaining('ALLOW MCP PROCESS'))
    fireEvent.click(screen.getByRole('button', { name: /Add MCP server/i }))
    fireEvent.change(screen.getByLabelText(/Transport/i), { target: { value: 'stdio' } })
    expect(screen.getByLabelText(/Absolute executable path/i)).toHaveValue('')
    expect(screen.getByLabelText(/Arguments as a JSON string array/i)).toHaveValue('[]')
  })

  it('uses exact revisions and confirmations for enable, connect, and per-tool allowance', async () => {
    const disabled = server()
    const enabled = server({ enabled: true, revision: 2 })
    const connected = server({ enabled: true, revision: 3, connection_state: 'connected', tools: [tool()] })
    const allowed = server({ enabled: true, revision: 3, connection_state: 'connected', tools: [tool({ enabled: true, revision: 2 })] })
    vi.mocked(api.mcpServers)
      .mockResolvedValueOnce(list([disabled]))
      .mockResolvedValueOnce(list([enabled]))
      .mockResolvedValueOnce(list([connected]))
      .mockResolvedValueOnce(list([allowed]))
    vi.stubGlobal('prompt', vi.fn((message: string) => {
      if (message.includes('ENABLE MCP')) return 'ENABLE MCP'
      if (message.includes('CONNECT MCP')) return 'CONNECT MCP'
      if (message.includes('ALLOW MCP TOOL')) return 'ALLOW MCP TOOL'
      return ''
    }))
    render(<MCPPanel notify={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Enable Example' }))
    await waitFor(() => expect(api.setMCPServerEnabled).toHaveBeenCalledWith('server-one', true, 1, 'ENABLE MCP'))
    const connect = await screen.findByRole('button', { name: 'Connect Example' })
    await waitFor(() => expect(connect).toBeEnabled())
    fireEvent.click(connect)
    await waitFor(() => expect(api.connectMCPServer).toHaveBeenCalledWith('server-one', 2, 'CONNECT MCP'))
    const allow = await screen.findByRole('button', { name: 'Allow remote_read' })
    await waitFor(() => expect(allow).toBeEnabled())
    fireEvent.click(allow)
    await waitFor(() => expect(api.setMCPToolPolicy).toHaveBeenCalledWith('server-one', 'remote_read', true, 3, 1, 'ALLOW MCP TOOL'))
    expect(screen.queryByRole('button', { name: /execute/i })).not.toBeInTheDocument()
  })

  it('omits blank edit secrets so saved values are preserved and revokes on replacement', async () => {
    vi.mocked(api.mcpServers).mockResolvedValue(list([server({ enabled: true, revision: 4 })]))
    vi.stubGlobal('prompt', vi.fn(() => 'UPDATE MCP'))
    render(<MCPPanel notify={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Edit Example' }))
    const name = screen.getByLabelText(/Display name/i)
    expect(name).toHaveValue('Example')
    expect(screen.getByLabelText(/Endpoint URL/i)).toHaveValue('')
    expect(screen.getByLabelText(/^Bearer token/i)).toHaveValue('')
    fireEvent.change(name, { target: { value: 'Renamed' } })
    fireEvent.click(screen.getByRole('button', { name: /Review replacement/i }))
    await waitFor(() => expect(api.updateMCPServer).toHaveBeenCalledWith('server-one', {
      expected_revision: 4,
      confirmation: 'UPDATE MCP',
      name: 'Renamed',
      transport: 'streamable_http',
      allow_private_network: false,
    }))
    const payload = vi.mocked(api.updateMCPServer).mock.calls[0][1]
    expect(payload).not.toHaveProperty('url')
    expect(payload).not.toHaveProperty('token')
  })

  it('reloads authoritative revoked state before showing an action error', async () => {
    const stale = server({
      enabled: true,
      revision: 4,
      connection_state: 'connected',
      tools: [tool({ enabled: true, revision: 2, discovered_revision: 4 })],
    })
    const revoked = server({ enabled: false, revision: 5, connection_state: 'disconnected', tools: [] })
    vi.mocked(api.mcpServers)
      .mockResolvedValueOnce(list([stale]))
      .mockResolvedValueOnce(list([revoked]))
    vi.mocked(api.setMCPToolPolicy).mockRejectedValue(new Error('definition_migration_required'))
    vi.stubGlobal('prompt', vi.fn(() => 'DISABLE MCP TOOL'))
    const notify = vi.fn()
    render(<MCPPanel notify={notify} />)

    fireEvent.click(await screen.findByRole('button', { name: 'Revoke remote_read' }))
    await waitFor(() => expect(notify).toHaveBeenCalledWith('definition_migration_required', 'error'))
    expect(api.mcpServers).toHaveBeenCalledTimes(2)
    expect(await screen.findByRole('button', { name: 'Enable Example' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Revoke remote_read' })).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('definition_migration_required')
    expect(screen.getByText('Revision 5')).toBeInTheDocument()
  })

  it('shows redacted audit metadata and surfaces action errors', async () => {
    vi.mocked(api.mcpServers).mockResolvedValue(list([server()]))
    vi.mocked(api.mcpAudit).mockResolvedValue({
      events: [{
        id: 1,
        server_id: 'server-one',
        server_name: 'Example',
        event: 'tool_completed',
        tool_name: 'mcp_example_remote_read_1234567890',
        remote_name: 'remote_read',
        run_id: 'run-one',
        session_id: 'session-one',
        destination: 'https://example.com',
        revision: 3,
        outcome: 'completed',
        created_at: '2026-12-18T00:00:00+00:00',
      }],
      total: 1,
      limit: 50,
      offset: 0,
      note: 'Metadata only: no arguments, results, tokens, full URLs, command lines, or raw remote errors are retained.',
    })
    vi.mocked(api.setMCPServerEnabled).mockRejectedValue(new Error('Type ENABLE MCP exactly.'))
    vi.stubGlobal('prompt', vi.fn(() => 'wrong'))
    const notify = vi.fn()
    render(<MCPPanel notify={notify} />)
    fireEvent.click(await screen.findByRole('button', { name: 'View audit for Example' }))
    expect(await screen.findByText('tool_completed')).toBeInTheDocument()
    expect(screen.getByText(/no arguments, results, tokens/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Enable Example' }))
    await waitFor(() => expect(notify).toHaveBeenCalledWith('Type ENABLE MCP exactly.', 'error'))
  })
})
