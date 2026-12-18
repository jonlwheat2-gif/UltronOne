import { useEffect, useState } from 'react'
import {
  Bot,
  Brain,
  Download,
  Globe2,
  LoaderCircle,
  Save,
  ShieldCheck,
  Sparkles,
  User,
  Volume2,
} from 'lucide-react'
import { api } from '../api'
import type { Settings } from '../types'

interface SettingsPageProps {
  settings: Settings
  onSave: (values: Partial<Settings>) => Promise<void>
  notify: (message: string, kind?: 'success' | 'error') => void
}

export default function SettingsPage({ settings, onSave, notify }: SettingsPageProps) {
  const [form, setForm] = useState<Settings>(settings)
  const [busy, setBusy] = useState(false)
  const [exporting, setExporting] = useState(false)

  useEffect(() => setForm(settings), [settings])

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
      notify('Export created. Provider keys were not included.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Export failed.', 'error')
    } finally {
      setExporting(false)
    }
  }

  const toggles = [
    { key: 'auto_memory' as const, icon: Brain, title: 'Automatic memory', text: 'Allow the agent to save durable facts without a separate remember command. You can still inspect and delete every memory.' },
    { key: 'memory_retrieval' as const, icon: Brain, title: 'Memory retrieval', text: 'Inject relevant local memories into model context. Disabling this prevents memory content from being sent to providers.' },
    { key: 'self_evolution' as const, icon: Sparkles, title: 'Agent-proposed evolution', text: 'Allow the agent to draft skills. Every proposal still requires your explicit approval before activation.' },
    { key: 'proactive_suggestions' as const, icon: Sparkles, title: 'Proactive suggestions', text: 'Allow local, on-device context signals to suggest next actions. Cloud calls and background screen sharing remain off.' },
    { key: 'voice_replies' as const, icon: Volume2, title: 'Browser voice replies', text: 'Use your browser’s speech synthesizer for responses. Native Windows voice services are managed in Desktop.' },
    { key: 'provider_failover' as const, icon: ShieldCheck, title: 'Provider failover', text: 'If the active provider fails before any tools run, retry this request with another saved provider. This shares the request with that provider; manually selected chat providers never fail over.' },
  ]

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div><div className="eyebrow">PERSONAL CONFIGURATION <span className="eyebrow-divider">/</span> LOCAL FIRST</div><h1>Make it yours.</h1><p>Identity, memory boundaries, evolution permissions, and data controls—in one place.</p></div>
        <button className="primary-button" onClick={() => void save()} disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />} Save changes</button>
      </header>

      <div className="settings-layout">
        <div className="settings-main">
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
            <div className="panel-heading"><div><div className="eyebrow">RUNTIME BOUNDARIES</div><h3>Permission controls</h3></div><ShieldCheck size={19} /></div>
            <div className="settings-toggles">{toggles.map(({ key, icon: Icon, title, text }) => <label key={key} className="settings-toggle"><div className="settings-toggle__icon"><Icon size={17} /></div><div><strong>{title}</strong><p>{text}</p></div><input type="checkbox" checked={form[key]} onChange={(event) => setForm({ ...form, [key]: event.target.checked })} /><span className="toggle-track"><i /></span></label>)}</div>
          </section>
        </div>

        <aside className="settings-side">
          <section className="panel settings-section"><div className="panel-heading"><div><div className="eyebrow">YOUR DATA</div><h3>Portable by default</h3></div><Download size={18} /></div><p className="muted-copy">Export conversations, memories, proposals, settings, and sanitized provider metadata as JSON.</p><div className="export-note"><ShieldCheck size={15} /><span>API keys and the encryption key are always excluded.</span></div><button className="secondary-button button-full" onClick={() => void exportData()} disabled={exporting}>{exporting ? <LoaderCircle className="spin" size={15} /> : <Download size={15} />} Export local data</button></section>
          <section className="panel settings-section"><div className="eyebrow">NATIVE WINDOWS</div><h3>Desktop controls live separately.</h3><p className="muted-copy">Microphone, wake word, UI automation, global shortcuts, tray, autostart, and high-risk workstation tools are managed from the Desktop feature center.</p><div className="boundary-list"><span>Opt-in native modules</span><span>Approval for irreversible actions</span><span>Emergency stop for Pilot</span><span>No silent self-modifying code</span></div></section>
        </aside>
      </div>
    </div>
  )
}
