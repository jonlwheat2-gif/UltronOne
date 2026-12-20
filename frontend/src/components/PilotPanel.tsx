import { useEffect, useRef, useState } from 'react'
import { AppWindow, Eye, EyeOff, LoaderCircle, MousePointer2, ShieldAlert, Square, Workflow } from 'lucide-react'
import { api } from '../api'
import type { PilotPlan, PilotSnapshot, PilotStatus, PilotWindowList } from '../types'

interface PilotPanelProps {
  status: PilotStatus
  enabled: boolean
  available: boolean
  onChanged: () => Promise<void>
  notify: (message: string, kind?: 'success' | 'error') => void
}

const stateLabels = {
  invalid: 'INVALID PLAN',
  blocked: 'BLOCKED',
  confirmation_required: 'CONFIRMATION REQUIRED',
  reviewed_dry_run: 'DRY RUN ONLY',
}

/** Explicit exact-window inspection and complete-plan review; never executes input. */
export default function PilotPanel({ status, enabled, available, onChanged, notify }: PilotPanelProps) {
  const [windowResult, setWindowResult] = useState<PilotWindowList | null>(null)
  const [selectedHandle, setSelectedHandle] = useState('')
  const [includeText, setIncludeText] = useState(false)
  const [snapshot, setSnapshot] = useState<PilotSnapshot | null>(null)
  const [planText, setPlanText] = useState('')
  const [plan, setPlan] = useState<PilotPlan | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const requestSequence = useRef(0)
  const stopped = status.emergency_stop.stopped
  const canInspect = enabled && available && !stopped
  const selectedWindow = windowResult?.windows.find((window) => window.handle === selectedHandle)

  useEffect(() => {
    requestSequence.current += 1
    setBusy('')
    setWindowResult(null)
    setSelectedHandle('')
    setSnapshot(null)
    setPlan(null)
    setError('')
    if (!enabled || !available || stopped) {
      setIncludeText(false)
      setPlanText('')
    }
  }, [enabled, available, stopped])

  useEffect(() => () => { requestSequence.current += 1 }, [])

  const invalidateDetail = () => {
    requestSequence.current += 1
    setBusy('')
    setSnapshot(null)
    setPlan(null)
    setPlanText('')
    setError('')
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
    try {
      const result = await api.reviewPilotPlan(snapshot.snapshot_id, planText)
      if (sequence !== requestSequence.current) return
      setPlan(result)
      notify(
        result.review_state === 'reviewed_dry_run' ? 'Complete plan validated as a dry run; nothing was executed.' : 'Pilot plan needs attention; nothing was executed.',
        result.review_state === 'reviewed_dry_run' ? 'success' : 'error',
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

  const stop = async () => {
    if (busy === 'stop') return
    const sequence = ++requestSequence.current
    setBusy('stop')
    setError('')
    try {
      const result = await api.stopPilot()
      if (sequence !== requestSequence.current) return
      setWindowResult(null)
      setSelectedHandle('')
      setSnapshot(null)
      setPlan(null)
      setPlanText('')
      setIncludeText(false)
      await onChanged()
      notify(result.note)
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
        <div><div className="eyebrow">PILOT / EXACT-WINDOW · READ-ONLY</div><h3 id="pilot-panel-heading">Inspect, then review a complete plan.</h3></div>
        <span className="status-badge status-badge--partial">PARTIAL · NO INPUT</span>
      </div>
      <div className="pilot-panel__boundary"><ShieldAlert size={17} /><p>OpenUltron-style numbered controls and command review, with no streamed execution. No screenshots, coordinates, saved snapshots, model calls, mouse/keyboard actions, or agent tools. Global double-Esc and physical-mouse hooks are <strong>not installed</strong>.</p></div>

      {!available && <p className="form-error">Window inspection requires the supervised native Windows shell and the optional <code>uiautomation</code> package. This runtime cannot inspect windows; no active-window or cross-platform fallback is attempted.</p>}
      {available && !enabled && <p className="muted-copy">Enable <strong>Pilot UI automation</strong> below with the exact phrase <code>ENABLE PILOT INSPECTION</code>. Enabling alone does not read a window.</p>}
      {stopped && <div className="pilot-panel__stopped" role="status"><Square size={14} /><span>{status.emergency_stop.reason} Re-enable Pilot with typed approval before inspecting again.</span></div>}
      {error && <div className="form-error" role="alert">{error}</div>}

      {canInspect && <div className="pilot-panel__workspace">
        <div className="pilot-panel__step">
          <div className="pilot-panel__step-heading"><span>01</span><div><strong>Select an exact window</strong><small>Handle + title are both required; no foreground-window fallback.</small></div></div>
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
          <div className="pilot-panel__step-heading"><span>03</span><div><strong>Review a complete dry-run plan</strong><small>One command per line; final <code>done</code> required. Maximum 12 actions.</small></div></div>
          <label className="field pilot-plan-field"><span>Plan commands <em>Example: click #2 · type #3 "12+30=" · press enter · wait 500 · done "42"</em></span><textarea value={planText} maxLength={4000} rows={6} disabled={Boolean(busy) || !snapshot} placeholder={'click #2\ntype #3 "12+30="\npress enter\nwait 500\ndone "42"'} onChange={(event) => { setPlanText(event.target.value); setPlan(null) }} /></label>
          <button className="primary-button" disabled={Boolean(busy) || !snapshot || !planText.trim()} onClick={() => void review()}>{busy === 'plan' ? <LoaderCircle className="spin" size={14} /> : <Workflow size={14} />} Dry-run plan</button>
        </div>

        {plan && <div className={`pilot-plan-result pilot-plan-result--${plan.review_state}`} aria-live="polite">
          <div className="pilot-plan-result__heading"><strong>{stateLabels[plan.review_state]}</strong><span>execution: {plan.execution}</span></div>
          {plan.errors.map((errorMessage) => <p className="form-error" key={errorMessage}>{errorMessage}</p>)}
          {plan.actions.map((action) => <div className="pilot-plan-action" key={action.index}><span>#{action.index}</span><div><strong>{action.command} · {action.target}</strong><small>{action.detail}</small></div><span className={`risk-badge risk-badge--${action.risk === 'standard' ? 'low' : action.risk === 'blocked' ? 'high' : 'medium'}`}>{action.risk}</span></div>)}
          <p className="inventory-note">{plan.note}</p>
        </div>}
      </div>}

      <div className="pilot-panel__footer"><span><MousePointer2 size={13} /> Input execution: <strong>disabled</strong> · explicit Stop invalidates pending work</span><button className="secondary-button pilot-panel__stop" disabled={busy === 'stop'} onClick={() => void stop()}>{busy === 'stop' ? <LoaderCircle className="spin" size={14} /> : <Square size={13} />} Stop / clear</button></div>
    </section>
  )
}
