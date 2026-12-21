// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { api } from './api'
import type { AgentPlan, AgentRunStatus, Provider, Reminder, Session, Settings, Stats } from './types'

vi.mock('./api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./api')>()
  return {
    ...actual,
    prepareApi: vi.fn().mockResolvedValue(undefined),
    api: {
      ...actual.api,
      sessions: vi.fn(),
      providers: vi.fn(),
      settings: vi.fn(),
      stats: vi.fn(),
      events: vi.fn(),
      dueReminders: vi.fn(),
      acknowledgeReminder: vi.fn(),
      cancelReminder: vi.fn(),
      snoozeReminder: vi.fn(),
      editReminder: vi.fn(),
      messages: vi.fn(),
      agentPlans: vi.fn(),
      agentRun: vi.fn(),
      reviewAgentPlan: vi.fn(),
    },
  }
})

vi.mock('./components/CoreOrb', () => ({
  default: ({ state }: { state: string }) => <div data-testid="core-orb" data-state={state} />,
}))

const session: Session = {
  id: 'session-one', title: 'Approval recovery', created_at: '2026-12-18T00:00:00+00:00',
  updated_at: '2026-12-18T00:00:00+00:00',
}
const provider: Provider = {
  id: 'demo', name: 'Local demo', kind: 'demo', base_url: '', model: 'deterministic',
  key_hint: '', has_key: false, allow_private_network: false, local_only: true,
  enabled: true, active: true, created_at: '2026-12-18T00:00:00+00:00', demo: true,
}
const settings: Settings = {
  active_provider: 'demo', assistant_name: 'Ultron', user_name: 'User',
  persona: 'Calm, precise, quietly ambitious.', timezone: 'America/Chicago',
  auto_memory: false, memory_curation: false, memory_retrieval: true, self_evolution: true,
  proactive_suggestions: false, voice_replies: false, voice_push_to_talk: false,
  voice_input_language: 'en-US', voice_reply_voice: '', voice_reply_rate: 1,
  voice_reply_pitch: 1, provider_failover: false, tool_approval_mode: 'plan_first',
  tool_approval_required: [], session_retention_days: 0, memory_retention_days: 0,
}
const stats: Stats = {
  memory: { memories: 0, suppressions: 0, connections: 0, latest: null, trusted: 0, pending: 0, quarantined: 0, unknown: 0, recall_policy: 'trusted_only' },
  proposals: { pending: 0, active: 0, rejected: 0, archived: 0 },
  capabilities: 1, sessions: 1, runs: {}, active_provider: 'demo',
}
const plan: AgentPlan = {
  id: 'plan-one', run_id: 'run-one', session_id: session.id, status: 'pending',
  digest: 'a'.repeat(64),
  calls: [{
    id: 'call-one', name: 'record', arguments: { value: 'original' },
    digest: 'b'.repeat(64), category: 'local_write', description: 'Record an exact value.',
  }],
  call_count: 1, summary: 'I prepared one exact call.', review_reasons: ['Global plan-first'],
  skill: null, allowed_tools: null,
  created_at: '2026-12-18T00:00:00+00:00', expires_at: '2026-12-18T00:05:00+00:00',
  expires_in_seconds: 300, decided_at: null,
}

const recurringDue: Reminder = {
  id: 'reminder-one', title: 'Stretch', kind: 'reminder',
  due_at: '2026-12-19T18:00:00+00:00', created_at: '2026-12-19T17:00:00+00:00',
  status: 'due', recurrence_type: 'interval', recurrence_interval: 5,
  recurrence_unit: 'minutes', recurrence_timezone: 'UTC', revision: 2,
  last_acknowledged_at: null,
}
const recurringNext: Reminder = {
  ...recurringDue, status: 'scheduled', due_at: '2026-12-19T18:05:00+00:00',
  revision: 3, last_acknowledged_at: '2026-12-19T18:00:00+00:00',
}

function runStatus(status: AgentRunStatus['run']['status'], currentPlan: AgentPlan | null): AgentRunStatus {
  return {
    run: {
      id: 'run-one', session_id: session.id, status, provider: 'Local demo', model: 'deterministic',
      error: null, created_at: '2026-12-18T00:00:00+00:00', completed_at: null,
    },
    active: status === 'running' || status === 'awaiting_approval',
    plan: currentPlan,
  }
}

class MockWebSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  readyState = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  readonly sent: string[] = []

  constructor(readonly url: string) {
    sockets.push(this)
  }

  send(data: string) { this.sent.push(data) }
  close() { this.readyState = 3 }
}

const sockets: MockWebSocket[] = []

function emit(socket: MockWebSocket, event: Record<string, unknown>) {
  act(() => {
    socket.onmessage?.({ data: JSON.stringify(event) } as MessageEvent)
  })
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('ultron-one-session', session.id)
  sockets.length = 0
  vi.stubGlobal('WebSocket', MockWebSocket)
  Object.defineProperty(Element.prototype, 'scrollIntoView', { value: vi.fn(), writable: true })
  vi.mocked(api.sessions).mockResolvedValue({ sessions: [session] })
  vi.mocked(api.providers).mockResolvedValue({ providers: [provider], active_id: 'demo' })
  vi.mocked(api.settings).mockResolvedValue({ settings })
  vi.mocked(api.stats).mockResolvedValue(stats)
  vi.mocked(api.events).mockResolvedValue({ events: [] })
  vi.mocked(api.dueReminders).mockResolvedValue({ reminders: [], delivery: 'test' })
  vi.mocked(api.acknowledgeReminder).mockResolvedValue({ reminder: recurringNext })
  vi.mocked(api.cancelReminder).mockResolvedValue({ cancelled: true, id: recurringDue.id })
  vi.mocked(api.snoozeReminder).mockResolvedValue({ reminder: recurringNext })
  vi.mocked(api.editReminder).mockResolvedValue({ reminder: recurringNext })
  vi.mocked(api.messages).mockResolvedValue({ session, messages: [] })
  vi.mocked(api.agentPlans).mockResolvedValue({ plans: [], storage: 'process_local_expiring', note: 'test' })
  vi.mocked(api.agentRun).mockResolvedValue(runStatus('completed', null))
  vi.mocked(api.reviewAgentPlan).mockResolvedValue({ plan: { ...plan, status: 'approved' } })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('App recurring reminder reconciliation', () => {
  it('presents a newer earlier occurrence when its edit event was missed', async () => {
    const later = { ...recurringDue, title: 'Later occurrence', due_at: '2026-12-19T19:00:00+00:00', revision: 3 }
    const earlier = { ...recurringDue, title: 'Earlier occurrence', due_at: '2026-12-19T18:30:00+00:00', revision: 4 }
    let serverDue: Reminder[] = []
    vi.mocked(api.dueReminders).mockImplementation(async () => ({ reminders: serverDue, delivery: 'test' }))
    render(<App />)
    await waitFor(() => expect(sockets).toHaveLength(1))
    const socket = sockets[0]

    serverDue = [later]
    emit(socket, { type: 'reminder_due', reminder: later })
    expect(await screen.findByText('Reminder: Later occurrence')).toBeInTheDocument()
    serverDue = [earlier]
    emit(socket, { type: 'reminder_due', reminder: earlier })
    expect(await screen.findByText('Reminder: Earlier occurrence')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Acknowledge & schedule next/i })).toBeInTheDocument()

    emit(socket, { type: 'reminder_due', reminder: later })
    expect(screen.getByText('Reminder: Earlier occurrence')).toBeInTheDocument()
    expect(screen.queryByText('Reminder: Later occurrence')).not.toBeInTheDocument()
  })

  it('removes a due row after a confirmed legacy HTTP cancellation', async () => {
    let serverDue: Reminder[] = []
    vi.mocked(api.dueReminders).mockImplementation(async () => ({ reminders: serverDue, delivery: 'test' }))
    render(<App />)
    await waitFor(() => expect(sockets).toHaveLength(1))
    const socket = sockets[0]
    serverDue = [recurringDue]
    emit(socket, { type: 'reminder_due', reminder: recurringDue })
    expect(await screen.findByRole('button', { name: /Acknowledge & schedule next/i })).toBeInTheDocument()

    serverDue = []
    fireEvent.click(screen.getByRole('button', { name: `Cancel ${recurringDue.title}` }))
    await waitFor(() => expect(screen.queryByRole('button', { name: /Acknowledge & schedule next/i })).not.toBeInTheDocument())
    expect(api.cancelReminder).toHaveBeenCalledWith(recurringDue.id)
    emit(socket, { type: 'reminder_due', reminder: recurringDue })
    expect(screen.queryByRole('button', { name: /Acknowledge & schedule next/i })).not.toBeInTheDocument()
  })

  it('still applies an ID-only cancellation in a wholly legacy reminder stream', async () => {
    const legacyDue = { ...recurringDue, revision: undefined } as unknown as Reminder
    let serverDue: Reminder[] = [legacyDue]
    vi.mocked(api.dueReminders).mockImplementation(async () => ({ reminders: serverDue, delivery: 'test' }))
    render(<App />)
    await waitFor(() => expect(sockets).toHaveLength(1))
    const socket = sockets[0]

    emit(socket, { type: 'reminder_due', reminder: legacyDue })
    expect(await screen.findByRole('button', { name: /Acknowledge & schedule next/i })).toBeInTheDocument()
    serverDue = []
    emit(socket, { type: 'reminders_changed', reminder_id: legacyDue.id })
    await waitFor(() => expect(screen.queryByRole('button', { name: /Acknowledge & schedule next/i })).not.toBeInTheDocument())

    // A queued legacy retry cannot reopen the cancelled occurrence.
    emit(socket, { type: 'reminder_due', reminder: legacyDue })
    expect(screen.queryByRole('button', { name: /Acknowledge & schedule next/i })).not.toBeInTheDocument()
  })

  it('keeps monotonic occurrences authoritative across retries and a delayed legacy cancellation', async () => {
    let serverDue: Reminder[] = []
    vi.mocked(api.dueReminders).mockImplementation(async () => ({ reminders: serverDue, delivery: 'test' }))
    render(<App />)
    await waitFor(() => expect(sockets).toHaveLength(1))
    const socket = sockets[0]

    serverDue = [recurringDue]
    emit(socket, { type: 'reminder_due', reminder: recurringDue })
    expect(await screen.findByRole('button', { name: /Acknowledge & schedule next/i })).toBeInTheDocument()
    // An identical retry is the same occurrence, not another notification.
    emit(socket, { type: 'reminder_due', reminder: { ...recurringDue } })
    expect(screen.getAllByText('Reminder: Stretch')).toHaveLength(1)

    serverDue = []
    fireEvent.click(screen.getByRole('button', { name: /Acknowledge & schedule next/i }))
    expect(await screen.findByText(/Acknowledged\. Next occurrence:/)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('button', { name: /Acknowledge & schedule next/i })).not.toBeInTheDocument())
    expect(api.acknowledgeReminder).toHaveBeenCalledWith(recurringDue.id)

    // A queued pre-acknowledgment event cannot reopen the old occurrence.
    emit(socket, { type: 'reminder_due', reminder: recurringDue })
    expect(screen.queryByRole('button', { name: /Acknowledge & schedule next/i })).not.toBeInTheDocument()

    // This legacy event has no revision. It must not synthesize revision 4
    // and block the real scheduled->due transition below.
    emit(socket, { type: 'reminders_changed', reminder_id: recurringDue.id })
    const nextDue = { ...recurringNext, status: 'due' as const, revision: 4 }
    serverDue = [nextDue]
    emit(socket, { type: 'reminder_due', reminder: nextDue })
    expect(await screen.findByRole('button', { name: /Acknowledge & schedule next/i })).toBeInTheDocument()
  })
})

describe('App agent-plan recovery', () => {
  it('retries HTTP recovery and submits the exact displayed digest on approval', async () => {
    let decision: AgentPlan['status'] = 'pending'
    let runCalls = 0
    vi.mocked(api.agentPlans).mockImplementation(async () => ({
      plans: decision === 'pending' ? [plan] : [],
      storage: 'process_local_expiring', note: 'test',
    }))
    vi.mocked(api.agentRun).mockImplementation(async () => {
      runCalls += 1
      if (runCalls === 1) throw new Error('connection reset')
      const currentPlan = decision === 'pending' ? plan : { ...plan, status: decision, decided_at: '2026-12-18T00:01:00+00:00' }
      if (decision === 'pending') return runStatus('awaiting_approval', currentPlan)
      return runStatus(runCalls < 4 ? 'running' : 'completed', currentPlan)
    })
    vi.mocked(api.reviewAgentPlan).mockImplementation(async (_id, _digest, approve) => {
      decision = approve ? 'approved' : 'rejected'
      return { plan: { ...plan, status: decision, decided_at: '2026-12-18T00:01:00+00:00' } }
    })

    render(<App />)

    expect(await screen.findByRole('region', { name: 'Tool plan approval' }, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.getByLabelText('record arguments')).toHaveTextContent('"value": "original"')
    expect(runCalls).toBeGreaterThanOrEqual(2)
    expect(api.reviewAgentPlan).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: /Approve exact tool plan/i }))

    expect(await screen.findByText(/Exact plan approved\. Tool success will be reported separately/)).toBeInTheDocument()
    expect(api.reviewAgentPlan).toHaveBeenCalledWith(plan.id, plan.digest, true)
    expect(await screen.findByText('Core ready for your next directive', {}, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Tool plan approval' })).not.toBeInTheDocument()
    expect(runCalls).toBeGreaterThanOrEqual(4)
  }, 10000)

  it('shows a socket plan without auto-approval and clears it after explicit rejection', async () => {
    vi.mocked(api.reviewAgentPlan).mockResolvedValue({
      plan: { ...plan, status: 'rejected', decided_at: '2026-12-18T00:01:00+00:00' },
    })
    render(<App />)
    expect(await screen.findByText('Core ready for your next directive')).toBeInTheDocument()
    await waitFor(() => expect(sockets).toHaveLength(1))
    const socket = sockets[0]

    emit(socket, { type: 'connected' })
    emit(socket, { type: 'run_accepted', run_id: plan.run_id, session_id: session.id })
    emit(socket, { type: 'plan_pending', plan, run_id: plan.run_id, session_id: session.id })

    expect(await screen.findByRole('region', { name: 'Tool plan approval' })).toBeInTheDocument()
    expect(api.reviewAgentPlan).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Reject and stop run/i }))
    expect(await screen.findByText(/Plan rejected\. The run is stopping/)).toBeInTheDocument()
    expect(api.reviewAgentPlan).toHaveBeenCalledWith(plan.id, plan.digest, false)

    emit(socket, { type: 'run_cancelled', run_id: plan.run_id, session_id: session.id, reason: 'rejected' })
    expect(await screen.findByText('Core ready for your next directive')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Tool plan approval' })).not.toBeInTheDocument()
    expect(api.agentRun).not.toHaveBeenCalled()
  })
})
