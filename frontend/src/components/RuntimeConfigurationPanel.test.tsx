// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { RuntimeConfiguration } from '../types'
import RuntimeConfigurationPanel from './RuntimeConfigurationPanel'

vi.mock('../api', () => ({ api: { runtimeConfiguration: vi.fn() } }))

const configuration: RuntimeConfiguration = {
  listener: { host: '127.0.0.1', port: 8765, loopback: true },
  frontend: { development_port: 5173, preview_port: 4173 },
  storage: {
    data_dir: '/tmp/ultron-test/data',
    database_path: '/tmp/ultron-test/data/ultron.db',
    workspace_dir: '/tmp/ultron-test/workspace',
    schema_version: 6,
  },
  security: {
    api_token_configured: true,
    master_key_source: 'environment',
    allowed_hosts: [],
    cors_origins: ['http://localhost:5173'],
    api_docs_enabled: false,
  },
  runtime: {
    native_shell: false,
    timezone: 'America/Chicago',
    active_provider: 'demo',
    provider_failover: false,
    configured_provider_count: 0,
  },
  checks: [
    { id: 'listener', label: 'Listener boundary', status: 'ready', detail: 'The backend is bound to loopback.' },
    { id: 'provider', label: 'Model provider', status: 'info', detail: 'The deterministic local demo is active.' },
  ],
  note: 'Read-only process-start diagnostics. Secrets are never returned.',
}

beforeEach(() => {
  vi.mocked(api.runtimeConfiguration).mockResolvedValue(configuration)
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('RuntimeConfigurationPanel', () => {
  it('shows effective non-secret state and never renders credential values', async () => {
    render(<RuntimeConfigurationPanel />)
    expect(await screen.findByText('127.0.0.1:8765')).toBeInTheDocument()
    expect(screen.getByText('Loopback')).toBeInTheDocument()
    expect(screen.getByText('Configured · value hidden')).toBeInTheDocument()
    expect(screen.getByText('External environment · value hidden')).toBeInTheDocument()
    expect(screen.getByText('The deterministic local demo is active.')).toBeInTheDocument()
    expect(screen.getByText(/API tokens, master keys, and provider credentials are never returned/)).toBeInTheDocument()
    expect(screen.queryByText(/super-secret-token|super-secret-master-key/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('Effective non-secret settings'))
    expect(screen.getByText('Effective non-secret settings').closest('details')).toHaveAttribute('open')
    expect(screen.getByText('/tmp/ultron-test/data/ultron.db')).toBeInTheDocument()
  })

  it('shows transport errors and retries without claiming configuration is healthy', async () => {
    vi.mocked(api.runtimeConfiguration)
      .mockRejectedValueOnce(new Error('Runtime diagnostic unavailable'))
      .mockResolvedValueOnce(configuration)
    render(<RuntimeConfigurationPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Runtime diagnostic unavailable')
    expect(screen.queryByText('Listener boundary')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Listener boundary')).toBeInTheDocument()
    expect(api.runtimeConfiguration).toHaveBeenCalledTimes(2)
  })
})
