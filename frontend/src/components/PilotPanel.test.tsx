// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { PilotPlan, PilotSnapshot, PilotStatus, PilotWindowList } from '../types'
import PilotPanel from './PilotPanel'

vi.mock('../api', () => ({
  api: {
    pilotWindows: vi.fn(),
    inspectPilotWindow: vi.fn(),
    reviewPilotPlan: vi.fn(),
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

const reviewedPlan: PilotPlan = {
  snapshot_id: snapshot.snapshot_id,
  valid: true,
  review_state: 'reviewed_dry_run',
  execution: 'not_available',
  actions: [
    { index: 1, command: 'click', target: '#2 One', risk: 'standard', blocked: false, confirmation_required: false, detail: 'Review only.' },
    { index: 2, command: 'done', target: 'One', risk: 'standard', blocked: false, confirmation_required: false, detail: 'Verify separately.' },
  ],
  errors: [],
  blocked_count: 0,
  confirmation_required: false,
  note: 'Nothing was executed.',
}

const baseStatus: PilotStatus = {
  state: 'partial',
  native_shell: true,
  native_available: true,
  inspection_enabled: true,
  active: false,
  input_execution: 'disabled',
  snapshot_count: 0,
  generation: 1,
  emergency_stop: {
    stopped: false,
    reason: '',
    double_escape_window_seconds: 1,
    movement_threshold_pixels: 40,
    idle_timeout_seconds: 300,
    global_input_hooks_installed: false,
    explicit_stop: 'available',
    double_escape: 'logic tested; global Windows hook not installed',
    physical_mouse: 'logic tested; global Windows hook not installed',
  },
  note: 'Read-only.',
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

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('PilotPanel read-only authorization boundaries', () => {
  it('reviews a complete dry run and exposes no Execute control', async () => {
    vi.mocked(api.pilotWindows).mockResolvedValue(windowResult)
    vi.mocked(api.inspectPilotWindow).mockResolvedValue(snapshot)
    vi.mocked(api.reviewPilotPlan).mockResolvedValue(reviewedPlan)
    const panel = renderPanel()

    expect(screen.queryByRole('button', { name: /^execute/i })).not.toBeInTheDocument()
    expect(screen.getByText(/Global double-Esc and physical-mouse hooks are/i)).toHaveTextContent('not installed')
    await selectCalculator()
    fireEvent.click(screen.getByRole('button', { name: /Inspect selected/i }))
    await screen.findByText('One', { selector: '.pilot-element strong' })
    fireEvent.change(screen.getByRole('textbox', { name: /Plan commands/i }), { target: { value: 'click #2\ndone "One"' } })
    fireEvent.click(screen.getByRole('button', { name: /Dry-run plan/i }))

    await screen.findByText('DRY RUN ONLY')
    expect(screen.getByText('execution: not_available')).toBeInTheDocument()
    expect(api.reviewPilotPlan).toHaveBeenCalledWith(snapshot.snapshot_id, 'click #2\ndone "One"')
    expect(panel.notify).toHaveBeenLastCalledWith('Complete plan validated as a dry run; nothing was executed.', 'success')
    expect(screen.queryByRole('button', { name: /^execute/i })).not.toBeInTheDocument()

    vi.mocked(api.reviewPilotPlan).mockResolvedValue({
      ...reviewedPlan,
      review_state: 'confirmation_required',
      confirmation_required: true,
      actions: [
        { ...reviewedPlan.actions[0], risk: 'confirmation', confirmation_required: true },
        reviewedPlan.actions[1],
      ],
    })
    fireEvent.click(screen.getByRole('button', { name: /Dry-run plan/i }))
    await screen.findByText('CONFIRMATION REQUIRED')
    expect(panel.notify).toHaveBeenLastCalledWith('Pilot plan needs attention; nothing was executed.', 'error')
  })

  it('ignores an in-flight inspection after opt-out and clears it on reapproval', async () => {
    let resolveInspection!: (result: PilotSnapshot) => void
    vi.mocked(api.pilotWindows).mockResolvedValue(windowResult)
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

  it('locks inspection while an emergency stop is latched', () => {
    const stopped: PilotStatus = {
      ...baseStatus,
      inspection_enabled: false,
      emergency_stop: { ...baseStatus.emergency_stop, stopped: true, reason: 'Pilot stopped after the idle timeout.' },
    }
    renderPanel(true, stopped)

    expect(screen.getByRole('status')).toHaveTextContent('Pilot stopped after the idle timeout.')
    expect(screen.queryByRole('button', { name: /List visible windows/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: /Plan commands/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Stop \/ clear/i })).toBeEnabled()
  })
})
