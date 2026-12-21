// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type {
  AgentRunHistoryDetail,
  AgentRunHistoryList,
  AgentRunHistorySummary,
} from '../types'
import RunsPage from './RunsPage'

vi.mock('../api', () => ({
  api: {
    agentRuns: vi.fn(),
    agentRunHistory: vi.fn(),
  },
}))

function makeRun(overrides: Partial<AgentRunHistorySummary> = {}): AgentRunHistorySummary {
  return {
    id: 'run-finished-0002',
    session_id: 'session-finished',
    status: 'completed',
    provider: 'Local demo',
    model: 'deterministic',
    created_at: '2026-01-01T00:00:00+00:00',
    completed_at: '2026-01-01T00:00:01+00:00',
    active: false,
    journal_entries: 0,
    error_kind: null,
    ...overrides,
  }
}

const activeRun = makeRun({
  id: 'run-active-0001',
  session_id: 'session-active',
  status: 'running',
  completed_at: null,
  active: true,
  journal_entries: 2,
})
const finishedRun = makeRun()

function makeDetail(run: AgentRunHistorySummary): AgentRunHistoryDetail {
  return {
    run,
    journal: [],
    tools: [],
    journal_available: false,
    journal_truncated: false,
    counts_complete: false,
    invalid_journal_entries: 0,
    note: 'Metadata only.',
  }
}

function makeList(runs: AgentRunHistorySummary[], offset = 0): AgentRunHistoryList {
  return {
    runs,
    total: 30,
    limit: 25,
    offset,
    has_more: offset === 0,
    journal_limit: 5000,
    run_journal_limit: 100,
    note: 'Metadata only.',
  }
}

function renderPage() {
  const notify = vi.fn()
  render(<RunsPage dataVersion={0} activeRun={null} notify={notify} />)
  return { notify }
}

beforeEach(() => {
  vi.mocked(api.agentRuns).mockImplementation(async (limit = 50, offset = 0) => (
    makeList(offset === 0 ? [activeRun, finishedRun] : [makeRun({ id: 'run-older-0003' })], offset)
  ))
  vi.mocked(api.agentRunHistory).mockImplementation(async (runId) => {
    const run = [activeRun, finishedRun].find((item) => item.id === runId) || makeRun({ id: runId })
    return makeDetail(run)
  })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.restoreAllMocks()
})

describe('RunsPage metadata-only history', () => {
  it('renders explicit journal fields without raw errors, arguments, retry, or resume', async () => {
    const failed = makeRun({
      id: 'run-failed-0001',
      status: 'failed',
      error_kind: 'provider',
      journal_entries: 3,
    })
    const detail = makeDetail(failed)
    detail.journal_available = true
    detail.counts_complete = true
    detail.journal = [
      {
        id: 1,
        kind: 'approval_requested',
        title: 'Exact tool plan awaiting approval',
        created_at: '2026-01-01T00:00:00+00:00',
        data: { call_count: 1, tool_names: ['record'] },
      },
      {
        id: 2,
        kind: 'tool_started',
        title: 'Tool execution started',
        created_at: '2026-01-01T00:00:01+00:00',
        data: { tool: 'record' },
      },
      {
        id: 3,
        kind: 'run_failed',
        title: 'Run failed',
        created_at: '2026-01-01T00:00:02+00:00',
        data: { error_kind: 'provider' },
      },
    ]
    detail.tools = [{
      name: 'record', started: 1, completed: 0, failed: 0, in_progress: 0, outcome_unknown: 1,
    }]
    const damaged = JSON.parse(JSON.stringify(detail))
    damaged.run.error = 'raw-error-secret'
    damaged.journal[0].data.arguments = { value: 'private-argument' }
    damaged.journal[0].detail = 'private-raw-journal'
    vi.mocked(api.agentRuns).mockResolvedValue(makeList([failed]))
    vi.mocked(api.agentRunHistory).mockResolvedValue(damaged)

    renderPage()

    expect(await screen.findByText('Exact tool plan awaiting approval')).toBeInTheDocument()
    expect(screen.getByText(/record · start recorded; finish not implied/)).toBeInTheDocument()
    expect(screen.queryByText(/outcome pending/)).not.toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Tool event counts' })).toBeInTheDocument()
    expect(screen.getByText(/Outcome unknown:/)).toBeInTheDocument()
    expect(screen.queryByText(/raw-error-secret/)).not.toBeInTheDocument()
    expect(screen.queryByText(/private-argument/)).not.toBeInTheDocument()
    expect(screen.queryByText(/private-raw-journal/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /retry|resume/i })).not.toBeInTheDocument()
  })

  it('does not fabricate a journal for an older run', async () => {
    vi.mocked(api.agentRuns).mockResolvedValue(makeList([finishedRun]))
    vi.mocked(api.agentRunHistory).mockResolvedValue(makeDetail(finishedRun))
    renderPage()

    expect(await screen.findByText(/No readable lifecycle journal/)).toBeInTheDocument()
    expect(screen.getByText(/older run, retention pruning, or missing best-effort journal writes/)).toBeInTheDocument()
    expect(screen.getByText('No readable journal entries.')).toBeInTheDocument()
    expect(screen.getByText(/Tool counts are unavailable because no readable lifecycle journal/)).toBeInTheDocument()
    expect(screen.queryByText('Run started')).not.toBeInTheDocument()
  })

  it('labels retention and unreadable entries as incomplete counts', async () => {
    const detail = makeDetail(finishedRun)
    detail.journal_available = true
    detail.journal_truncated = true
    detail.counts_complete = false
    detail.invalid_journal_entries = 2
    vi.mocked(api.agentRuns).mockResolvedValue(makeList([finishedRun]))
    vi.mocked(api.agentRunHistory).mockResolvedValue(detail)
    renderPage()

    expect(await screen.findByText(/Retention limits may have removed older entries/)).toBeInTheDocument()
    expect(screen.getByText(/2 unreadable journal entries were omitted/)).toBeInTheDocument()
    expect(screen.getByText(/Counts have a known retention or readability gap/)).toBeInTheDocument()
  })

  it('filters only the bounded page and requests the next offset', async () => {
    renderPage()
    expect(screen.getByRole('group', { name: 'Filter current page by status' })).toBeInTheDocument()
    expect(screen.getByText(/Status filters apply only to the current 25-run page/)).toBeInTheDocument()
    expect(screen.getByText(/pagination totals include all runs/)).toBeInTheDocument()
    const activeButton = await screen.findByRole('button', { name: /Inspect run run-active/ })
    const finishedButton = screen.getByRole('button', { name: /Inspect run run-finished/ })

    fireEvent.click(screen.getByRole('button', { name: 'Active' }))
    expect(activeButton).toBeInTheDocument()
    expect(finishedButton).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'All' }))
    expect(screen.getByRole('button', { name: /Inspect run run-finished/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Next run page' }))
    await waitFor(() => expect(api.agentRuns).toHaveBeenLastCalledWith(25, 25))
    expect(await screen.findByRole('button', { name: /Inspect run run-older/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Previous run page' })).toBeEnabled()
  })
})
