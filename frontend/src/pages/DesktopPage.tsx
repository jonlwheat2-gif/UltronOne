import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AppWindow,
  Bell,
  Check,
  ChevronRight,
  Clock3,
  CloudSun,
  Cpu,
  GalleryVerticalEnd,
  LoaderCircle,
  Mic,
  Pencil,
  Monitor,
  MousePointer2,
  Play,
  Plus,
  Search,
  ShieldAlert,
  ShieldCheck,
  Timer,
  Trash2,
  Zap,
} from 'lucide-react'
import { api } from '../api'
import GitInspectorPanel from '../components/GitInspectorPanel'
import NetworkInventoryPanel from '../components/NetworkInventoryPanel'
import PilotPanel from '../components/PilotPanel'
import ReminderRecurrenceFields from '../components/ReminderRecurrenceFields'
import { isNativeShell, nativeInvoke } from '../native'
import {
  defaultReminderRecurrence,
  describeReminderRecurrence,
  isRecurringReminder,
  reminderDueInputToApi,
  reminderEditDueInput,
  reminderRecurrenceInput,
} from '../reminderUtils'
import type { DesktopStatus, NativeRuntimeStatus, Reminder, ReminderRecurrenceInput } from '../types'

interface DesktopPageProps {
  dataVersion: number
  onDataChange: () => void
  notify: (message: string, kind?: 'success' | 'error') => void
}

const formatBytes = (value: number) => `${(value / 1024 ** 3).toFixed(1)} GB`
const nextHourLocal = () => {
  const date = new Date(Date.now() + 60 * 60 * 1000)
  date.setMinutes(0, 0, 0)
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 16)
}

const FEATURE_APPROVAL_PHRASES: Record<string, string> = {
  'network-auditor': 'ENABLE NETWORK INVENTORY',
  'git-sentinel': 'ENABLE GIT INSPECTION',
  pilot: 'ENABLE PILOT INSPECTION',
}

export default function DesktopPage({ dataVersion, onDataChange, notify }: DesktopPageProps) {
  const [status, setStatus] = useState<DesktopStatus | null>(null)
  const [system, setSystem] = useState<any>(null)
  const [reminders, setReminders] = useState<Reminder[]>([])
  const [filter, setFilter] = useState<'all' | 'ready' | 'partial' | 'planned' | 'enabled'>('all')
  const [category, setCategory] = useState('All')
  const [query, setQuery] = useState('')
  const [busyId, setBusyId] = useState('')
  const [alias, setAlias] = useState('notepad')
  const [location, setLocation] = useState('Denham Springs, Louisiana')
  const [weather, setWeather] = useState<any>(null)
  const [timerSeconds, setTimerSeconds] = useState(300)
  const [timerLabel, setTimerLabel] = useState('Focus break')
  const [reminderTitle, setReminderTitle] = useState('')
  const [reminderDue, setReminderDue] = useState(nextHourLocal)
  const [reminderRecurrence, setReminderRecurrence] = useState<ReminderRecurrenceInput>(() => defaultReminderRecurrence())
  const [autostart, setAutostart] = useState(false)
  const [nativeStatus, setNativeStatus] = useState<NativeRuntimeStatus | null>(null)
  const [editingReminderId, setEditingReminderId] = useState('')
  const [editTitle, setEditTitle] = useState('')
  const [editDue, setEditDue] = useState('')
  const [editRecurrence, setEditRecurrence] = useState<ReminderRecurrenceInput>(() => defaultReminderRecurrence())
  const [inventoryBusy, setInventoryBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const [desktopStatus, reminderResult] = await Promise.all([api.desktopStatus(), api.reminders()])
      setStatus(desktopStatus)
      setReminders(reminderResult.reminders)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load Desktop status.', 'error')
    }
  }, [notify])

  const refreshSystem = useCallback(async () => {
    try {
      setSystem(await api.desktopSystem())
    } catch {
      // The next interval retries; avoid toast spam for a transient local error.
    }
  }, [])

  useEffect(() => { void load() }, [load, dataVersion])
  useEffect(() => {
    if (!isNativeShell()) return
    const refreshNative = async () => {
      try {
        const [runtime, launchAtLogin] = await Promise.all([
          nativeInvoke<NativeRuntimeStatus>('runtime_status'),
          nativeInvoke<boolean>('autostart_status'),
        ])
        setNativeStatus(runtime)
        setAutostart(launchAtLogin)
      } catch {
        // Native diagnostics retry with the system telemetry interval.
      }
    }
    void refreshNative()
    const interval = window.setInterval(() => void refreshNative(), 5000)
    return () => window.clearInterval(interval)
  }, [])
  useEffect(() => {
    void refreshSystem()
    const interval = window.setInterval(() => void refreshSystem(), 5000)
    return () => window.clearInterval(interval)
  }, [refreshSystem, dataVersion])

  const categories = useMemo(() => ['All', ...Array.from(new Set(status?.features.map((feature) => feature.category) || [])).sort()], [status])
  const features = useMemo(() => (status?.features || []).filter((feature) => {
    if (filter === 'enabled' && !feature.enabled) return false
    if (['ready', 'partial', 'planned'].includes(filter) && feature.status !== filter) return false
    if (category !== 'All' && feature.category !== category) return false
    const haystack = `${feature.name} ${feature.id} ${feature.description}`.toLowerCase()
    return !query || haystack.includes(query.toLowerCase())
  }), [status, filter, category, query])

  const featureEnabled = (id: string) => Boolean(status?.features.find((feature) => feature.id === id)?.enabled)
  const featureControllable = (id: string) => Boolean(status?.features.find((feature) => feature.id === id)?.controllable)

  const toggleFeature = async (id: string, enabled: boolean, risk: string, name: string) => {
    if (enabled && ['high', 'privacy'].includes(risk) && !window.confirm(`Enable ${name}? This may expose sensitive local context. You can disable it at any time.`)) return
    const approvalPhrase = enabled ? FEATURE_APPROVAL_PHRASES[id] : undefined
    let confirmation: string | undefined
    if (approvalPhrase) {
      const entered = window.prompt(`Type ${approvalPhrase} to enable ${name}. This does not start collection or input; each use requires a separate explicit action.`)
      if (entered !== approvalPhrase) return
      confirmation = entered
    }
    setBusyId(id)
    try {
      await api.setDesktopFeature(id, enabled, confirmation)
      notify(`${name} ${enabled ? 'enabled' : 'disabled'}.`)
      onDataChange()
      await load()
      await refreshSystem()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not update feature.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const launchApp = async () => {
    if (!window.confirm(`Launch ${alias} using its fixed application alias?`)) return
    setBusyId('open-app')
    try {
      const result = await api.openApp(alias)
      notify(`${alias} launched · PID ${result.pid}`)
      onDataChange()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not launch app.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const getWeather = async () => {
    setBusyId('weather')
    try {
      const result = await api.weather(location)
      setWeather(result.weather)
      notify('Weather updated from Open-Meteo.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Weather request failed.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const startTimer = async () => {
    setBusyId('timer')
    try {
      await api.createTimer(timerSeconds, timerLabel)
      notify(`Timer set for ${timerSeconds} seconds.`)
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not start timer.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const createReminder = async () => {
    if (!reminderTitle.trim()) return
    setBusyId('reminder')
    try {
      await api.createReminder(reminderTitle.trim(), reminderDueInputToApi(reminderDue, reminderRecurrence), reminderRecurrence)
      setReminderTitle('')
      setReminderRecurrence(defaultReminderRecurrence())
      notify(reminderRecurrence.type === 'none' ? 'Reminder saved locally.' : 'Recurring reminder saved locally; missed occurrences will coalesce.')
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not create reminder.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const cancelReminder = async (id: string) => {
    setBusyId(id)
    try {
      const result = await api.cancelReminder(id)
      setReminders((current) => current.map((item) => item.id === id ? result.reminder || { ...item, status: 'cancelled' as const } : item))
      notify('Reminder cancelled.')
      onDataChange()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not cancel reminder.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const beginEditReminder = (item: Reminder) => {
    setEditingReminderId(item.id)
    setEditTitle(item.title)
    setEditDue(reminderEditDueInput(item, Date.now(), isRecurringReminder(item) ? item.recurrence_timezone : undefined))
    setEditRecurrence(reminderRecurrenceInput(item))
  }

  const saveReminderEdit = async (id: string) => {
    setBusyId(id)
    try {
      const result = await api.editReminder(id, editTitle.trim(), reminderDueInputToApi(editDue, editRecurrence), editRecurrence)
      setReminders((current) => current.map((item) => item.id === id ? result.reminder : item))
      setEditingReminderId('')
      notify('Reminder updated.')
      onDataChange()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not edit reminder.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const snoozeReminder = async (id: string, minutes: number) => {
    setBusyId(id)
    try {
      const result = await api.snoozeReminder(id, minutes)
      setReminders((current) => current.map((item) => item.id === id ? result.reminder : item))
      notify(`Reminder snoozed for ${minutes} minutes.`)
      onDataChange()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not snooze reminder.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const acknowledgeReminder = async (id: string) => {
    setBusyId(id)
    try {
      const result = await api.acknowledgeReminder(id)
      setReminders((current) => current.map((item) => item.id === id ? result.reminder : item))
      notify(isRecurringReminder(result.reminder) && result.reminder.status === 'scheduled'
        ? `Acknowledged. Next occurrence: ${new Date(result.reminder.due_at).toLocaleString()}.`
        : 'Reminder marked delivered after your acknowledgment.')
      onDataChange()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not acknowledge reminder.', 'error')
    } finally {
      setBusyId('')
    }
  }

  const nativeAction = async (command: 'toggle_hud' | 'set_autostart') => {
    try {
      if (command === 'set_autostart') {
        const enabled = await nativeInvoke<boolean>(command, { enabled: !autostart })
        setAutostart(enabled)
        notify(`Autostart ${enabled ? 'enabled' : 'disabled'}.`)
      } else {
        const visible = await nativeInvoke<boolean>(command)
        notify(`Floating HUD ${visible ? 'shown' : 'hidden'}.`)
      }
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Native command failed.', 'error')
    }
  }

  const counts = status?.counts || { ready: 0, partial: 0, planned: 0, enabled: 0, total: 0 }

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div><div className="eyebrow">NATIVE WINDOWS <span className="eyebrow-divider">/</span> DESKTOP COMMAND</div><h1>The machine, under your command.</h1><p>Native modules, privacy boundaries, system signals, and the complete two-project parity catalog.</p></div>
        <button className="primary-button" disabled={!isNativeShell()} onClick={() => void nativeAction('toggle_hud')} title={isNativeShell() ? 'Toggle floating HUD' : 'Available inside the native Windows shell'}><GalleryVerticalEnd size={16} /> Floating HUD</button>
      </header>

      <section className="parity-banner">
        <div className="parity-banner__top"><div><ShieldAlert size={19} /><strong>Full parity is the target—not the current claim.</strong></div><span>{counts.total} cataloged capabilities</span></div>
        <div className="parity-track"><span className="parity-track__ready" style={{ width: `${counts.ready / Math.max(1, counts.total) * 100}%` }} /><span className="parity-track__partial" style={{ width: `${counts.partial / Math.max(1, counts.total) * 100}%` }} /></div>
        <div className="parity-legend"><span><i className="legend-dot legend-dot--ready" />{counts.ready} ready</span><span><i className="legend-dot legend-dot--partial" />{counts.partial} partial</span><span><i className="legend-dot legend-dot--planned" />{counts.planned} planned</span><span className="parity-platform">{status?.native_shell ? 'NATIVE SHELL DETECTED' : 'COMPANION / PREVIEW MODE'} · {status?.platform || 'Detecting platform…'}</span></div>
      </section>

      <div className="desktop-overview-grid">
        <section className="panel system-panel">
          <div className="panel-heading"><div><div className="eyebrow">LOCAL TELEMETRY</div><h3>System pulse</h3></div><span className="live-badge"><i /> 5s REFRESH</span></div>
          <div className="system-gauges">
            {[['CPU', system?.cpu_percent, Cpu], ['Memory', system?.memory?.percent, Monitor], ['Disk', system?.disk?.percent, GalleryVerticalEnd]].map(([label, value, Icon]) => {
              const numeric = Number(value || 0)
              const IconComponent = Icon as typeof Cpu
              return <div className="system-gauge" key={label as string}><div className="gauge-ring" style={{ background: `conic-gradient(#ff5a49 ${numeric * 3.6}deg, rgba(255,255,255,.07) 0deg)` }}><div><IconComponent size={18} /><strong>{value === undefined ? '—' : `${numeric.toFixed(0)}%`}</strong></div></div><span>{label as string}</span></div>
            })}
          </div>
          <div className="system-facts"><span>{system?.cpu_count || '—'} logical CPUs</span><span>{system?.memory ? `${formatBytes(system.memory.used)} / ${formatBytes(system.memory.total)} RAM` : 'Memory —'}</span><span>{system?.process_count || '—'} processes</span><span>{system?.battery ? `${system.battery.percent}% battery` : 'AC / battery unavailable'}</span></div>
          <div className="active-window"><AppWindow size={15} /><div><span>FOREGROUND CONTEXT · OPT-IN</span><strong>{system?.active_window ? `${system.active_window.process} — ${system.active_window.title}` : featureEnabled('system-monitor') ? 'No foreground window exposed on this platform' : 'Enable System monitor to permit active-window metadata'}</strong></div></div>
        </section>

        <section className="panel native-module-card"><div className="native-module-card__icon"><Mic size={22} /></div><div className="eyebrow">VOICE STACK</div><h3>Native voice</h3><span className="status-badge status-badge--planned">PLANNED</span><p>Offline wake word, faster-whisper STT, neural TTS, Voice ID, and Deep-Vocal DSP are not yet enabled.</p><small>Browser dictation and speech replies remain optional in chat.</small></section>
        <section className="panel native-module-card"><div className="native-module-card__icon native-module-card__icon--amber"><MousePointer2 size={22} /></div><div className="eyebrow">PILOT / GUARDED WINDOWS INPUT</div><h3>PC inspection & approved execution</h3><span className="status-badge status-badge--partial">PARTIAL</span><p>Exact-window UIA inspection, complete-plan review, Strict per-action approval, and typed Autonomous approval are implemented for supervised Windows runtimes.</p><small>Sensitive-field blocks, fresh target/foreground checks, redacted logs, watchdog, global Stop, and physical-mouse interruption remain mandatory; real Windows validation is pending.</small></section>
      </div>

      <div className="desktop-actions-grid">
        <section className="panel desktop-action-card"><div className="panel-heading"><div><div className="eyebrow">FIXED-ALIAS LAUNCHER</div><h3>Open application</h3></div><AppWindow size={18} /></div><div className="inline-form"><select value={alias} onChange={(event) => setAlias(event.target.value)} disabled={!featureControllable('open-app')}><option value="notepad">Notepad</option><option value="calculator">Calculator</option><option value="paint">Paint</option><option value="explorer">File Explorer</option><option value="terminal">Terminal</option><option value="vscode">VS Code</option><option value="edge">Edge</option><option value="chrome">Chrome</option><option value="firefox">Firefox</option></select><button className="primary-button" disabled={!featureControllable('open-app') || busyId === 'open-app'} onClick={() => void launchApp()}>{busyId === 'open-app' ? <LoaderCircle className="spin" size={14} /> : <Play size={14} />} Launch</button></div><p>{featureControllable('open-app') ? 'Enable the module below, then launch a fixed alias. No arbitrary paths or arguments.' : 'Available on Windows after the native launcher is validated. No arbitrary command line is accepted.'}</p></section>

        <section className="panel desktop-action-card"><div className="panel-heading"><div><div className="eyebrow">OPEN-METEO · NO KEY</div><h3>Weather</h3></div><CloudSun size={18} /></div><div className="inline-form"><input value={location} onChange={(event) => setLocation(event.target.value)} disabled={!featureControllable('weather-report')} /><button className="primary-button" disabled={!featureControllable('weather-report') || busyId === 'weather'} onClick={() => void getWeather()}>{busyId === 'weather' ? <LoaderCircle className="spin" size={14} /> : <CloudSun size={14} />} Check</button></div><p>Enable Weather below. Your location is sent only when you press Check.</p>{weather && <div className="weather-result"><strong>{weather.current.temperature}° {weather.units.temperature_2m || '°C'} · {weather.current.summary}</strong><span>{weather.location}</span><small>Feels {weather.current.apparent_temperature}° · Humidity {weather.current.humidity}% · Wind {weather.current.wind_speed} {weather.units.wind_speed_10m || 'km/h'}</small><div>{weather.daily.map((day: any) => <span key={day.date}><b>{new Date(`${day.date}T12:00:00`).toLocaleDateString([], { weekday: 'short' })}</b>{day.high}° / {day.low}°</span>)}</div></div>}</section>

        <section className="panel desktop-action-card"><div className="panel-heading"><div><div className="eyebrow">PERSISTENT SCHEDULER</div><h3>Quick timer</h3></div><Timer size={18} /></div><div className="inline-form"><input value={timerLabel} onChange={(event) => setTimerLabel(event.target.value)} disabled={!featureControllable('quick-timer')} /><input className="input-numeric" type="number" min={1} value={timerSeconds} onChange={(event) => setTimerSeconds(Number(event.target.value))} disabled={!featureControllable('quick-timer')} /><button className="primary-button" disabled={!featureControllable('quick-timer') || busyId === 'timer'} onClick={() => void startTimer()}>{busyId === 'timer' ? <LoaderCircle className="spin" size={14} /> : <Plus size={14} />} Start</button></div><p>Seconds. Timers survive runtime restarts and deliver through the live event channel.</p></section>

        <section className="panel desktop-action-card">
          <div className="panel-heading"><div><div className="eyebrow">LOCAL REMINDER</div><h3>Remind me</h3></div><Bell size={18} /></div>
          <div className="reminder-form">
            <input value={reminderTitle} onChange={(event) => setReminderTitle(event.target.value)} placeholder="Call Mom" disabled={!featureControllable('reminder')} />
            <input type="datetime-local" value={reminderDue} onChange={(event) => setReminderDue(event.target.value)} disabled={!featureControllable('reminder')} />
            <ReminderRecurrenceFields value={reminderRecurrence} onChange={setReminderRecurrence} disabled={!featureControllable('reminder') || busyId === 'reminder'} labelPrefix="New reminder" />
            <button className="primary-button" disabled={!featureControllable('reminder') || !reminderTitle.trim() || busyId === 'reminder'} onClick={() => void createReminder()}>{busyId === 'reminder' ? <LoaderCircle className="spin" size={14} /> : <Bell size={14} />} Set reminder</button>
          </div>
          <p className="muted-copy">Recurring rows stay due until acknowledged. Missed occurrences coalesce; edit or snooze re-anchors the series, and cancel stops it.</p>
        </section>
      </div>

      <div className="desktop-secondary-grid">
        <section className="panel reminders-panel">
          <div className="panel-heading"><div><div className="eyebrow">PERSISTENT LOCAL OUTBOX</div><h3>Reminders & timers</h3></div><span className="count-badge">{reminders.filter((item) => item.status === 'scheduled' || item.status === 'due').length}</span></div>
          <p className="reminder-delivery-note">Due rows stay here until you explicitly acknowledge them. One-shot rows become delivered; recurring rows advance once to their next future occurrence. Missed occurrences coalesce, edit/snooze re-anchors the series, and cancel stops it.</p>
          <div className="reminder-list">{reminders.length === 0 ? <div className="empty-state empty-state--compact"><Clock3 size={23} /><p>No reminders yet. Enable the scheduler modules above to create one.</p></div> : reminders.slice(0, 50).map((item) => <div key={item.id} className={`reminder-item ${item.status === 'due' ? 'reminder-item--due' : ''}`}>
            <div className="reminder-item__icon">{item.kind === 'timer' ? <Timer size={15} /> : <Bell size={15} />}</div>
            <div><strong>{item.title}</strong><span>{new Date(item.due_at).toLocaleString()} · {item.kind}{describeReminderRecurrence(item) ? ` · ${describeReminderRecurrence(item)}` : ''}</span></div>
            <span className={`status-badge status-badge--${item.status === 'scheduled' ? 'active' : item.status === 'due' ? 'partial' : 'archived'}`}>{item.status}</span>
            <div className="reminder-item__actions">
              {item.status === 'due' && <button className="secondary-button" disabled={busyId === item.id} onClick={() => void acknowledgeReminder(item.id)}><Check size={12} /> {isRecurringReminder(item) ? 'Acknowledge & schedule next' : 'Mark delivered'}</button>}
              {(item.status === 'scheduled' || item.status === 'due') && <button className="secondary-button" disabled={busyId === item.id} onClick={() => void snoozeReminder(item.id, 5)}>+5 min</button>}
              {(item.status === 'scheduled' || item.status === 'due') && <button className="icon-button icon-button--small" disabled={busyId === item.id} onClick={() => beginEditReminder(item)} aria-label={`Edit ${item.title}`}><Pencil size={13} /></button>}
              {(item.status === 'scheduled' || item.status === 'due') && <button className="icon-button icon-button--small" disabled={busyId === item.id} onClick={() => void cancelReminder(item.id)} aria-label={`Cancel ${item.title}`}><Trash2 size={13} /></button>}
            </div>
            {editingReminderId === item.id && <div className="reminder-edit-form">
              <input value={editTitle} maxLength={200} onChange={(event) => setEditTitle(event.target.value)} aria-label="Reminder title" />
              <input type="datetime-local" value={editDue} onChange={(event) => setEditDue(event.target.value)} aria-label="Reminder due time" />
              <ReminderRecurrenceFields value={editRecurrence} onChange={setEditRecurrence} disabled={busyId === item.id} labelPrefix="Edit reminder" />
              <small className="muted-copy">Saving a changed due time or timezone re-anchors the series. Title/frequency-only edits retain its wall-time anchor.</small>
              <button className="primary-button" disabled={busyId === item.id || !editTitle.trim()} onClick={() => void saveReminderEdit(item.id)}>{busyId === item.id ? <LoaderCircle className="spin" size={13} /> : <Check size={13} />} Save</button>
              <button className="secondary-button" disabled={busyId === item.id} onClick={() => setEditingReminderId('')}>Cancel edit</button>
            </div>}
          </div>)}</div>
        </section>
        <section className="panel native-settings-panel"><div className="panel-heading"><div><div className="eyebrow">NATIVE SHELL</div><h3>Window & startup</h3></div><Monitor size={18} /></div><button className="native-setting-row" disabled={!isNativeShell()} onClick={() => void nativeAction('toggle_hud')}><GalleryVerticalEnd size={17} /><div><strong>Floating HUD</strong><span>Always-on-top compact core · Ctrl+Shift+U</span></div><ChevronRight size={15} /></button><button className="native-setting-row" disabled={!isNativeShell()} onClick={() => void nativeAction('set_autostart')}><Zap size={17} /><div><strong>Launch at sign-in</strong><span>Per-user Windows autostart</span></div><span className={`mini-badge ${autostart ? 'mini-badge--ok' : ''}`}>{autostart ? 'ON' : 'OFF'}</span></button><div className="vault-note"><ShieldCheck size={15} /><p>Global shortcuts and tray controls require the packaged Tauri shell. They are disabled in a normal browser.</p></div>{nativeStatus && <div className="system-facts" aria-label="Native runtime diagnostics"><span>Runtime {nativeStatus.ready ? 'ready' : 'starting'} · port {nativeStatus.port}</span><span>PID {nativeStatus.pid || '—'} · {nativeStatus.mode}</span><span>Tray {nativeStatus.trayReady ? 'ready' : 'unavailable'}</span><span>Shortcut {nativeStatus.shortcutReady ? 'registered' : 'unavailable'}</span></div>}</section>
      </div>

      {status && <PilotPanel status={status.pilot} enabled={featureEnabled('pilot')} available={featureControllable('pilot')} onChanged={load} notify={notify} />}

      <NetworkInventoryPanel enabled={featureEnabled('network-auditor')} available={featureControllable('network-auditor')} busy={inventoryBusy} onBusyChange={setInventoryBusy} notify={notify} />

      <GitInspectorPanel enabled={featureEnabled('git-sentinel')} available={featureControllable('git-sentinel')} onAvailabilityLost={() => void load()} />

      <section className="panel feature-catalog-panel">
        <div className="panel-heading"><div><div className="eyebrow">TWO-PROJECT FEATURE PARITY</div><h3>Complete capability catalog</h3></div><span className="count-badge">{features.length} / {counts.total}</span></div>
        <div className="catalog-controls"><div className="filter-tabs">{(['all', 'ready', 'partial', 'planned', 'enabled'] as const).map((item) => <button key={item} className={filter === item ? 'is-active' : ''} onClick={() => setFilter(item)}>{item}</button>)}</div><div className="search-field"><Search size={14} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search capabilities…" /></div><select value={category} onChange={(event) => setCategory(event.target.value)}>{categories.map((item) => <option key={item}>{item}</option>)}</select></div>
        <div className="feature-catalog">{features.map((feature) => <article key={feature.id} className="feature-row"><div className="feature-row__status"><span className={`status-badge status-badge--${feature.status}`}>{feature.status}</span><span className={`risk-badge risk-badge--${feature.risk}`}>{feature.risk}</span></div><div className="feature-row__copy"><div><strong>{feature.name}</strong><code>{feature.id}</code><span className="source-badge">{feature.source}</span></div><p>{feature.description}</p>{feature.notes && <small>{feature.notes}</small>}<div className="feature-meta"><span>{feature.category}</span><span>{feature.runtime}</span>{feature.dependency && <span>{feature.dependency}</span>}{feature.approval_required && <span><ShieldAlert size={11} /> approval</span>}{feature.native_shell_required && <span>native shell required</span>}</div></div><div className="feature-row__toggle">{busyId === feature.id ? <LoaderCircle className="spin" size={16} /> : <label className="small-toggle" title={feature.controllable ? `${feature.enabled ? 'Disable' : 'Enable'} ${feature.name}` : feature.runtime === 'core' ? 'Managed by core Settings' : 'No safe native control in this build'}><input type="checkbox" checked={feature.enabled} disabled={!feature.controllable} onChange={(event) => void toggleFeature(feature.id, event.target.checked, feature.risk, feature.name)} /><span><i /></span></label>}<small>{feature.controllable ? feature.enabled ? 'ENABLED' : 'OFF' : feature.runtime === 'core' ? 'CORE' : 'NO CONTROL'}</small></div></article>)}</div>
        {features.length === 0 && <div className="empty-state"><Search size={25} /><h3>No capabilities match</h3><p>Clear the search or choose another status/category.</p></div>}
      </section>
    </div>
  )
}
