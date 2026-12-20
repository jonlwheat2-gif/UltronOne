import { useEffect, useRef, useState } from 'react'
import { Cpu, LoaderCircle, RefreshCw, ShieldCheck } from 'lucide-react'
import { api } from '../api'
import { formatBytes } from '../providerUtils'
import type { LocalModelInventory, LocalModelRuntime } from '../types'

interface LocalModelInventoryPanelProps {
  baseUrl: string
  apiKey: string
  allowPrivateNetwork: boolean
  localOnly: boolean
  runtime: LocalModelRuntime
  disabled: boolean
  onRuntimeChange: (runtime: LocalModelRuntime) => void
  onSelectModel: (id: string) => void
  notify: (message: string, kind?: 'success' | 'error') => void
}

const runningLabel = (value: boolean | null) => value === null ? 'Running unknown' : value ? 'Running' : 'Not running'

export default function LocalModelInventoryPanel({
  baseUrl,
  apiKey,
  allowPrivateNetwork,
  localOnly,
  runtime,
  disabled,
  onRuntimeChange,
  onSelectModel,
  notify,
}: LocalModelInventoryPanelProps) {
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<LocalModelInventory | null>(null)
  const [error, setError] = useState('')
  const requestVersion = useRef(0)

  useEffect(() => {
    requestVersion.current += 1
    setBusy(false)
    setResult(null)
    setError('')
    return () => { requestVersion.current += 1 }
  }, [baseUrl, apiKey, allowPrivateNetwork, localOnly, runtime])

  const inspect = async () => {
    if (!localOnly) {
      setError('Enable local-only before inspecting a local model endpoint. Inventory always refuses public targets.')
      return
    }
    const version = ++requestVersion.current
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const inventory = await api.inspectLocalModels({
        runtime,
        base_url: baseUrl.trim(),
        api_key: apiKey || null,
        allow_private_network: allowPrivateNetwork,
      })
      if (version !== requestVersion.current) return
      setResult(inventory)
      notify(`Read ${inventory.model_count} endpoint-reported model${inventory.model_count === 1 ? '' : 's'}; no model operation was performed.`)
    } catch (reason) {
      if (version !== requestVersion.current) return
      const message = reason instanceof Error ? reason.message : 'Could not inspect the local model endpoint.'
      setResult(null)
      setError(message)
      notify(message, 'error')
    } finally {
      if (version === requestVersion.current) setBusy(false)
    }
  }

  return (
    <section className="local-inventory" aria-labelledby="local-inventory-heading">
      <div className="local-inventory__heading">
        <div><div className="eyebrow">READ-ONLY LOCAL LIFECYCLE</div><h4 id="local-inventory-heading">Inspect local models</h4></div>
        <Cpu size={18} />
      </div>
      <p>Explicit GET inspection only. No automatic network scan, runtime startup, model pull, deletion, or inference. Saved keys are not retrieved; only a key currently entered above is used.</p>
      <div className="local-inventory__controls">
        <label className="field"><span>Selected runtime <em>Not auto-detected</em></span><select value={runtime} disabled={busy || disabled} onChange={(event) => onRuntimeChange(event.target.value as LocalModelRuntime)}><option value="ollama">Ollama · /api/tags + /api/ps</option><option value="lmstudio">LM Studio compatible · /models</option></select></label>
        <button type="button" className="secondary-button" disabled={disabled || busy || !baseUrl.trim() || !localOnly} onClick={() => void inspect()}>{busy ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />} Inspect models</button>
      </div>
      {!localOnly && <p className="form-footnote">Enable “Block public provider addresses” to inspect. Private/LAN targets also need the separate permission above.</p>}
      {error && <div className="form-error" role="alert">{error}</div>}
      {result && <div className="local-inventory__results" aria-live="polite">
        <div className="local-inventory__summary"><strong>{result.model_count} endpoint-reported model{result.model_count === 1 ? '' : 's'}</strong><span>{result.running_count === null ? 'Running state unknown' : `${result.running_count} reported running`}</span><span>{result.scope === 'ollama_installed_and_running' ? 'Ollama installed list' : 'Compatible endpoint catalog'}</span></div>
        {result.truncated && <p className="form-error">The inventory exceeded 200 entries per response; only the first 200 normalized entries are shown.</p>}
        {result.warnings.map((warning, index) => <p className="local-inventory__warning" key={`${index}-${warning}`}>{warning}</p>)}
        <div className="local-model-grid">
          {result.models.map((model) => <article className="local-model-card" key={model.id}>
            <div className="local-model-card__heading"><strong>{model.id}</strong><span className={model.running === true ? 'is-running' : model.running === false ? 'is-stopped' : 'is-unknown'}>{runningLabel(model.running)}</span></div>
            <div className="local-model-card__metadata">
              <span>Disk <strong>{formatBytes(model.size_bytes)}</strong></span>
              <span>VRAM <strong>{formatBytes(model.size_vram_bytes)}</strong></span>
              <span>Parameters <strong>{model.parameter_size || 'Unknown'}</strong></span>
              <span>Quantization <strong>{model.quantization_level || 'Unknown'}</strong></span>
              <span>Context <strong>{model.context_length ? `${model.context_length.toLocaleString()} tokens` : 'Unknown'}</strong></span>
              <span>Family <strong>{model.family || 'Unknown'}</strong></span>
            </div>
            {model.modified_at && <small>Modified: {model.modified_at}</small>}
            {model.expires_at && <small>Running expiry: {model.expires_at}</small>}
            <small>Capabilities: {model.capability_source === 'endpoint' ? 'endpoint-supplied; not an interoperability guarantee' : 'unknown; not inferred from disk metadata'}</small>
            <button type="button" className="text-button" onClick={() => onSelectModel(model.id)}>Use this model ID</button>
          </article>)}
        </div>
        {result.model_count === 0 && <div className="empty-state empty-state--compact"><ShieldCheck size={20} /><h3>No models reported</h3><p>The endpoint returned an empty list. Nothing was downloaded or started.</p></div>}
        <p className="form-footnote">{result.note}</p>
      </div>}
    </section>
  )
}
