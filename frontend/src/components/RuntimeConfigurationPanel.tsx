import { useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Info, LoaderCircle, RefreshCw, ShieldCheck } from 'lucide-react'
import { api } from '../api'
import type { RuntimeConfiguration } from '../types'

function endpoint(host: string, port: number) {
  return `${host.includes(':') && !host.startsWith('[') ? `[${host}]` : host}:${port}`
}

export default function RuntimeConfigurationPanel() {
  const [configuration, setConfiguration] = useState<RuntimeConfiguration | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    void api.runtimeConfiguration().then(result => {
      if (active) setConfiguration(result)
    }).catch(reason => {
      if (active) {
        setConfiguration(null)
        setError(reason instanceof Error ? reason.message : 'Could not load runtime configuration.')
      }
    }).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [revision])

  return (
    <section className="panel settings-section runtime-configuration" aria-labelledby="runtime-configuration-title">
      <div className="panel-heading">
        <div><div className="eyebrow">EFFECTIVE RUNTIME</div><h3 id="runtime-configuration-title">Configuration checklist</h3></div>
        <button className="icon-button" type="button" aria-label="Refresh runtime configuration" title="Refresh read-only diagnostics" onClick={() => setRevision(value => value + 1)} disabled={loading}><RefreshCw size={17} className={loading ? 'spin' : undefined} /></button>
      </div>
      <p className="muted-copy">Inspect the non-secret values this process started with. This is not an editor; environment changes require a restart, and provider connectivity is not tested here.</p>
      {loading && <p className="muted-copy" role="status"><LoaderCircle className="spin" size={14} /> Loading effective configuration…</p>}
      {error && <div role="alert"><p className="field-warning">{error}</p><button className="secondary-button" type="button" onClick={() => setRevision(value => value + 1)}>Try again</button></div>}
      {configuration && !loading && <>
        <div className="runtime-configuration__endpoints">
          <div><span>Backend listener</span><code>{endpoint(configuration.listener.host, configuration.listener.port)}</code><small>{configuration.listener.loopback ? 'Loopback' : 'Non-loopback · review allowlists'}</small></div>
          <div><span>Vite development port</span><code>{configuration.frontend.development_port}</code><small>Backend env · proxy uses ULTRON_PORT</small></div>
          <div><span>Vite preview port</span><code>{configuration.frontend.preview_port}</code><small>Backend env · strict in Vite config</small></div>
          <div><span>Active model</span><code>{configuration.runtime.active_provider}</code><small>{configuration.runtime.provider_failover ? 'Opt-in failover enabled' : 'No automatic failover'}</small></div>
        </div>
        <ul className="runtime-checklist">
          {configuration.checks.map(check => {
            const StatusIcon = check.status === 'ready' ? CheckCircle2 : check.status === 'attention' ? AlertTriangle : Info
            return <li key={check.id} data-status={check.status}>
              <StatusIcon size={16} aria-hidden="true" />
              <div><strong>{check.label}<span>{check.status}</span></strong><p>{check.detail}</p></div>
            </li>
          })}
        </ul>
        <details className="runtime-configuration__details">
          <summary>Effective non-secret settings</summary>
          <dl>
            <div><dt>Data directory</dt><dd><code>{configuration.storage.data_dir}</code></dd></div>
            <div><dt>Database</dt><dd><code>{configuration.storage.database_path}</code><small>Schema v{configuration.storage.schema_version}</small></dd></div>
            <div><dt>Workspace</dt><dd><code>{configuration.storage.workspace_dir}</code></dd></div>
            <div><dt>Default timezone</dt><dd>{configuration.runtime.timezone}</dd></div>
            <div><dt>API token</dt><dd>{configuration.security.api_token_configured ? 'Configured · value hidden' : 'Not configured'}</dd></div>
            <div><dt>Credential key source</dt><dd>{configuration.security.master_key_source === 'environment' ? 'External environment · value hidden' : configuration.security.master_key_source === 'local_file' ? 'Local key file · value hidden' : 'Missing · attention required'}</dd></div>
            <div><dt>Native shell</dt><dd>{configuration.runtime.native_shell ? 'Supervised marker enabled' : 'Browser mode'}</dd></div>
            <div><dt>API documentation</dt><dd>{configuration.security.api_docs_enabled ? 'Enabled' : 'Disabled'}</dd></div>
            <div><dt>Additional allowed hosts</dt><dd>{configuration.security.allowed_hosts.length ? configuration.security.allowed_hosts.join(', ') : 'None'}</dd></div>
            <div><dt>Allowed browser origins</dt><dd>{configuration.security.cors_origins.join(', ')}</dd></div>
          </dl>
        </details>
        <p className="runtime-configuration__privacy"><ShieldCheck size={14} /> API tokens, master keys, and provider credentials are never returned by this endpoint.</p>
        <p className="muted-copy">{configuration.note}</p>
      </>}
    </section>
  )
}
