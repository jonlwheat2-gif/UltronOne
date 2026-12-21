// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { Proposal } from '../types'
import EvolutionPage from './EvolutionPage'

vi.mock('../api', () => ({
  api: {
    proposals: vi.fn(),
    createProposal: vi.fn(),
    reviseProposal: vi.fn(),
    reviewProposal: vi.fn(),
    archiveProposal: vi.fn(),
  },
}))

const activeV1: Proposal = {
  id: 'root', lineage_id: 'root', name: 'research_brief',
  description: 'Research a topic carefully.',
  instructions: 'Use only approved context and state uncertainty in the answer.',
  allowed_tools: ['memory_search'], status: 'active', source: 'manual', version: 1,
  supersedes_id: null, superseded_by_id: null,
  created_at: '2026-01-01T00:00:00+00:00', reviewed_at: '2026-01-01T00:00:00+00:00',
}

const pendingV2: Proposal = {
  ...activeV1, id: 'revision', version: 2, status: 'pending',
  description: 'Research a topic with a revised brief.',
  supersedes_id: 'root', reviewed_at: null,
  created_at: '2026-01-02T00:00:00+00:00',
}

function result(proposals: Proposal[]) {
  return {
    proposals,
    capabilities: [],
    counts: {
      pending: proposals.filter((item) => item.status === 'pending').length,
      active: proposals.filter((item) => item.status === 'active').length,
      rejected: 0,
      archived: 0,
      superseded: proposals.filter((item) => item.status === 'superseded').length,
    },
  }
}

function renderPage() {
  const onDataChange = vi.fn()
  const notify = vi.fn()
  render(<EvolutionPage dataVersion={0} onDataChange={onDataChange} notify={notify} onPrefillChat={vi.fn()} />)
  return { onDataChange, notify }
}

beforeEach(() => {
  vi.mocked(api.proposals).mockResolvedValue(result([activeV1]))
  vi.mocked(api.reviseProposal).mockResolvedValue({ proposal: pendingV2 })
  vi.mocked(api.reviewProposal).mockResolvedValue({ proposal: { ...pendingV2, status: 'active' } })
  vi.mocked(api.archiveProposal).mockResolvedValue({ proposal: { ...activeV1, status: 'archived' } })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.restoreAllMocks()
})

describe('EvolutionPage append-only revisions', () => {
  it('creates an edited pending revision with both optimistic version checks', async () => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: /New revision/i }))
    const description = screen.getByLabelText(/Short description/i)
    fireEvent.change(description, { target: { value: 'A changed description for the pending revision.' } })
    fireEvent.click(screen.getByRole('button', { name: /Create pending revision/i }))
    await waitFor(() => expect(api.reviseProposal).toHaveBeenCalledWith('root', expect.objectContaining({
      expected_version: 1,
      expected_head_version: 1,
      description: 'A changed description for the pending revision.',
    })))
  })

  it('restores an old version only as a new pending draft', async () => {
    const old = { ...activeV1, status: 'superseded' as const, superseded_by_id: 'revision' }
    const liveV2 = { ...pendingV2, status: 'active' as const }
    vi.mocked(api.proposals).mockResolvedValue(result([liveV2, old]))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Version 1: superseded' }))
    fireEvent.click(screen.getByRole('button', { name: /Restore as new draft/i }))
    await waitFor(() => expect(api.reviseProposal).toHaveBeenCalledWith('root', {
      expected_version: 1,
      expected_head_version: 2,
    }))
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining('remain live until you approve'))
  })

  it('binds approval to the exact displayed version', async () => {
    vi.mocked(api.proposals).mockResolvedValue(result([pendingV2, activeV1]))
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: /Approve & activate/i }))
    await waitFor(() => expect(api.reviewProposal).toHaveBeenCalledWith('revision', true, 2))
  })
})
