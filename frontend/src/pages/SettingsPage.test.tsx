// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { Settings } from '../types'
import SettingsPage from './SettingsPage'

vi.mock('../api', () => ({ api: { capabilities: vi.fn() } }))
vi.mock('../components/RuntimeConfigurationPanel', () => ({ default: () => <div data-testid="runtime-configuration" /> }))
vi.mock('../components/MCPPanel', () => ({ default: () => <div data-testid="mcp-panel" /> }))
vi.mock('../hooks/useSpeechVoices', () => ({
  useSpeechVoices: () => ({ supported: true, voices: [], loading: false }),
}))

const settings: Settings = {
  active_provider: 'demo',
  assistant_name: 'Ultron',
  user_name: 'User',
  persona: '',
  timezone: 'America/Chicago',
  auto_memory: false,
  memory_curation: false,
  memory_retrieval: false,
  self_evolution: false,
  proactive_suggestions: false,
  voice_replies: false,
  voice_push_to_talk: false,
  voice_input_language: 'en-US',
  voice_reply_voice: '',
  voice_reply_rate: 1,
  voice_reply_pitch: 1,
  provider_failover: false,
  tool_approval_mode: 'automatic',
  tool_approval_required: [],
  session_retention_days: 0,
  memory_retention_days: 0,
}

function renderPage(overrides: Partial<Settings> = {}) {
  const onSave = vi.fn().mockResolvedValue(undefined)
  render(<SettingsPage
    settings={{ ...settings, ...overrides }}
    onSave={onSave}
    onImported={vi.fn().mockResolvedValue(undefined)}
    notify={vi.fn()}
  />)
  return onSave
}

beforeEach(() => {
  vi.mocked(api.capabilities).mockResolvedValue({ capabilities: [
    { name: 'calculate', description: 'Evaluate a calculation.', parameters: {}, dynamic: false, category: 'local_read', status: 'built-in' },
    { name: 'web_search', description: 'Search the web.', parameters: {}, dynamic: false, category: 'external_search', status: 'built-in' },
  ] })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('SettingsPage tool approval policy', () => {
  it('saves additive per-tool review selections from the active registry', async () => {
    const onSave = renderPage()
    const calculate = await screen.findByRole('checkbox', { name: 'Require review for calculate' })
    expect(calculate).not.toBeChecked()
    fireEvent.click(calculate)
    expect(calculate).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: /Save changes/i }))
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      tool_approval_required: ['calculate'],
    })))
  })

  it('keeps per-tool preferences visible without implying they bypass global plan-first', async () => {
    renderPage({ tool_approval_mode: 'plan_first', tool_approval_required: ['calculate'] })
    const calculate = await screen.findByRole('checkbox', { name: 'Require review for calculate' })
    expect(calculate).toBeChecked()
    expect(calculate).toBeEnabled()
    expect(screen.getByText(/Global plan-first is on and holds every batch regardless of these selections/i)).toBeInTheDocument()
  })

  it('includes MCP management and a separate destructive clear scope', () => {
    renderPage()
    expect(screen.getByTestId('mcp-panel')).toBeInTheDocument()
    const scope = screen.getByLabelText('Data scope')
    fireEvent.change(scope, { target: { value: 'mcp' } })
    expect(scope).toHaveValue('mcp')
    expect(screen.getByText(/MCP servers, tools, audit, and saved credentials/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/Type DELETE to confirm/i)).toBeInTheDocument()
  })
})
