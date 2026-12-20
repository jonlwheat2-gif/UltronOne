import { useCallback, useEffect, useState } from 'react'
import { Activity, ArrowDown, ArrowUp, Cloud, LoaderCircle, ShieldCheck, Trash2 } from 'lucide-react'
import { api } from '../api'
import type { Provider, ProviderRouting, ProviderUsageSummary } from '../types'
import { completeProviderOrder } from '../providerUtils'

interface ProviderInsightsProps {
  providers: Provider[]
  onChanged: () => void | Promise<void>
  notify: (message: string, kind?: 'success' | 'error') => void
}

export default function ProviderInsights({ providers, onChanged, notify }: ProviderInsightsProps) {
  const [routing, setRouting] = useState<ProviderRouting | null>(null)
  const [usage, setUsage] = useState<ProviderUsageSummary | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      const [routingResult, usageResult] = await Promise.all([api.providerRouting(), api.providerUsage()])
      setRouting(routingResult)
      setUsage(usageResult)
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not load provider insights.')
    }
  }, [])

  useEffect(() => { void load() }, [load, providers])

  const currentOrder = () => completeProviderOrder(routing?.order || [], providers)
  const currentPolicies = () => Object.fromEntries(providers.map((provider) => [
    provider.id,
    routing?.local_only[provider.id] ?? provider.local_only,
  ]))
  const saveRouting = async (order: string[], policies: Record<string, boolean>, message: string) => {
    setBusy(true)
    setError('')
    try {
      const updated = await api.updateProviderRouting(order, policies)
      setRouting(updated)
      await onChanged()
      notify(message)
    } catch (reason) {
      const text = reason instanceof Error ? reason.message : 'Could not update provider routing.'
      setError(text)
      notify(text, 'error')
    } finally {
      setBusy(false)
    }
  }

  const move = (id: string, direction: -1 | 1) => {
    const order = currentOrder()
    const index = order.indexOf(id)
    const target = index + direction
    if (index < 0 || target < 0 || target >= order.length || busy) return
    const current = order[index]
    order[index] = order[target]
    order[target] = current
    void saveRouting(order, currentPolicies(), 'Failover order updated.')
  }

  const toggleLocalOnly = (provider: Provider) => {
    const policies = currentPolicies()
    const enabled = !policies[provider.id]
    if (!enabled && !window.confirm(`Allow ${provider.name} to send prompts and tool context to public provider addresses? Local-only protection will be disabled.`)) return
    policies[provider.id] = enabled
    void saveRouting(currentOrder(), policies, `${provider.name} ${enabled ? 'is local-only' : 'can use public provider addresses'}.`)
  }

  const toggleFailover = async () => {
    if (!routing || busy) return
    setBusy(true)
    setError('')
    try {
      await api.updateSettings({ provider_failover: !routing.failover_enabled })
      await onChanged()
      await load()
      notify(`Provider failover ${routing.failover_enabled ? 'disabled' : 'enabled'}.`)
    } catch (reason) {
      const text = reason instanceof Error ? reason.message : 'Could not update failover.'
      setError(text)
      notify(text, 'error')
    } finally {
      setBusy(false)
    }
  }

  const resetRouting = async () => {
    const confirmation = window.prompt('Type RESET ROUTING to discard saved route order, disable failover, and make every provider local-only. Provider credentials and conversations are not deleted.')
    if (confirmation !== 'RESET ROUTING' || busy) return
    setBusy(true)
    setError('')
    try {
      const updated = await api.resetProviderRouting(confirmation)
      setRouting(updated)
      await onChanged()
      await load()
      notify('Routing reset: failover is off and every provider is local-only.')
    } catch (reason) {
      const text = reason instanceof Error ? reason.message : 'Could not reset provider routing.'
      setError(text)
      notify(text, 'error')
    } finally {
      setBusy(false)
    }
  }

  const clearUsage = async () => {
    const confirmation = window.prompt('Type CLEAR USAGE to remove recorded provider call metadata. This does not delete conversations or provider credentials.')
    if (confirmation !== 'CLEAR USAGE' || busy) return
    setBusy(true)
    setError('')
    try {
      const result = await api.clearProviderUsage(confirmation)
      await load()
      notify(`Removed ${result.removed} provider telemetry event${result.removed === 1 ? '' : 's'}.`)
    } catch (reason) {
      const text = reason instanceof Error ? reason.message : 'Could not clear provider usage.'
      setError(text)
      notify(text, 'error')
    } finally {
      setBusy(false)
    }
  }

  const orderedProviders = currentOrder()
    .map((id) => providers.find((provider) => provider.id === id))
    .filter((provider): provider is Provider => Boolean(provider))

  return (
    <div className="provider-insights">
      {error && <div className="form-error" role="alert">{error}</div>}
      <section className="panel provider-routing-panel">
        <div className="panel-heading">
          <div><div className="eyebrow">INSPECTABLE ROUTING · SERVER ENFORCED</div><h3>Failover order and egress policy</h3></div>
          <ShieldCheck size={19} />
        </div>
        <p className="muted-copy">Failover is opt-in and only runs before tools. Manual provider selection never fails over. Local-only blocks public addresses after DNS resolution; private/LAN access still requires its separate permission.</p>
        <label className="checkbox-field">
          <input type="checkbox" checked={routing?.failover_enabled || false} disabled={!routing || busy} onChange={() => void toggleFailover()} />
          <span>Enable ordered provider failover <em>The active provider is attempted first; backups follow the order below.</em></span>
        </label>
        <div className="provider-route-list">
          {orderedProviders.map((provider, index) => {
            const localOnly = routing?.local_only[provider.id] ?? provider.local_only
            return (
              <div className="provider-route-row" key={provider.id}>
                <span className="provider-route-row__order">{index + 1}</span>
                <div><strong>{provider.name}</strong><small>{provider.model} · {localOnly ? 'Local-only' : 'Public egress permitted'}</small></div>
                <div className="provider-route-row__actions">
                  <button className="icon-button icon-button--small" disabled={busy || index === 0} onClick={() => move(provider.id, -1)} aria-label={`Move ${provider.name} earlier`}><ArrowUp size={14} /></button>
                  <button className="icon-button icon-button--small" disabled={busy || index === orderedProviders.length - 1} onClick={() => move(provider.id, 1)} aria-label={`Move ${provider.name} later`}><ArrowDown size={14} /></button>
                  <button className="secondary-button" disabled={busy} onClick={() => toggleLocalOnly(provider)}>{localOnly ? <ShieldCheck size={13} /> : <Cloud size={13} />}{localOnly ? 'Local-only on' : 'Local-only off'}</button>
                </div>
              </div>
            )
          })}
          {orderedProviders.length === 0 && <p className="muted-copy">Add a provider to configure routing.</p>}
        </div>
        {routing && <p className="form-footnote">{routing.note}</p>}
        <button className="text-button provider-reset-button" disabled={busy} onClick={() => void resetRouting()}>Reset routing safely</button>
      </section>

      <section className="panel provider-usage-panel">
        <div className="panel-heading">
          <div><div className="eyebrow">LOCAL CALL METADATA · NO COST INFERENCE</div><h3>Provider usage</h3></div>
          <Activity size={19} />
        </div>
        <div className="provider-usage-panel__actions">
          <p className="muted-copy">Actual model calls only; test-connection calls, prompts, responses, tool arguments, and credentials are excluded.</p>
          <button className="secondary-button" disabled={busy || !usage?.providers.length} onClick={() => void clearUsage()}><Trash2 size={13} /> Clear usage</button>
        </div>
        {usage?.limit_reached && <p className="form-error">The 5,000-event reading limit was reached. Clear older telemetry for a complete current view.</p>}
        <div className="provider-usage-grid">
          {usage?.providers.map((item) => (
            <article className="provider-usage-card" key={item.provider_id}>
              <div className="provider-usage-card__heading"><div><strong>{item.provider_name}</strong><small>{item.models.join(', ') || item.model || 'Unknown model'}</small><small>{item.configured ? `Current policy: ${item.local_only ? 'local-only' : 'public egress permitted'}` : 'Deleted provider'}</small><small>Last call: {item.last_call_local_only ? 'local-only' : 'public egress permitted'}</small></div>{!item.configured && <span className="mini-badge">Deleted</span>}</div>
              <div className="provider-usage-card__stats">
                <span><strong>{item.calls}</strong> calls</span>
                <span><strong>{item.successful}</strong> succeeded</span>
                <span><strong>{item.errors}</strong> errors</span>
                <span><strong>{item.average_latency_ms.toLocaleString()}</strong> ms avg</span>
                <span><strong>{item.total_tokens.toLocaleString()}</strong> tokens</span>
                <span><strong>{item.fallback_successes}/{item.fallback_attempts}</strong> fallbacks</span>
              </div>
              <small>{item.input_tokens.toLocaleString()} input · {item.output_tokens.toLocaleString()} output · last {new Date(item.last_used_at).toLocaleString()}</small>
              {item.error_kinds.length > 0 && <small>Error categories: {item.error_kinds.join(', ')}</small>}
            </article>
          ))}
        </div>
        {!usage && !error && <p className="muted-copy"><LoaderCircle className="spin" size={13} /> Loading local usage metadata…</p>}
        {usage && usage.providers.length === 0 && <div className="empty-state empty-state--compact"><Activity size={22} /><h3>No recorded model calls</h3><p>Usage appears after a provider-backed agent run. Connectivity tests are not added to this history.</p></div>}
        {usage && <p className="form-footnote">{usage.note}</p>}
      </section>
    </div>
  )
}
