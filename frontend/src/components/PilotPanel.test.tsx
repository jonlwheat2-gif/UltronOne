// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { PilotActionLog, PilotExecutionStatus, PilotPlan, PilotSnapshot, PilotStatus, PilotWindowList } from '../types'
import PilotPanel from './PilotPanel'

vi.mock('../api', () => ({
  api: {
    pilotWindows: vi.fn(),
    inspectPilotWindow: vi.fn(),
    reviewPilotPlan: vi.fn(),
    executePilot: vi.fn(),
    approvePilotAction: vi.fn(),
    pilotActions: vi.fn(),
    stopPilot: vi.fn(),
  },
}))

const windowResult: PilotWindowList = {
  mode: 'read-only-exact-window',
  windows: [{ handle: '1001', title: 'Calculator' }],
  window_count: 1,
  truncated: false,
  read_error_count: 0,
  warnings: [],
  note: 'Exact window only.',
}

const snapshot: PilotSnapshot = {
  snapshot_id: '0123456789abcdef',
  mode: 'read-only-uia-metadata',
  window: { handle: '1001', title: 'Calculator' },
  elements: [
    { id: 1, name: 'Display is 0', type: 'Text', sensitive: false },
    { id: 2, name: 'One', type: 'Button', sensitive: false },
  ],
  element_count: 2,
  text_included: false,
  text: [],
  visited_count: 3,
  redaction_count: 0,
  read_error_count: 0,
  truncated: false,
  text_truncated: false,
  warnings: [],
  expires_in_seconds: 60,
  note: 'Untrusted metadata only.',
}

const planText = 'click #2\ndone "One"'
const reviewedPlan: PilotPlan = {
  snapshot_id: snapshot.snapshot_id,
  valid: true,
  review_state: 'reviewed_dry_run',
  execution: 'approval_required',
  plan_digest: 'a'.repeat(64),
  actions: [
    { index: 1, command: 'click', target: '#2 One', risk: 'standard', blocked: false, confirmation_required: false, detail: 'Review the exact control.' },
    { index: 2, command: 'done', target: 'One', risk: 'standard', blocked: false, confirmation_required: false, detail: 'Verify separately.' },
  ],
  errors: [],
  blocked_count: 0,
  confirmation_required: false,
  note: 'Review only; separate approval required.',
}

const baseStatus: PilotStatus = {
  state: 'partial',
  native_shell: true,
  native_available: true,
  inspection_enabled: true,
  active: false,
  input_execution: 'guarded_windows_only',
  snapshot_count: 0,
  generation: 1,
  execution: null,
  execution_retiring: false,
  emergency_stop: {
    stopped: false,
    reason: '',
    double_escape_window_seconds: 1,
    movement_threshold_pixels: 40,
    idle_timeout_seconds: 300,
    global_input_hooks_installed: false,
    global_input_hooks_failed: false,
    explicit_stop: 'available',
    double_escape: 'Available during approved input',
    physical_mouse: 'Available during approved input',
  },
  note: 'Guarded Windows Pilot; real validation pending.',
}

const emptyLog: PilotActionLog = {
  items: [], total: 0, limit: 50, offset: 0, next_offset: null, truncated: false,
  note: 'Redacted metadata only.',
}

function execution(overrides: Partial<PilotExecutionStatus> = {}): PilotExecutionStatus {
  return {
    execution_id: '0123456789abcdef',
    mode: 'strict',
    status: 'awaiting_approval',
    plan_digest: reviewedPlan.plan_digest,
    action_count: 2,
    completed_actions: 0,
    next_action_index: 1,
    current: { action: reviewedPlan.actions[0], action_digest: 'b'.repeat(64) },
    input_executed: false,
    input_attempted: false,
    global_input_hooks_installed: false,
    generation: 1,
    note: 'Verify outcomes with fresh inspection.',
    ...overrides,
  }
}

function renderPanel(enabled = true, status = baseStatus) {
  const onChanged = vi.fn(() => Promise.resolve())
  const notify = vi.fn()
  const view = (nextEnabled: boolean, nextStatus: PilotStatus) => (
    <PilotPanel status={nextStatus} enabled={nextEnabled} available onChanged={onChanged} notify={notify} />
  )
  const utils = render(view(enabled, status))
  return { ...utils, onChanged, notify, rerenderPanel: (nextEnabled: boolean, nextStatus = status) => utils.rerender(view(nextEnabled, nextStatus)) }
}

async function selectCalculator() {
  fireEvent.click(screen.getByRole('button', { name: /List visible windows/i }))
  await screen.findByRole('option', { name: /Calculator · 1001/i })
  fireEvent.change(screen.getByLabelText('Exact Pilot window'), { target: { value: '1001' } })
}

async function reviewCalculator() {
  await selectCalculator()
  fireEvent.click(screen.getByRole('button', { name: /Inspect selected/i }))
  await screen.findByText('One', { selector: '.pilot-element strong' })
  fireEvent.change(screen.getByRole('textbox', { name: /Plan commands/i }), { target: { value: planText } })
  fireEvent.click(screen.getByRole('button', { name: /Review complete plan/i }))
  await screen.findByText('REVIEWED · APPROVAL REQUIRED')
}

beforeEach(() => {
  vi.mocked(api.pilotWindows).mockResolvedValue(windowResult)
  vi.mocked(api.inspectPilotWindow).mockResolvedValue(snapshot)
  vi.mocked(api.reviewPilotPlan).mockResolvedValue(reviewedPlan)
  vi.mocked(api.pilotActions).mockResolvedValue(emptyLog)
  vi.mocked(api.stopPilot).mockResolvedValue({
    stopped: true, active: false, input_executed: false, input_attempted: false, generation: 2, note: 'Stopped.',
  })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('PilotPanel guarded execution', () => {
  it('requires complete-plan preparation and a separate digest-bound approval for every Strict action', async () => {
    vi.mocked(api.executePilot).mockResolvedValue(execution())
    vi.mocked(api.approvePilotAction)
      .mockResolvedValueOnce(execution({
        completed_actions: 1,
        next_action_index: 2,
        current: { action: reviewedPlan.actions[1], action_digest: 'c'.repeat(64) },
        input_executed: true,
        input_attempted: true,
      }))
      .mockResolvedValueOnce(execution({
        status: 'completed', completed_actions: 2, next_action_index: null, current: null,
        input_executed: true, input_attempted: true,
      }))
    const panel = renderPanel()
    await reviewCalculator()

    expect(screen.getByText('execution: approval_required')).toBeInTheDocument()
    expect(screen.getByText(/Exact target:/)).toHaveTextContent('Calculator · handle 1001')
    expect(api.approvePilotAction).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Approve complete plan & prepare Strict/i }))
    expect(api.executePilot).toHaveBeenCalledWith(snapshot.snapshot_id, planText, reviewedPlan.plan_digest, 'strict', undefined)

    const firstApproval = await screen.findByRole('button', { name: 'Approve action #1' })
    expect(api.approvePilotAction).not.toHaveBeenCalled()
    fireEvent.click(firstApproval)
    const secondApproval = await screen.findByRole('button', { name: 'Approve action #2' })
    expect(api.approvePilotAction).toHaveBeenNthCalledWith(1, '0123456789abcdef', 1, 'b'.repeat(64))
    fireEvent.click(secondApproval)

    await screen.findByText('STRICT · COMPLETED')
    expect(api.approvePilotAction).toHaveBeenNthCalledWith(2, '0123456789abcdef', 2, 'c'.repeat(64))
    expect(screen.getByRole('textbox', { name: /Plan commands/i })).toHaveValue('')
    expect(screen.getByRole('textbox', { name: /Plan commands/i })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /Approve complete plan/i })).not.toBeInTheDocument()
    expect(panel.onChanged).toHaveBeenCalled()
    expect(api.pilotActions).toHaveBeenCalledWith(50, 0, '0123456789abcdef')
  })

  it('requires the exact Autonomous phrase and never shows per-step approval prompts', async () => {
    vi.mocked(api.executePilot).mockResolvedValue(execution({
      mode: 'autonomous', status: 'completed', completed_actions: 2, next_action_index: null, current: null,
      input_executed: true, input_attempted: true,
    }))
    renderPanel()
    await reviewCalculator()
    fireEvent.click(screen.getByRole('radio', { name: /Autonomous/ }))

    const run = screen.getByRole('button', { name: /Run Autonomous plan/i })
    expect(run).toBeDisabled()
    const approval = screen.getByLabelText(/Type ENABLE AUTONOMOUS PILOT/)
    fireEvent.change(approval, { target: { value: 'yes' } })
    expect(run).toBeDisabled()
    fireEvent.change(approval, { target: { value: 'ENABLE AUTONOMOUS PILOT' } })
    expect(run).toBeEnabled()
    fireEvent.click(run)

    await screen.findByText('AUTONOMOUS · COMPLETED')
    expect(api.executePilot).toHaveBeenCalledWith(
      snapshot.snapshot_id, planText, reviewedPlan.plan_digest, 'autonomous', 'ENABLE AUTONOMOUS PILOT',
    )
    expect(api.approvePilotAction).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: /Approve action #/ })).not.toBeInTheDocument()
    expect(screen.getByText(/An input action started/)).toBeInTheDocument()
  })

  it('keeps Stop enabled during Autonomous input and ignores a stale execute response', async () => {
    let resolveExecution!: (result: PilotExecutionStatus) => void
    vi.mocked(api.executePilot).mockImplementation(() => new Promise<PilotExecutionStatus>((resolve) => {
      resolveExecution = resolve
    }))
    vi.mocked(api.stopPilot).mockResolvedValue({
      stopped: true, active: false, input_executed: false, input_attempted: true, generation: 2,
      note: 'No further action will be started; verify any in-flight input outcome.',
    })
    const panel = renderPanel()
    await reviewCalculator()
    fireEvent.click(screen.getByRole('radio', { name: /Autonomous/ }))
    fireEvent.change(screen.getByLabelText(/Type ENABLE AUTONOMOUS PILOT/), { target: { value: 'ENABLE AUTONOMOUS PILOT' } })
    fireEvent.click(screen.getByRole('button', { name: /Run Autonomous plan/i }))

    const stop = screen.getByRole('button', { name: /Stop \/ opt out/i })
    expect(stop).toBeEnabled()
    fireEvent.click(stop)
    await waitFor(() => expect(panel.notify).toHaveBeenLastCalledWith(expect.stringContaining('Input was attempted'), 'error'))
    expect(api.stopPilot).toHaveBeenCalled()

    await act(async () => {
      resolveExecution(execution({ mode: 'autonomous', status: 'completed', current: null }))
      await Promise.resolve()
    })
    expect(screen.queryByText('AUTONOMOUS · COMPLETED')).not.toBeInTheDocument()
  })

  it('paginates the redacted durable log without exposing typed text', async () => {
    vi.mocked(api.pilotActions).mockResolvedValue({
      ...emptyLog,
      total: 51,
      next_offset: 50,
      truncated: true,
      items: [{
        id: 1, execution_id: '0123456789abcdef', plan_digest: 'a'.repeat(64), mode: 'strict', action_index: 1,
        command: 'type', target: '#2 Input', risk: 'standard', status: 'executed', window_handle: '1001',
        window_title: 'Calculator', detail: 'Action returned; verify outcome.', created_at: '2026-01-01T00:00:00+00:00', completed_at: null,
      }],
    })
    renderPanel()
    fireEvent.click(screen.getByRole('button', { name: 'All runs' }))
    await screen.findByText('type · #2 Input')
    const log = screen.getByText('Pilot action log').closest('.pilot-action-log') as HTMLElement
    expect(within(log).queryByText(/12\+30=/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Older' }))
    expect(api.pilotActions).toHaveBeenLastCalledWith(50, 50, undefined)
  })
})

describe('PilotPanel active-run recovery', () => {
  it('recovers a Strict run from backend status and approves its displayed digest after reload', async () => {
    const recovered = execution()
    vi.mocked(api.approvePilotAction).mockResolvedValue(execution({
      completed_actions: 1,
      next_action_index: 2,
      current: { action: reviewedPlan.actions[1], action_digest: 'c'.repeat(64) },
      input_executed: true,
      input_attempted: true,
    }))
    renderPanel(true, {
      ...baseStatus,
      active: true,
      inspection_enabled: false,
      execution: recovered,
    })

    const approval = await screen.findByRole('button', { name: 'Approve action #1' })
    expect(screen.queryByRole('button', { name: /List visible windows/i })).not.toBeInTheDocument()
    fireEvent.click(approval)

    await screen.findByRole('button', { name: 'Approve action #2' })
    expect(api.approvePilotAction).toHaveBeenCalledWith(
      recovered.execution_id, 1, recovered.current?.action_digest,
    )
  })

  it('follows recovered Autonomous status and clears it when the backend reports no active run', async () => {
    const running = execution({
      mode: 'autonomous', status: 'running', input_attempted: true,
    })
    const panel = renderPanel(true, {
      ...baseStatus,
      active: true,
      inspection_enabled: false,
      execution: running,
    })
    expect(screen.getByText('AUTONOMOUS · RUNNING')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /List visible windows/i })).not.toBeInTheDocument()

    panel.rerenderPanel(true, {
      ...baseStatus,
      active: true,
      inspection_enabled: false,
      execution: { ...running, completed_actions: 1 },
    })
    expect(screen.getByText('1 / 2 actions returned')).toBeInTheDocument()

    panel.rerenderPanel(true, {
      ...baseStatus,
      active: false,
      inspection_enabled: false,
      execution: {
        ...running, status: 'completed', completed_actions: 2, next_action_index: null, current: null,
      },
      execution_retiring: true,
    })
    expect(screen.getByText('AUTONOMOUS · COMPLETED')).toBeInTheDocument()
    expect(screen.getByText(/Previous input is still retiring/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /List visible windows/i })).not.toBeInTheDocument()

    panel.rerenderPanel(true, { ...baseStatus, active: false, execution: null })
    expect(screen.queryByText('AUTONOMOUS · COMPLETED')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /List visible windows/i })).toBeEnabled()
  })
})

describe('PilotPanel authorization boundaries', () => {
  it('ignores an in-flight inspection after opt-out and clears it on reapproval', async () => {
    let resolveInspection!: (result: PilotSnapshot) => void
    vi.mocked(api.inspectPilotWindow).mockImplementation(() => new Promise<PilotSnapshot>((resolve) => {
      resolveInspection = resolve
    }))
    const panel = renderPanel()
    await selectCalculator()
    fireEvent.click(screen.getByRole('button', { name: /Inspect selected/i }))
    expect(api.inspectPilotWindow).toHaveBeenCalledWith('1001', 'Calculator', false)

    panel.rerenderPanel(false)
    await act(async () => {
      resolveInspection(snapshot)
      await Promise.resolve()
    })
    expect(screen.queryByText(/UNTRUSTED SNAPSHOT/i)).not.toBeInTheDocument()

    panel.rerenderPanel(true)
    expect(screen.queryByText('One', { selector: '.pilot-element strong' })).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: /Plan commands/i })).toHaveValue('')
    expect(screen.getByRole('textbox', { name: /Plan commands/i })).toBeDisabled()
  })

  it('locks inspection while an emergency stop is latched but keeps Stop and logs available', () => {
    const stopped: PilotStatus = {
      ...baseStatus,
      inspection_enabled: false,
      emergency_stop: { ...baseStatus.emergency_stop, stopped: true, reason: 'Pilot stopped after the idle timeout.' },
    }
    renderPanel(true, stopped)

    expect(screen.getByRole('status')).toHaveTextContent('Pilot stopped after the idle timeout.')
    expect(screen.queryByRole('button', { name: /List visible windows/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: /Plan commands/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Stop \/ opt out/i })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'All runs' })).toBeEnabled()
  })
})
