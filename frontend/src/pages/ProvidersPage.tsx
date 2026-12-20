import { useState } from 'react'
import {
  Check,
  Cloud,
  Cpu,
  Eye,
  EyeOff,
  KeyRound,
  LoaderCircle,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Zap,
} from 'lucide-react'
import { api } from '../api'
import ProviderInsights from '../components/ProviderInsights'
import LocalModelInventoryPanel from '../components/LocalModelInventoryPanel'
import type { LocalModelRuntime, ModelCapability, Provider } from '../types'
import { capabilityText } from '../providerUtils'

interface ProvidersPageProps {
  providers: Provider[]
  activeId: string
  onChanged: () => void | Promise<void>
  notify: (message: string, kind?: 'success' | 'error') => void
}

type FormKind = Exclude<Provider['kind'], 'demo'>
interface ProviderForm {
  name: string
  kind: FormKind
  base_url: string
  model: string
  api_key: string
  allow_private_network: boolean
  local_only: boolean
  make_active: boolean
}

const presets: Array<{ id: string; label: string; kind: FormKind; base_url: string; model: string; note: string }> = [
  { id: 'openai', label: 'OpenAI', kind: 'openai', base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', note: 'Native OpenAI API' },
  { id: 'anthropic', label: 'Anthropic', kind: 'anthropic', base_url: 'https://api.anthropic.com', model: 'claude-3-5-haiku-latest', note: 'Messages API' },
  { id: 'gemini', label: 'Gemini', kind: 'gemini', base_url: 'https://generativelanguage.googleapis.com/v1beta', model: 'gemini-2.0-flash', note: 'Google generateContent' },
  { id: 'openrouter', label: 'OpenRouter', kind: 'openai_compatible', base_url: 'https://openrouter.ai/api/v1', model: 'openai/gpt-4o-mini', note: 'Many models, one key' },
  { id: 'groq', label: 'Groq', kind: 'openai_compatible', base_url: 'https://api.groq.com/openai/v1', model: 'llama-3.1-8b-instant', note: 'OpenAI-compatible' },
  { id: 'deepseek', label: 'DeepSeek', kind: 'openai_compatible', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', note: 'OpenAI-compatible' },
  { id: 'ollama', label: 'Ollama', kind: 'ollama', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:7b', note: 'Local · no key' },
  { id: 'lmstudio', label: 'LM Studio', kind: 'openai_compatible', base_url: 'http://127.0.0.1:1234/v1', model: 'local-model', note: 'Local server · no key' },
]

const blankForm: ProviderForm = {
  name: '',
  kind: 'openai_compatible',
  base_url: 'https://openrouter.ai/api/v1',
  model: '',
  api_key: '',
  allow_private_network: false,
  local_only: false,
  make_active: true,
}

const kindLabels: Record<string, string> = {
  openai: 'OpenAI compatible',
  openai_compatible: 'OpenAI compatible',
  anthropic: 'Anthropic native',
  gemini: 'Gemini native',
  ollama: 'Ollama / local',
  demo: 'Local demo',
}

const capabilityLabels = {
  tools: 'Tool calling',
  vision: 'Vision input',
  streaming: 'Streaming',
  structured_output: 'Structured output',
} as const

export default function ProvidersPage({ providers, activeId, onChanged, notify }: ProvidersPageProps) {
  const [editingId, setEditingId] = useState<string | null>(null)
  const [form, setForm] = useState<ProviderForm>(blankForm)
  const [showKey, setShowKey] = useState(false)
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  const [discovering, setDiscovering] = useState(false)
  const [modelChoices, setModelChoices] = useState<string[]>([])
  const [modelDetails, setModelDetails] = useState<ModelCapability[]>([])
  const [discoveryTruncated, setDiscoveryTruncated] = useState(false)
  const [inventoryRuntime, setInventoryRuntime] = useState<LocalModelRuntime>('ollama')
  const [testResult, setTestResult] = useState<any>(null)

  const activeProvider = providers.find((provider) => provider.id === activeId)
  const realProviders = providers.filter((provider) => provider.id !== 'demo')
  const selectedModelDetail = modelDetails.find((model) => model.id === form.model)

  const payload = () => ({
    name: form.name.trim(),
    kind: form.kind,
    base_url: form.base_url.trim(),
    model: form.model.trim(),
    api_key: form.api_key || null,
    allow_private_network: form.allow_private_network,
    local_only: form.local_only,
    provider_id: editingId,
    make_active: form.make_active,
  })

  const resetForm = () => {
    setEditingId(null)
    setForm(blankForm)
    setTestResult(null)
    setShowKey(false)
    setModelChoices([])
    setModelDetails([])
    setDiscoveryTruncated(false)
    setInventoryRuntime('ollama')
  }

  const edit = (provider: Provider) => {
    setEditingId(provider.id)
    setForm({ name: provider.name, kind: provider.kind as FormKind, base_url: provider.base_url, model: provider.model, api_key: '', allow_private_network: provider.allow_private_network, local_only: provider.local_only, make_active: provider.active })
    setTestResult(null)
    setModelChoices([])
    setModelDetails([])
    setDiscoveryTruncated(false)
    setInventoryRuntime(provider.kind === 'ollama' ? 'ollama' : 'lmstudio')
  }

  const applyPreset = (preset: typeof presets[number]) => {
    const localPreset = preset.id === 'ollama' || preset.id === 'lmstudio'
    if (localPreset) setInventoryRuntime(preset.id === 'lmstudio' ? 'lmstudio' : 'ollama')
    setForm((current) => ({ ...current, name: current.name || preset.label, kind: preset.kind, base_url: preset.base_url, model: preset.model, allow_private_network: false, local_only: localPreset }))
    setTestResult(null)
    setModelChoices([])
    setModelDetails([])
    setDiscoveryTruncated(false)
  }

  const confirmPublicEgress = () => {
    const existing = providers.find((provider) => provider.id === editingId)
    return !existing?.local_only || form.local_only || window.confirm(`Disable local-only protection for ${existing?.name || 'this provider'} and allow public provider addresses? Prompts and tool context may leave this machine.`)
  }

  const diagnosticPolicyAllowed = () => {
    const existing = providers.find((provider) => provider.id === editingId)
    if (existing?.local_only && !form.local_only) {
      notify('The saved local-only policy remains enforced for tests and discovery. Save the provider change first to allow public egress.', 'error')
      return false
    }
    return true
  }

  const save = async () => {
    if (!form.name.trim() || !form.base_url.trim() || !form.model.trim()) {
      notify('Name, base URL, and model are required.', 'error')
      return null
    }
    if (!confirmPublicEgress()) return null
    setBusy(true)
    setTestResult(null)
    try {
      const result = editingId ? await api.updateProvider(editingId, payload()) : await api.createProvider(payload())
      setEditingId(result.provider.id)
      setForm((current) => ({ ...current, api_key: '', make_active: result.provider.active }))
      await onChanged()
      notify(editingId ? 'Provider updated.' : 'Provider saved with encrypted credentials.')
      return result.provider
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not save provider.', 'error')
      return null
    } finally {
      setBusy(false)
    }
  }

  const discoverModels = async () => {
    if (!diagnosticPolicyAllowed()) return
    setDiscovering(true)
    setModelChoices([])
    setModelDetails([])
    setDiscoveryTruncated(false)
    try {
      const result = await api.discoverModels({ ...payload(), model: form.model.trim() || 'model-discovery' })
      setModelChoices(result.models)
      setModelDetails(result.model_details)
      setDiscoveryTruncated(result.truncated)
      if (!form.model && result.models.length === 1) setForm((current) => ({ ...current, model: result.models[0] }))
      notify(`Found ${result.models.length} model${result.models.length === 1 ? '' : 's'}${result.truncated ? '; catalog limit reached' : ''}.`)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not discover models.', 'error')
    } finally {
      setDiscovering(false)
    }
  }

  const test = async () => {
    if (!diagnosticPolicyAllowed()) return
    setTesting(true)
    setTestResult(null)
    try {
      let result: any
      if (editingId && !form.api_key) {
        // Save edits first so the test uses the same URL/model and the stored key.
        const saved = await save()
        if (!saved) return
        result = await api.testProvider(saved.id)
      } else {
        result = await api.testProviderPayload(payload())
      }
      setTestResult(result)
      if (!result.ok) notify(result.error || 'Provider test failed.', 'error')
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Provider test failed.'
      setTestResult({ ok: false, error: message })
      notify(message, 'error')
    } finally {
      setTesting(false)
    }
  }

  const activate = async (id: string) => {
    try {
      await api.activateProvider(id)
      await onChanged()
      notify(id === 'demo' ? 'Local demo runtime activated.' : 'Provider activated. New runs will use it.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not activate provider.', 'error')
    }
  }

  const remove = async (provider: Provider) => {
    if (!window.confirm(`Delete ${provider.name}? Its encrypted key will be removed from this server.`)) return
    try {
      await api.deleteProvider(provider.id)
      if (editingId === provider.id) resetForm()
      await onChanged()
      notify('Provider and saved credential deleted.')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not delete provider.', 'error')
    }
  }

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div>
          <div className="eyebrow">BRING YOUR OWN KEY <span className="eyebrow-divider">/</span> PROVIDER-AGNOSTIC RUNTIME</div>
          <h1>Your keys. Your models. Your call.</h1>
          <p>Switch providers without rewriting the agent. Cloud APIs and local OpenAI-compatible servers use the same tool loop.</p>
        </div>
        <button className="primary-button" onClick={resetForm}><Plus size={16} /> Add provider</button>
      </header>

      <section className={`active-provider-banner ${activeProvider?.demo ? 'active-provider-banner--demo' : ''}`}>
        <div className="active-provider-banner__icon">{activeProvider?.demo ? <Zap size={22} /> : <Cloud size={22} />}</div>
        <div><div className="eyebrow">ACTIVE RUNTIME</div><strong>{activeProvider?.name || 'Local demo runtime'}</strong><span>{activeProvider?.demo ? 'Deterministic local intents · no inference · no network model calls' : `${activeProvider?.model} · ${kindLabels[activeProvider?.kind || '']} · ${activeProvider?.local_only ? 'Local-only' : 'Public egress permitted'}`}</span></div>
        {activeProvider?.demo ? <button className="secondary-button" onClick={() => document.getElementById('provider-form')?.scrollIntoView({ behavior: 'smooth' })}>Connect a model <Play size={14} /></button> : <span className="live-badge"><i /> READY FOR RUNS</span>}
      </section>

      <div className="provider-layout">
        <section className="panel provider-list-panel">
          <div className="panel-heading"><div><div className="eyebrow">CREDENTIAL VAULT</div><h3>Configured providers</h3></div><span className="count-badge">{realProviders.length}</span></div>
          <button className={`provider-card provider-card--demo ${activeId === 'demo' ? 'is-active' : ''}`} onClick={() => void activate('demo')}>
            <div className="provider-card__logo"><Zap size={19} /></div><div className="provider-card__info"><strong>Local demo runtime</strong><span>Deterministic · no API key</span><small>Built into ULTRON ONE</small></div>{activeId === 'demo' ? <span className="active-check"><Check size={14} /></span> : <Play size={14} />}
          </button>
          {realProviders.length === 0 && <div className="empty-state empty-state--compact"><KeyRound size={25} /><h3>No cloud keys yet</h3><p>Add a provider or point to a local model server. The demo remains available as a fallback.</p></div>}
          {realProviders.map((provider) => (
            <article key={provider.id} className={`provider-card ${provider.id === activeId ? 'is-active' : ''}`}>
              <div className="provider-card__logo">{provider.kind === 'ollama' ? <Cpu size={19} /> : <Cloud size={19} />}</div>
              <div className="provider-card__info"><strong>{provider.name}</strong><span>{provider.model}</span><small>{kindLabels[provider.kind]} · {provider.has_key ? provider.key_hint : 'No key required'} · {provider.local_only ? 'Local-only' : 'Public egress permitted'}</small></div>
              <div className="provider-card__actions">
                {provider.id === activeId ? <span className="active-check"><Check size={14} /></span> : <button className="icon-button icon-button--small" onClick={() => void activate(provider.id)} title="Activate provider"><Play size={14} /></button>}
                <button className="icon-button icon-button--small" onClick={() => edit(provider)} title="Edit provider"><Pencil size={14} /></button>
                <button className="icon-button icon-button--small icon-button--danger" onClick={() => void remove(provider)} title="Delete provider"><Trash2 size={14} /></button>
              </div>
            </article>
          ))}
          <div className="vault-note"><ShieldCheck size={16} /><p>Keys are encrypted at rest and write-only through the API. The browser receives only a four-character hint.</p></div>
        </section>

        <section className="panel provider-form-panel" id="provider-form">
          <div className="panel-heading"><div><div className="eyebrow">{editingId ? 'EDIT CONNECTION' : 'NEW CONNECTION'}</div><h3>{editingId ? 'Update provider' : 'Connect a model'}</h3></div>{editingId && <button className="text-button" onClick={resetForm}>Cancel edit</button>}</div>
          <div className="preset-label">QUICK PRESETS <span>Examples are editable</span></div>
          <div className="preset-grid">{presets.map((preset) => <button key={preset.id} className={form.kind === preset.kind && form.base_url === preset.base_url ? 'is-selected' : ''} onClick={() => applyPreset(preset)} title={preset.note}><span>{preset.label}</span><small>{preset.note}</small></button>)}</div>
          <div className="form-stack provider-fields">
            <div className="form-row">
              <label className="field"><span>Display name</span><input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder="My OpenRouter" autoComplete="off" /></label>
              <label className="field"><span>Adapter</span><select value={form.kind} onChange={(event) => setForm({ ...form, kind: event.target.value as FormKind })}><option value="openai">OpenAI</option><option value="openai_compatible">OpenAI compatible</option><option value="anthropic">Anthropic native</option><option value="gemini">Gemini native</option><option value="ollama">Ollama / local</option></select></label>
            </div>
            <label className="field"><span>Base URL <em>No credentials or query strings</em></span><input value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} placeholder="https://api.example.com/v1" spellCheck={false} autoComplete="off" /></label>
            <label className="field"><span>Model ID <em>Type any ID or discover it from your endpoint</em></span><div className="provider-model-picker"><input list="provider-model-choices" value={form.model} onChange={(event) => setForm({ ...form, model: event.target.value })} placeholder="provider/model-name" spellCheck={false} autoComplete="off" /><datalist id="provider-model-choices">{modelChoices.map((model) => <option key={model} value={model} />)}</datalist><button type="button" className="secondary-button" onClick={() => void discoverModels()} disabled={discovering || testing || !form.base_url || !['openai', 'openai_compatible', 'ollama'].includes(form.kind)} title="Fetch models from the configured /models endpoint">{discovering ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />}Discover</button></div></label>
            {discoveryTruncated && <p className="form-error">The endpoint catalog exceeded 200 entries; only the first 200 normalized models are shown.</p>}
            {form.model && <div className="model-capability-panel">
              <div className="model-capability-panel__heading"><strong>{selectedModelDetail?.id || form.model}</strong><span>{selectedModelDetail?.context_length ? `${selectedModelDetail.context_length.toLocaleString()} context tokens` : 'Context length unknown'}</span></div>
              <div className="model-capability-grid">
                {Object.entries(capabilityLabels).map(([key, label]) => {
                  const value = selectedModelDetail?.capabilities[key as keyof ModelCapability['capabilities']] ?? null
                  return <span key={key} className={value === null ? 'is-unknown' : value ? 'is-yes' : 'is-no'}>{label}<small>{capabilityText(value)}</small></span>
                })}
              </div>
              <p>{selectedModelDetail?.capability_source === 'endpoint' ? 'Metadata supplied by the endpoint; it is not an interoperability guarantee.' : 'Capabilities are unknown for this manual ID or incomplete catalog entry. Unknown does not mean unsupported.'}</p>
            </div>}
            <label className="field"><span>API key <em>{editingId ? 'Leave blank to keep the saved key' : 'Optional for local servers'}</em></span><div className="password-field"><input type={showKey ? 'text' : 'password'} value={form.api_key} onChange={(event) => setForm({ ...form, api_key: event.target.value })} placeholder={editingId && !form.api_key ? '••••••••  Saved key retained' : 'Paste a key only if this provider requires one'} autoComplete="new-password" spellCheck={false} /><button type="button" className="icon-button icon-button--small" onClick={() => setShowKey((value) => !value)} aria-label={showKey ? 'Hide API key' : 'Show API key'}>{showKey ? <EyeOff size={15} /> : <Eye size={15} />}</button></div></label>
            <label className="checkbox-field"><input type="checkbox" checked={form.allow_private_network} onChange={(event) => setForm({ ...form, allow_private_network: event.target.checked })} /><span>Allow this provider to use private/LAN addresses <em>Opt in only for a model server you own. Loopback needs no extra permission; public endpoints require HTTPS.</em></span></label>
            <label className="checkbox-field"><input type="checkbox" checked={form.local_only} onChange={(event) => setForm({ ...form, local_only: event.target.checked })} /><span>Block public provider addresses (local-only) <em>Enforced after DNS resolution for chats, failover, tests, and discovery. Loopback/private LAN only; LAN still needs the permission above.</em></span></label>
            <label className="checkbox-field"><input type="checkbox" checked={form.make_active} onChange={(event) => setForm({ ...form, make_active: event.target.checked })} /><span>Make this the active provider after saving</span></label>
          </div>
          <LocalModelInventoryPanel baseUrl={form.base_url} apiKey={form.api_key} allowPrivateNetwork={form.allow_private_network} localOnly={form.local_only} runtime={inventoryRuntime} disabled={busy || testing || discovering} onRuntimeChange={setInventoryRuntime} onSelectModel={(id) => { setForm((current) => ({ ...current, model: id })); notify('Model ID filled. Review and save the provider to use it.') }} notify={notify} />
          {testResult && <div className={`test-result ${testResult.ok ? 'test-result--ok' : 'test-result--error'}`}>
            <div>{testResult.ok ? <Check size={15} /> : <RefreshCw size={15} />}<strong>{testResult.ok ? 'Connection verified' : 'Connection failed'}</strong></div>
            <p>{testResult.ok ? testResult.content || 'Provider responded successfully.' : testResult.error}</p>
            <div className="test-result__meta">
              {typeof testResult.latency_ms === 'number' && <span>{testResult.latency_ms} ms</span>}
              {testResult.usage && <span>{testResult.usage.total || 0} total tokens reported</span>}
              <span>{testResult.local_only ? 'Local-only enforced' : 'Public egress permitted'}</span>
            </div>
          </div>}
          <div className="provider-form-actions"><button className="secondary-button" onClick={() => void test()} disabled={testing || busy || !form.name || !form.base_url || !form.model}>{testing ? <LoaderCircle className="spin" size={15} /> : <Play size={15} />} Test connection</button><button className="primary-button" onClick={() => void save()} disabled={busy || testing || !form.name || !form.base_url || !form.model}>{busy ? <LoaderCircle className="spin" size={15} /> : <KeyRound size={15} />}{editingId ? 'Save changes' : 'Save provider'}</button></div>
          <p className="form-footnote">For Ollama or LM Studio, run this app on the same machine as the model server. Browser code never calls your local model directly.</p>
        </section>
      </div>
      <ProviderInsights providers={realProviders} onChanged={onChanged} notify={notify} />
    </div>
  )
}
