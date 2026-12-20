import { useEffect, useRef, useState } from 'react'
import { AppWindow, CheckCircle2, Eye, EyeOff, ListChecks, LoaderCircle, MousePointer2, Play, ShieldAlert, Square, Workflow } from 'lucide-react'
import { api } from '../api'
import type { PilotActionLog, PilotExecutionMode, PilotExecutionStatus, PilotPlan, PilotSnapshot, PilotStatus, PilotWindowList } from '../types'

interface PilotPanelProps {
  status: PilotStatus
  enabled: boolean
  available: boolean
  onChanged: () => Promise<void>
  notify: (message: string, kind?: 'success' | 'error') => void
}

const AUTONOMOUS_APPROVAL = 'ENABLE AUTONOMOUS PILOT'
const stateLabels: Record<PilotPlan['review_state'], string> = {
  invalid: 'INVALID PLAN',
  blocked: 'BLOCKED',
  confirmation_required: 'CONFIRMATION REQUIRED',
  reviewed_dry_run: 'REVIEWED · APPROVAL REQUIRED',
}
const finalStates = new Set(['completed', 'cancelled', 'failed'])

function reconcileExecution(
  local: PilotExecutionStatus | null,
  remote: PilotExecutionStatus | null,
  remoteActive: boolean,
): PilotExecutionStatus | null {
  if (!local) return remote
  if (!remote) return local
  if (local.execution_id !== remote.execution_id) return remoteActive ? remote : local
  if (local.completed_actions !== remote.completed_actions) {
    return local.completed_actions > remote.completed_actions ? local : remote
  }
  if (finalStates.has(local.status) && !finalStates.has(remote.status)) return local
  if (finalStates.has(remote.status) && !finalStates.has(local.status)) return remote
  // Equal-progress polls may race an approval response. Prefer the remote
  // current-action metadata without moving monotonic input-attempt flags back.
  return {
    ...remote,
    input_executed: local.input_executed || remote.input_executed,
    input_attempted: local.input_attempted || remote.input_attempted,
  }
}

/** Exact-window Windows Pilot with mandatory Strict/Autonomous guardrails. */
export default function PilotPanel({ status, enabled, available, onChanged, notify }: PilotPanelProps) {
  const [windowResult, setWindowResult] = useState<PilotWindowList | null>(null)
  const [selectedHandle, setSelectedHandle] = useState('')
  const [includeText, setIncludeText] = useState(false)
  const [snapshot, setSnapshot] = useState<PilotSnapshot | null>(null)
  const [planText, setPlanText] = useState('')
  const [plan, setPlan] = useState<PilotPlan | null>(null)
  const [mode, setMode] = useState<PilotExecutionMode>('strict')
  const [confirmation, setConfirmation] = useState('')
  const [localExecution, setExecution] = useState<PilotExecutionStatus | null>(null)
  const [actionLog, setActionLog] = useState<PilotActionLog | null>(null)
  const [logExecutionId, setLogExecutionId] = useState('')
  const [logBusy, setLogBusy] = useState(false)
  const [logError, setLogError] = useState('')
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const requestSequence = useRef(0)
  const logSequence = useRef(0)
  const stopped = status.emergency_stop.stopped
  // Status recovers a run after a reload; newer local responses win over stale
  // polls of the same run. A remote active flag also fails closed if detail is absent.
  const execution = reconcileExecution(localExecution, status.execution, status.active)
  const activeExecution = Boolean(status.active || (execution && !finalStates.has(execution.status)))
  const runInFlight = activeExecution || status.execution_retiring || busy === 'execute' || busy === 'approve'
  const canInspect = enabled && available && !stopped && !activeExecution && !status.execution_retiring && !status.emergency_stop.global_input_hooks_failed
  const selectedWindow = windowResult?.windows.find((window) => window.handle === selectedHandle)
  const hooksInstalled = Boolean(execution?.global_input_hooks_installed || status.emergency_stop.global_input_hooks_installed)

  const loadActions = async (executionId = '', offset = 0) => {
    const sequence = ++logSequence.current
    setLogBusy(true)
    setLogError('')
    try {
      const result = await api.pilotActions(50, offset, executionId || undefined)
      if (sequence !== logSequence.current) return
      setActionLog(result)
      setLogExecutionId(executionId)
    } catch (reason) {
      if (sequence !== logSequence.current) return
      setLogError(reason instanceof Error ? reason.message : 'Could not load the redacted Pilot action log.')
    } finally {
      if (sequence === logSequence.current) setLogBusy(false)
    }
  }

  useEffect(() => {
    requestSequence.current += 1
    setBusy('')
    setWindowResult(null)
    setSelectedHandle('')
    setSnapshot(null)
    setPlan(null)
    setPlanText('')
    setExecution(null)
    setConfirmation('')
    setMode('strict')
    setError('')
    if (!enabled || !available || stopped) setIncludeText(false)
    // Durable redacted logs intentionally remain visible after Stop/opt-out.
  }, [enabled, available, stopped])

  useEffect(() => () => {
    requestSequence.current += 1
    logSequence.current += 1
  }, [])

  useEffect(() => {
    if (!runInFlight) return
    const interval = window.setInterval(() => { void onChanged() }, 2000)
    return () => window.clearInterval(interval)
  }, [runInFlight, onChanged])

  const invalidateDetail = () => {
    if (activeExecution) return
    requestSequence.current += 1
    setBusy('')
    setSnapshot(null)
    setPlan(null)
    setPlanText('')
    setExecution(null)
    setConfirmation('')
    setError('')
  }

  const clearReviewAfterRun = () => {
    setSnapshot(null)
    setPlan(null)
    setPlanText('')
    setConfirmation('')
  }

  const listWindows = async () => {
    if (!canInspect || busy) return
    const sequence = ++requestSequence.current
    setBusy('windows')
    setError('')
    setWindowResult(null)
    setSelectedHandle('')
    setSnapshot(null)
    setPlan(null)
    setPlanText('')
    setExecution(null)
    try {
      const result = await api.pilotWindows()
      if (sequence !== requestSequence.current) return
      setWindowResult(result)
      notify(`Read ${result.window_count} visible window titles; no window content was inspected.`)
    } catch (reason) {
      if (sequence !== requestSequence.current) return
      const message = reason instanceof Error ? reason.message : 'Could not list Pilot windows.'
      setError(message)
      notify(message, 'error')
    } finally {
      if (sequence === requestSequence.current) setBusy('')
    }
  }

  const inspect = async () => {
    if (!canInspect || busy || !selectedWindow) return
    const sequence = ++requestSequence.current
    setBusy('inspect')
    setError('')
    setSnapshot(null)
    setPlan(null)
    setPlanText('')
    setExecution(null)
    try {
      const result = await api.inspectPilotWindow(selectedWindow.handle, selectedWindow.title, includeText)
      if (sequence !== requestSequence.current) return
      setSnapshot(result)
      notify(`Inspected ${result.element_count} untrusted UIA elements; no input was performed.`)
    } catch (reason) {
      if (sequence !== requestSequence.current) return
      const message = reason instanceof Error ? reason.message : 'Could not inspect the selected window.'
      setError(message)
      notify(message, 'error')
    } finally {
      if (sequence === requestSequence.current) setBusy('')
    }
  }

  const review = async () => {
    if (!canInspect || busy || !snapshot || !planText.trim()) return
    const sequence = ++requestSequence.current
    setBusy('plan')
    setError('')
    setPlan(null)
    setExecution(null)
    setConfirmation('')
    try {
      const result = await api.reviewPilotPlan(snapshot.snapshot_id, planText)
      if (sequence !== requestSequence.current) return
      setPlan(result)
      notify(
        result.valid ? 'Complete plan reviewed; no input was performed. Separate execution approval is required.' : 'Pilot plan needs attention; nothing was executed.',
        result.valid ? 'success' : 'error',
      )
    } catch (reason) {
      if (sequence !== requestSequence.current) return
      const message = reason instanceof Error ? reason.message : 'Could not review the Pilot plan.'
      setError(message)
      notify(message, 'error')
    } finally {
      if (sequence === requestSequence.current) setBusy('')
    }
  }

  const execute = async () => {
    if (!canInspect || busy || !snapshot || !plan?.valid || plan.snapshot_id !== snapshot.snapshot_id) return
    if (mode === 'autonomous' && confirmation !== AUTONOMOUS_APPROVAL) return
    const sequence = ++requestSequence.current
    setBusy('execute')
    setError('')
    setExecution(null)
    try {
      const result = await api.executePilot(
        snapshot.snapshot_id,
        planText,
        plan.plan_digest,
        mode,
        mode === 'autonomous' ? confirmation : undefined,
      )
      if (sequence !== requestSequence.current) return
      setExecution(result)
      void loadActions(result.execution_id, 0)
      if (finalStates.has(result.status)) {
        clearReviewAfterRun()
        void onChanged()
        notify(`Pilot ${result.status}. Input attempts are not proof of success; inspect the window again before any retry.`, result.status === 'completed' && !result.input_attempted ? 'success' : 'error')
      } else {
        notify('Complete plan approved for Strict mode. No input ran yet; approve each displayed action separately.')
      }
    } catch (reason) {
      if (sequence !== requestSequence.current) return
      const message = reason instanceof Error ? reason.message : 'Could not execute the Pilot plan.'
      setError(message)
      setExecution(null)
      clearReviewAfterRun()
      void onChanged()
      notify(`${message} Reinspect before any retry.`, 'error')
    } finally {
      if (sequence === requestSequence.current) setBusy('')
    }
  }

  const approveCurrent = async () => {
    if (!execution?.current || busy || execution.status !== 'awaiting_approval') return
    const sequence = ++requestSequence.current
    const current = execution.current
    setBusy('approve')
    setError('')
    try {
      const result = await api.approvePilotAction(execution.execution_id, current.action.index, current.action_digest)
      if (sequence !== requestSequence.current) return
      setExecution(result)
      void loadActions(result.execution_id, 0)
      if (finalStates.has(result.status)) {
        clearReviewAfterRun()
        void onChanged()
        notify(`Pilot ${result.status}. Verify the window with a fresh inspection before any retry.`, result.status === 'completed' && !result.input_attempted ? 'success' : 'error')
      } else {
        notify(`Action #${current.action.index} returned. Review and approve the next action separately; returned does not prove success.`)
      }
    } catch (reason) {
      if (sequence !== requestSequence.current) return
      const message = reason instanceof Error ? reason.message : 'Could not approve the Pilot action.'
      setError(message)
      setExecution(null)
      clearReviewAfterRun()
      void onChanged()
      notify(`${message} Reinspect before any retry.`, 'error')
    } finally {
      if (sequence === requestSequence.current) setBusy('')
    }
  }

  const stop = async () => {
    if (busy === 'stop') return
    const sequence = ++requestSequence.current
    logSequence.current += 1
    setBusy('stop')
    setLogBusy(false)
    setError('')
    try {
      const result = await api.stopPilot()
      if (sequence !== requestSequence.current) return
      setWindowResult(null)
      setSelectedHandle('')
      setSnapshot(null)
      setPlan(null)
      setPlanText('')
      setExecution(null)
      setConfirmation('')
      setIncludeText(false)
      await onChanged()
      notify(`${result.note}${result.input_attempted ? ' Input was attempted; verify its outcome.' : ''}`, result.input_attempted ? 'error' : 'success')
    } catch (reason) {
      if (sequence !== requestSequence.current) return
      const message = reason instanceof Error ? reason.message : 'Could not stop Pilot.'
      setError(message)
      notify(message, 'error')
    } finally {
      if (sequence === requestSequence.current) setBusy('')
    }
  }

  return (
    <section className="panel pilot-panel" aria-labelledby="pilot-panel-heading">
      <div className="panel-heading">
        <div><div className="eyebrow">PILOT / EXACT-WINDOW · WINDOWS ONLY</div><h3 id="pilot-panel-heading">Inspect, review, then explicitly authorize input.</h3></div>
        <span className="status-badge status-badge--partial">PARTIAL · GUARDED INPUT</span>
      </div>
      <div className="pilot-panel__boundary"><ShieldAlert size={17} /><p>Strict requires complete-plan approval plus every action. Autonomous requires typed acceptance of the exact window, complete plan, and listed risks. Sensitive fields, fresh target/foreground validation, action bounds, redacted durable logs, the 300-second watchdog, global Stop, and physical-mouse interruption <strong>cannot be disabled</strong>. No screenshots, streamed model actions, foreground stealing, or agent tools. Real Windows UIA, SendInput, hook, and interruption validation remains pending.</p></div>

      {!available && <p className="form-error">Pilot requires the supervised native Windows shell and the optional <code>uiautomation</code> package. This runtime cannot inspect windows or send input; no active-window or cross-platform fallback is attempted.</p>}
      {available && !enabled && <p className="muted-copy">Enable <strong>Pilot UI automation</strong> below with the exact phrase <code>ENABLE PILOT INSPECTION</code>. Enabling alone neither reads a window nor sends input; every plan requires separate approval.</p>}
      {stopped && <div className="pilot-panel__stopped" role="status"><Square size={14} /><span>{status.emergency_stop.reason} Re-enable Pilot with typed approval and inspect again before any retry.</span></div>}
      {status.execution_retiring && <p className="pilot-panel__warning" role="status">Previous input is still retiring. Re-enable and new runs stay blocked until its driver and global hooks have exited.</p>}
      {status.emergency_stop.global_input_hooks_failed && <div className="pilot-panel__stopped" role="alert"><ShieldAlert size={14} /><span>Windows Stop-hook fault latched. Restart the Windows runtime before enabling Pilot again; typed approval cannot clear this fault.</span></div>}
      {error && <div className="form-error" role="alert">{error}</div>}

      {canInspect && <div className="pilot-panel__workspace">
        <div className="pilot-panel__step">
          <div className="pilot-panel__step-heading"><span>01</span><div><strong>Select an exact window</strong><small>Handle + title are both required; the approved window must remain foreground.</small></div></div>
          <div className="pilot-panel__window-controls">
            <button className="secondary-button" disabled={Boolean(busy)} onClick={() => void listWindows()}>{busy === 'windows' ? <LoaderCircle className="spin" size={14} /> : <AppWindow size={14} />} List visible windows</button>
            <select aria-label="Exact Pilot window" value={selectedHandle} disabled={Boolean(busy) || !windowResult?.windows.length} onChange={(event) => { invalidateDetail(); setSelectedHandle(event.target.value) }}>
              <option value="">Select exact window…</option>
              {windowResult?.windows.map((window) => <option value={window.handle} key={window.handle}>{window.title} · {window.handle}</option>)}
            </select>
          </div>
          {windowResult && <div className="pilot-panel__metadata"><span>{windowResult.window_count} titles</span><span>{windowResult.truncated ? 'Truncated' : 'Within bounds'}</span><span>{windowResult.read_error_count} read errors</span></div>}
          {windowResult?.warnings.map((warning) => <p className="pilot-panel__warning" key={warning}>{warning}</p>)}
        </div>

        <div className="pilot-panel__step">
          <div className="pilot-panel__step-heading"><span>02</span><div><strong>Inspect named UIA metadata</strong><small>Optional visible text is separate and excluded by default.</small></div></div>
          <div className="pilot-panel__window-controls">
            <label className="checkbox-field"><input type="checkbox" checked={includeText} disabled={Boolean(busy) || !selectedWindow} onChange={(event) => { invalidateDetail(); setIncludeText(event.target.checked) }} /><span>Include bounded visible text<em>May expose screen content. Sensitive fields are hidden.</em></span></label>
            <button className="secondary-button" disabled={Boolean(busy) || !selectedWindow} onClick={() => void inspect()}>{busy === 'inspect' ? <LoaderCircle className="spin" size={14} /> : includeText ? <Eye size={14} /> : <EyeOff size={14} />} Inspect selected</button>
          </div>
        </div>

        {snapshot && <div className="pilot-snapshot">
          <div className="pilot-snapshot__heading"><div><span className="eyebrow">UNTRUSTED SNAPSHOT · TTL {snapshot.expires_in_seconds}s</span><h4>{snapshot.window.title}</h4></div><code>{snapshot.snapshot_id}</code></div>
          <div className="pilot-panel__metadata"><span>{snapshot.element_count} elements</span><span>{snapshot.visited_count} visited</span><span>{snapshot.redaction_count} redactions</span><span>{snapshot.read_error_count} read errors</span></div>
          {snapshot.warnings.map((warning) => <p className="pilot-panel__warning" key={warning}>{warning}</p>)}
          {snapshot.text_included && <div className="pilot-snapshot__text"><strong>Optional visible text · untrusted</strong>{snapshot.text.length ? <ul>{snapshot.text.map((text) => <li key={text}>{text}</li>)}</ul> : <p>No eligible text returned.</p>}</div>}
          <div className="pilot-element-grid">{snapshot.elements.map((element) => <div className={`pilot-element ${element.sensitive ? 'pilot-element--blocked' : ''}`} key={element.id}><span className="pilot-element__id">#{element.id}</span><div><strong>{element.name}</strong><small>{element.type} · untrusted screen text</small></div><span>{element.sensitive ? 'BLOCKED' : 'METADATA'}</span></div>)}</div>
          {snapshot.element_count === 0 && <p className="muted-copy">No eligible named controls were returned. This is not proof that the window is empty.</p>}
          <p className="inventory-note">{snapshot.note}</p>
        </div>}

        <div className="pilot-panel__step">
          <div className="pilot-panel__step-heading"><span>03</span><div><strong>Review the complete plan</strong><small>One command per line; final <code>done</code> required. Maximum 12 actions. Review performs no input.</small></div></div>
          <label className="field pilot-plan-field"><span>Plan commands <em>Example: click #2 · type #3 "12+30=" · press enter · wait 500 · done "42"</em></span><textarea value={planText} maxLength={4000} rows={6} disabled={Boolean(busy) || !snapshot} placeholder={'click #2\ntype #3 "12+30="\npress enter\nwait 500\ndone "42"'} onChange={(event) => { setPlanText(event.target.value); setPlan(null); setExecution(null) }} /></label>
          <button className="primary-button" disabled={Boolean(busy) || !snapshot || !planText.trim()} onClick={() => void review()}>{busy === 'plan' ? <LoaderCircle className="spin" size={14} /> : <Workflow size={14} />} Review complete plan</button>
        </div>

        {plan && <div className={`pilot-plan-result pilot-plan-result--${plan.review_state}`} aria-live="polite">
          <div className="pilot-plan-result__heading"><strong>{stateLabels[plan.review_state]}</strong><span>execution: {plan.execution}</span></div>
          {plan.errors.map((errorMessage) => <p className="form-error" key={errorMessage}>{errorMessage}</p>)}
          {plan.actions.map((action) => <div className="pilot-plan-action" key={action.index}><span>#{action.index}</span><div><strong>{action.command} · {action.target}</strong><small>{action.detail}</small></div><span className={`risk-badge risk-badge--${action.risk === 'standard' ? 'low' : action.risk === 'blocked' ? 'high' : 'medium'}`}>{action.risk}</span></div>)}
          <p className="inventory-note">{plan.note}</p>
        </div>}

        {snapshot && plan?.valid && plan.snapshot_id === snapshot.snapshot_id && <div className="pilot-panel__step pilot-execution-setup">
          <div className="pilot-panel__step-heading"><span>04</span><div><strong>Choose guarded execution</strong><small>Exact target: <strong>{snapshot.window.title}</strong> · handle <code>{snapshot.window.handle}</code> · {plan.actions.length} reviewed actions.</small></div></div>
          <div className="pilot-mode-grid" role="radiogroup" aria-label="Pilot execution mode">
            <label className={`pilot-mode ${mode === 'strict' ? 'is-selected' : ''}`}><input type="radio" name="pilot-mode" value="strict" checked={mode === 'strict'} disabled={Boolean(busy)} onChange={() => { setMode('strict'); setConfirmation(''); setExecution(null) }} /><span><strong>Strict</strong><small>Approve the complete plan now, then approve every displayed action separately. No input runs before the first action approval.</small></span></label>
            <label className={`pilot-mode ${mode === 'autonomous' ? 'is-selected' : ''}`}><input type="radio" name="pilot-mode" value="autonomous" checked={mode === 'autonomous'} disabled={Boolean(busy)} onChange={() => { setMode('autonomous'); setExecution(null) }} /><span><strong>Autonomous</strong><small>Type acceptance of this exact window, plan, and every listed risk. Repeated per-step prompts are skipped; all hard blocks and Stop remain active.</small></span></label>
          </div>
          <div className="pilot-approval-target"><span>Plan digest</span><code>{plan.plan_digest}</code><span>Risks shown above: {plan.actions.filter((action) => action.risk === 'confirmation').length} confirmation · {plan.actions.filter((action) => action.risk === 'standard').length} standard · 0 blocked</span></div>
          {mode === 'autonomous' && <label className="field pilot-autonomous-approval"><span>Type <code>{AUTONOMOUS_APPROVAL}</code> to accept the exact window, complete plan, and every listed risk</span><input value={confirmation} maxLength={64} autoComplete="off" spellCheck={false} disabled={Boolean(busy)} onChange={(event) => setConfirmation(event.target.value)} placeholder={AUTONOMOUS_APPROVAL} /></label>}
          <button className="primary-button" disabled={Boolean(busy) || (mode === 'autonomous' && confirmation !== AUTONOMOUS_APPROVAL)} onClick={() => void execute()}>{busy === 'execute' ? <LoaderCircle className="spin" size={14} /> : mode === 'strict' ? <CheckCircle2 size={14} /> : <Play size={14} />}{mode === 'strict' ? 'Approve complete plan & prepare Strict' : 'Run Autonomous plan'}</button>
        </div>}
      </div>}

      {execution && <div className={`pilot-execution-status pilot-execution-status--${execution.status} ${execution.input_attempted && finalStates.has(execution.status) ? 'pilot-execution-status--uncertain' : ''}`} aria-live="polite">
        <div className="pilot-plan-result__heading"><strong>{execution.mode.toUpperCase()} · {execution.status.replaceAll('_', ' ').toUpperCase()}</strong><span>run {execution.execution_id}</span></div>
        <div className="pilot-panel__metadata"><span>{execution.completed_actions} / {execution.action_count} actions returned</span><span>input attempted: {execution.input_attempted ? 'YES · verify outcome' : 'no'}</span><span>global hooks: {hooksInstalled ? 'installed' : 'not installed'}</span></div>
        {execution.input_attempted && <p className="pilot-panel__warning">An input action started. A returned or completed status is not proof of the desired outcome; verify with a fresh inspection.</p>}
        {execution.current && execution.status === 'awaiting_approval' && <div className="pilot-current-action">
          <span className="eyebrow">STRICT PER-ACTION APPROVAL · #{execution.current.action.index}</span>
          <strong>{execution.current.action.command} · {execution.current.action.target}</strong>
          <p>{execution.current.action.detail}</p>
          <span className={`risk-badge risk-badge--${execution.current.action.risk === 'standard' ? 'low' : 'medium'}`}>{execution.current.action.risk}</span>
          <code>action digest {execution.current.action_digest}</code>
          <button className="primary-button" disabled={Boolean(busy)} onClick={() => void approveCurrent()}>{busy === 'approve' ? <LoaderCircle className="spin" size={14} /> : <CheckCircle2 size={14} />} Approve action #{execution.current.action.index}</button>
        </div>}
        {execution.status === 'running' && <p className="muted-copy"><LoaderCircle className="spin" size={13} /> Approved work is in flight. Stop remains available; no further action will be started after Stop.</p>}
        {finalStates.has(execution.status) && <p className="inventory-note">{execution.note} The reviewed snapshot has been invalidated; inspect again before any retry.</p>}
      </div>}

      <div className="pilot-action-log">
        <div className="pilot-plan-result__heading"><div><span className="eyebrow">DURABLE · REDACTED METADATA</span><strong>Pilot action log</strong></div><ListChecks size={17} /></div>
        <div className="pilot-action-log__controls">
          <button className="secondary-button" disabled={logBusy} onClick={() => void loadActions('', 0)}>{logBusy ? <LoaderCircle className="spin" size={13} /> : <ListChecks size={13} />} All runs</button>
          <button className="secondary-button" disabled={logBusy || !execution} onClick={() => void loadActions(execution?.execution_id, 0)}>This run</button>
          <span>{actionLog ? `${actionLog.total} rows${logExecutionId ? ` · filtered run ${logExecutionId}` : ''}` : 'Load the local audit trail; Stop does not erase it.'}</span>
        </div>
        {logError && <p className="form-error" role="alert">{logError}</p>}
        {actionLog && <>
          <div className="pilot-action-log__table">{actionLog.items.length ? actionLog.items.map((item) => <div className="pilot-action-log__row" key={item.id}><span>#{item.action_index}</span><div><strong>{item.command} · {item.target}</strong><small>{item.window_title} · {item.mode} · {item.risk}</small><p>{item.detail}</p></div><span className={`risk-badge risk-badge--${['failed', 'uncertain', 'cancelled', 'completed_after_stop'].includes(item.status) ? 'high' : item.status === 'executed' ? 'low' : 'medium'}`}>{item.status}</span><time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString()}</time></div>) : <p className="muted-copy">No redacted action rows match this view.</p>}</div>
          <div className="pilot-action-log__pagination"><button className="secondary-button" disabled={logBusy || actionLog.offset === 0} onClick={() => void loadActions(logExecutionId, Math.max(0, actionLog.offset - actionLog.limit))}>Newer</button><span>Offset {actionLog.offset} · page maximum 100</span><button className="secondary-button" disabled={logBusy || actionLog.next_offset === null} onClick={() => void loadActions(logExecutionId, actionLog.next_offset ?? 0)}>Older</button></div>
          <p className="inventory-note">{actionLog.note} Bounded to 5,000 rows; Clear activity or full reset explicitly removes them. Logs are local-only and excluded from export/import.</p>
        </>}
      </div>

      <div className="pilot-panel__footer"><span><MousePointer2 size={13} /> Input: <strong>guarded Windows only</strong> · real hardware validation pending · Stop stays available during input</span><button className="secondary-button pilot-panel__stop" disabled={busy === 'stop'} onClick={() => void stop()}>{busy === 'stop' ? <LoaderCircle className="spin" size={14} /> : <Square size={13} />} Stop / opt out</button></div>
    </section>
  )
}
