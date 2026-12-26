import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Bot,
  Brain,
  Download,
  Globe2,
  LoaderCircle,
  Mic,
  Save,
  ShieldCheck,
  Upload,
  Sparkles,
  Trash2,
  User,
  Volume2,
} from 'lucide-react'
import { api } from '../api'
import { voiceIdentifier } from '../browserSpeech'
import RuntimeConfigurationPanel from '../components/RuntimeConfigurationPanel'
import MCPPanel from '../components/MCPPanel'
import { useSpeechVoices } from '../hooks/useSpeechVoices'
import type { Capability, Settings } from '../types'

interface SettingsPageProps {
  settings: Settings
  dataVersion?: number
  onSave: (values: Partial<Settings>) => Promise<void>
  onImported: () => Promise<void>
  notify: (message: string, kind?: 'success' | 'error') => void
}

export default function SettingsPage({ settings, dataVersion = 0, onSave, onImported, notify }: SettingsPageProps) {
  const [form, setForm] = useState<Settings>(settings)
  const [busy, setBusy] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [importing, setImporting] = useState(false)
  const [clearScope, setClearScope] = useState('conversations')
  const [clearConfirmation, setClearConfirmation] = useState('')
  const [clearing, setClearing] = useState(false)
  const [capabilities, setCapabilities] = useState<Capability[]>([])
  const [capabilityError, setCapabilityError] = useState('')
  const speechVoices = useSpeechVoices()
  const savedVoiceAvailable = !form.voice_reply_voice || speechVoices.voices.some((voice) => voiceIdentifier(voice) === form.voice_reply_voice)

  useEffect(() => setForm(settings), [settings])
  useEffect(() => {
    let active = true
    void api.capabilities().then(result => {
      if (active) setCapabilities(result.capabilities)
    }).catch(error => {
      if (active) setCapabilityError(error instanceof Error ? error.message : 'Could not load tools.')
    })
    return () => { active = false }
  }, [dataVersion])

  const save = async () => {
    setBusy(true)
    try {
      await onSave(form)
      notify('Personal settings saved.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not save settings.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const exportData = async () => {
    setExporting(true)
    try {
      const data = await api.export()
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `ultron-one-export-${new Date().toISOString().slice(0, 10)}.json`
      anchor.click()
      URL.revokeObjectURL(url)
      notify('Export created. Provider/MCP keys, MCP configuration and audit, and local automation policy were not included.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Export failed.', 'error')
    } finally {
      setExporting(false)
    }
  }

  const importFile = async (file?: File) => {
    if (!file) return
    if (file.size > 8_000_000) {
      notify('Import files are limited to 8 MB.', 'error')
      return
    }
    setImporting(true)
    try {
      const data: any = JSON.parse(await file.text())
      if (!data || data.product !== 'ULTRON ONE') throw new Error('Choose an Ultron One JSON export.')
      const sessions = Array.isArray(data.sessions) ? data.sessions.length : 0
      const messages = Array.isArray(data.messages) ? data.messages.length : 0
      const memories = Array.isArray(data.memories) ? data.memories.length : 0
      const proposals = Array.isArray(data.proposals) ? data.proposals.length : 0
      const confirmed = window.confirm(
        `Merge this export into current local data?\n\n${sessions} conversations, ${messages} messages, ${memories} memories, and ${proposals} skill proposals. Existing data will not be replaced. Provider/MCP keys, MCP configuration and audit, tool traces, local automation policy, and active skill status are never imported; restored skills remain pending review.`,
      )
      if (!confirmed) return
      const result = await api.importData(data)
      await onImported()
      const counts = result.imported
      notify(`Imported ${counts.sessions} conversations, ${counts.messages} messages, ${counts.memories} memories, and ${counts.skills_pending_review} skills pending review.`)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Import failed.', 'error')
    } finally {
      setImporting(false)
    }
  }

  const clearData = async () => {
    const expected = clearScope === 'all' ? 'RESET' : 'DELETE'
    if (clearConfirmation !== expected) {
      notify(`Type ${expected} exactly to confirm this destructive action.`, 'error')
      return
    }
    const confirmed = window.confirm(
      clearScope === 'all'
        ? 'Reset all ULTRON ONE app data? This removes conversations, memories, providers and saved keys, MCP servers/tools/audit and saved keys, skills, reminders, settings, and activity. Dedicated workspace files are not deleted. An externally managed master key is not changed.'
        : `Clear the selected ${clearScope} data? Active agent runs will be cancelled. Dedicated workspace files are not deleted.`,
    )
    if (!confirmed) return
    setClearing(true)
    try {
      const result = await api.clearData(clearScope, clearConfirmation)
      await onImported()
      setClearConfirmation('')
      const removed = Object.values(result.removed || {}).reduce<number>((total, count) => total + Number(count), 0)
      notify(result.warning || `Cleared ${removed} local record${removed === 1 ? '' : 's'}.${result.note ? ` ${result.note}` : ''}`, result.warning ? 'error' : 'success')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not clear local data.', 'error')
    } finally {
      setClearing(false)
    }
  }

  const toggles = [
    { key: 'auto_memory' as const, icon: Brain, title: 'Automatic memory', text: 'Allow the agent to propose durable facts without a separate remember command. Agent-derived rows stay pending until you review and trust them; you can inspect, quarantine, or delete every memory.' },
    { key: 'memory_curation' as const, icon: Sparkles, title: 'Automatic local memory organizer', text: 'After a completed agent run, suggest high-confidence links, exact duplicates, or feedback-based forgetting. This makes no provider call and applies nothing automatically; every suggestion waits for your exact-revision review.' },
    { key: 'memory_retrieval' as const, icon: Brain, title: 'Memory retrieval', text: 'Inject relevant trusted local memories and approved graph neighbors into model context, bounded to two hops. Disabling this prevents memory content from being sent to providers.' },
    { key: 'self_evolution' as const, icon: Sparkles, title: 'Agent-proposed evolution', text: 'Allow the agent to draft skills. Every proposal still requires your explicit approval before activation.' },
    { key: 'proactive_suggestions' as const, icon: Sparkles, title: 'Proactive suggestions', text: 'Allow local, on-device context signals to suggest next actions. Cloud calls and background screen sharing remain off.' },
    { key: 'voice_replies' as const, icon: Volume2, title: 'Browser voice replies', text: 'Speak completed responses with the browser’s speech synthesizer. Voice availability and processing depend on your browser and OS.' },
    { key: 'voice_push_to_talk' as const, icon: Mic, title: 'Hold-to-talk dictation', text: 'Hold the microphone button, Space, or Enter while it is focused. Off means click to start and click again to stop. Dictation never sends automatically.' },
    { key: 'provider_failover' as const, icon: ShieldCheck, title: 'Provider failover', text: 'If the active provider fails before any tools run, retry this request with another saved provider. This shares the request with that provider; manually selected chat providers never fail over.' },
  ]
  const planFirst = form.tool_approval_mode === 'plan_first'
  const requiredTools = form.tool_approval_required || []
  const selectableTools = [...capabilities]
  for (const name of requiredTools) {
    if (!selectableTools.some(tool => tool.name === name)) {
      selectableTools.push({ name, description: 'This saved tool is not currently active.', parameters: {}, dynamic: true, category: 'unknown', status: 'skill' })
    }
  }
  const toggleToolReview = (name: string, checked: boolean) => {
    setForm({ ...form, tool_approval_required: checked
      ? [...requiredTools, name].sort()
      : requiredTools.filter(item => item !== name) })
  }

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div><div className="eyebrow">PERSONAL CONFIGURATION <span className="eyebrow-divider">/</span> LOCAL FIRST</div><h1>Make it yours.</h1><p>Identity, memory boundaries, evolution permissions, and data controls—in one place.</p></div>
        <button className="primary-button" onClick={() => void save()} disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />} Save changes</button>
      </header>

      <div className="settings-layout">
        <div className="settings-main">
          <RuntimeConfigurationPanel />
          <MCPPanel dataVersion={dataVersion} notify={notify} />
          <section className="panel settings-section">
            <div className="panel-heading"><div><div className="eyebrow">IDENTITY & PERSONA</div><h3>Your corner of the machine</h3></div><User size={19} /></div>
            <div className="form-row">
              <label className="field"><span>Your preferred name</span><div className="input-with-icon"><User size={15} /><input value={form.user_name} onChange={(event) => setForm({ ...form, user_name: event.target.value })} maxLength={60} /></div></label>
              <label className="field"><span>Assistant name</span><div className="input-with-icon"><Bot size={15} /><input value={form.assistant_name} onChange={(event) => setForm({ ...form, assistant_name: event.target.value })} maxLength={60} /></div></label>
            </div>
            <label className="field"><span>Persona <em>Behavior and tone, not a claim of consciousness</em></span><textarea rows={4} value={form.persona} onChange={(event) => setForm({ ...form, persona: event.target.value })} maxLength={1200} /></label>
            <label className="field"><span>Timezone <em>IANA name used by date/time tools</em></span><div className="input-with-icon"><Globe2 size={15} /><input value={form.timezone} onChange={(event) => setForm({ ...form, timezone: event.target.value })} placeholder="America/Chicago" /></div></label>
          </section>

          <section className="panel settings-section">
            <div className="panel-heading"><div><div className="eyebrow">BROWSER VOICE</div><h3>Dictation and spoken replies</h3></div><Volume2 size={19} /></div>
            <p className="muted-copy">These controls use browser APIs, not the planned native offline voice stack. Recognition may send audio to your browser vendor; some speech voices may also use a network service. Ultron One does not save dictation audio, and dictation stays editable until you send it.</p>
            <div className="form-row">
              <label className="field"><span>Dictation language <em>BCP-47 tag, for example en-US</em></span><input value={form.voice_input_language} onChange={(event) => setForm({ ...form, voice_input_language: event.target.value })} maxLength={35} placeholder="en-US" /></label>
              <label className="field"><span>Reply voice <em>Voices exposed by this browser</em></span><select value={form.voice_reply_voice} onChange={(event) => setForm({ ...form, voice_reply_voice: event.target.value })}><option value="">Browser default</option>{!savedVoiceAvailable && <option value={form.voice_reply_voice}>Saved voice currently unavailable</option>}{speechVoices.voices.map((voice) => <option key={voiceIdentifier(voice)} value={voiceIdentifier(voice)}>{voice.name} · {voice.lang}</option>)}</select></label>
            </div>
            {!savedVoiceAvailable && <p className="field-warning">The saved voice is not currently exposed by this browser. The browser default will be used until you choose an available voice.</p>}
            {!speechVoices.supported && <p className="field-warning">Speech synthesis is not exposed by this browser. Dictation support is checked when you use the microphone.</p>}
            <div className="form-row">
              <label className="field"><span>Reply rate <em>0.5–2.0</em></span><input type="number" min={0.5} max={2} step={0.1} value={form.voice_reply_rate} onChange={(event) => setForm({ ...form, voice_reply_rate: Number(event.target.value) })} /></label>
              <label className="field"><span>Reply pitch <em>0–2; 1 is the browser default</em></span><input type="number" min={0} max={2} step={0.1} value={form.voice_reply_pitch} onChange={(event) => setForm({ ...form, voice_reply_pitch: Number(event.target.value) })} /></label>
            </div>
          </section>

          <section className="panel settings-section">
            <div className="panel-heading"><div><div className="eyebrow">RUNTIME BOUNDARIES</div><h3>Permission controls</h3></div><ShieldCheck size={19} /></div>
            <div className="settings-toggles">{toggles.map(({ key, icon: Icon, title, text }) => <label key={key} className="settings-toggle"><div className="settings-toggle__icon"><Icon size={17} /></div><div><strong>{title}</strong><p>{text}</p></div><input type="checkbox" checked={form[key]} onChange={(event) => setForm({ ...form, [key]: event.target.checked })} /><span className="toggle-track"><i /></span></label>)}</div>
            <label className="settings-toggle settings-toggle--plan">
              <div className="settings-toggle__icon"><ShieldCheck size={17} /></div>
              <div><strong>Plan-first tool approval</strong><p>Hold every model-proposed tool batch for exact argument review. Automatic mode preserves the original loop. Direct demo commands stay user-initiated, and Pilot always keeps its separate desktop approvals. Pending plans expire after five minutes and never survive restart.</p></div>
              <input type="checkbox" checked={planFirst} onChange={(event) => setForm({ ...form, tool_approval_mode: event.target.checked ? 'plan_first' : 'automatic' })} />
              <span className="toggle-track"><i /></span>
            </label>
            <fieldset className="tool-review-settings">
              <legend>Per-tool review in automatic mode</legend>
              <p className="muted-copy">Select tools that always require exact-argument review before their model-proposed batch runs. One selected call holds the whole batch; unselected calls in that batch also wait for the same decision. {planFirst ? 'Global plan-first is on and holds every batch regardless of these selections.' : 'These selections add review; they never bypass global plan-first, execution allowlists, direct-command confirmation, or separate Pilot approvals.'}</p>
              {capabilityError && <p className="field-warning" role="alert">{capabilityError}</p>}
              <div className="tool-review-settings__grid">
                {selectableTools.map(tool => <label className="tool-review-option" key={tool.name}>
                  <input type="checkbox" aria-label={`Require review for ${tool.name}`} checked={requiredTools.includes(tool.name)} onChange={event => toggleToolReview(tool.name, event.target.checked)} />
                  <span><code>{tool.name}</code><small>{tool.description}</small></span>
                </label>)}
              </div>
              {!capabilityError && capabilities.length === 0 && <p className="muted-copy">Loading the active tool registry…</p>}
            </fieldset>
            <div className="form-row retention-fields">
              <label className="field"><span>Conversation retention <em>Days; 0 keeps indefinitely</em></span><input type="number" min={0} max={3650} value={form.session_retention_days} onChange={(event) => setForm({ ...form, session_retention_days: Number(event.target.value) })} /></label>
              <label className="field"><span>Memory retention <em>Days since last retrieval; 0 keeps indefinitely</em></span><input type="number" min={0} max={3650} value={form.memory_retention_days} onChange={(event) => setForm({ ...form, memory_retention_days: Number(event.target.value) })} /></label>
            </div>
            <p className="muted-copy">Retention is opt-in and runs when saved, at startup, and hourly while the app is open. Imported files never enable it automatically.</p>
          </section>
        </div>

        <aside className="settings-side">
          <section className="panel settings-section"><div className="panel-heading"><div><div className="eyebrow">YOUR DATA</div><h3>Portable by default</h3></div><Download size={18} /></div><p className="muted-copy">Export conversations, memories, proposals, settings, and sanitized provider metadata as JSON. MCP configuration, discovery caches, credentials, and audit stay local.</p><div className="export-note"><ShieldCheck size={15} /><span>Provider/MCP keys, encryption keys, MCP configuration/audit, and local approval automation are always excluded.</span></div><button className="secondary-button button-full" onClick={() => void exportData()} disabled={exporting}>{exporting ? <LoaderCircle className="spin" size={15} /> : <Download size={15} />} Export local data</button><label className={`secondary-button button-full import-data-button ${importing ? 'is-disabled' : ''}`}>{importing ? <LoaderCircle className="spin" size={15} /> : <Upload size={15} />} Merge an export<input type="file" accept="application/json,.json" disabled={importing} onChange={(event) => { const file = event.target.files?.[0]; void importFile(file); event.currentTarget.value = '' }} /></label><p className="muted-copy">Import merges local text and settings. It skips provider/MCP credentials, MCP configuration/audit, local automation policy, and tool traces; skills require a new approval.</p></section>
          <section className="panel settings-section">
            <div className="panel-heading"><div><div className="eyebrow">DESTRUCTIVE CONTROLS</div><h3>Clear local data</h3></div><AlertTriangle size={18} /></div>
            <p className="muted-copy">Active runs stop first. Workspace files are never removed by these controls.</p>
            <label className="field"><span>Data scope</span><select value={clearScope} onChange={(event) => { setClearScope(event.target.value); setClearConfirmation('') }}><option value="conversations">Conversations and messages</option><option value="memories">All memories and indexed documents</option><option value="documents">Indexed documents only</option><option value="reminders">Reminders and timers</option><option value="activity">Activity history</option><option value="providers">Providers and saved credentials</option><option value="mcp">MCP servers, tools, audit, and saved credentials</option><option value="all">Full app reset</option></select></label>
            <label className="field"><span>Type {clearScope === 'all' ? 'RESET' : 'DELETE'} to confirm</span><input value={clearConfirmation} onChange={(event) => setClearConfirmation(event.target.value)} autoComplete="off" spellCheck={false} placeholder={clearScope === 'all' ? 'RESET' : 'DELETE'} /></label>
            <button className="secondary-button button-full danger-button" onClick={() => void clearData()} disabled={clearing}>{clearing ? <LoaderCircle className="spin" size={15} /> : <Trash2 size={15} />} Clear selected data</button>
          </section>
          <section className="panel settings-section"><div className="eyebrow">NATIVE WINDOWS</div><h3>Desktop controls live separately.</h3><p className="muted-copy">Microphone, wake word, UI automation, global shortcuts, tray, autostart, and high-risk workstation tools are managed from the Desktop feature center.</p><div className="boundary-list"><span>Opt-in native modules</span><span>Approval for irreversible actions</span><span>Emergency stop for Pilot</span><span>No silent self-modifying code</span></div></section>
        </aside>
      </div>
    </div>
  )
}
