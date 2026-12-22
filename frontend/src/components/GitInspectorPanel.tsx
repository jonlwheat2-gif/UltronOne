import { useEffect, useRef, useState } from 'react'
import { AlertTriangle, Check, GitBranch, RefreshCw, ShieldCheck } from 'lucide-react'
import { api } from '../api'
import type { GitInspection } from '../types'

interface GitInspectorPanelProps {
  enabled: boolean
  available: boolean
  onAvailabilityLost?: () => void
}

export default function GitInspectorPanel({ enabled, available, onAvailabilityLost }: GitInspectorPanelProps) {
  const [report, setReport] = useState<GitInspection | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const requestSequence = useRef(0)
  const access = enabled && available

  useEffect(() => {
    if (!access) {
      requestSequence.current += 1
      setReport(null)
      setLoading(false)
      setError('')
    }
  }, [access])

  const inspect = async () => {
    if (!access || loading) return
    const sequence = ++requestSequence.current
    setLoading(true)
    setError('')
    setReport(null) // A refreshed report must never be combined with stale data.
    try {
      const next = await api.gitInspection()
      if (sequence !== requestSequence.current) return
      setReport(next)
    } catch (cause) {
      if (sequence !== requestSequence.current) return
      setReport(null)
      setError(cause instanceof Error ? cause.message : 'Git inspection failed.')
      const status = typeof cause === 'object' && cause !== null && 'status' in cause
        ? (cause as { status?: unknown }).status
        : undefined
      if (status === 403 || status === 503) onAvailabilityLost?.()
    } finally {
      if (sequence === requestSequence.current) setLoading(false)
    }
  }

  return (
    <section className="panel git-inspector-panel" aria-labelledby="git-inspector-title">
      <div className="section-heading">
        <div>
          <h3 id="git-inspector-title"><GitBranch size={17} /> Git Sentinel</h3>
          <p>Fixed-root, read-only metadata for this checkout.</p>
        </div>
        <ShieldCheck size={19} />
      </div>
      <div className="git-inspector-panel__boundary">
        <AlertTriangle size={16} />
        <p>
          Inspection runs only when you press Inspect repository. No fetch, commit, patch, file-content,
          raw diff, repository path, or raw Git error is exposed. A non-worktree fixed root returns
          an explicit error. Results are separate Git commands, not an atomic snapshot, and repository
          text is untrusted.
        </p>
      </div>
      {!available && (
        <p className="inventory-warning" role="status">
          Git or the fixed root directory is unavailable. Any saved inspection opt-in is revoked;
          no alternative repository path can be entered here.
        </p>
      )}
      {!enabled && available && (
        <p className="inventory-note">
          Inspection is disabled. Use the Git Sentinel switch above and type ENABLE GIT INSPECTION.
          Enabling access does not itself run Git or display repository data.
        </p>
      )}
      {enabled && available && (
        <div className="git-inspector-panel__controls">
          <button className="secondary-button" type="button" onClick={inspect} disabled={loading}>
            <RefreshCw size={14} className={loading ? 'spin' : undefined} />
            {loading ? 'Inspecting…' : report ? 'Inspect again' : 'Inspect repository'}
          </button>
          <span className="inventory-note">Explicit, on-demand access; no background polling.</span>
        </div>
      )}
      {error && <p className="form-error" role="alert">{error}</p>}
      {report && access && (
        <div className="git-inspector-result">
          <div className="git-inspector-result__summary">
            <div>
              <span className="inventory-note">Current branch</span>
              <strong>{report.detached ? 'Detached HEAD' : report.branch || 'Unborn branch'}</strong>
            </div>
            <div>
              <span className="inventory-note">HEAD</span>
              <code>{report.head?.slice(0, 12) || 'No commits'}</code>
            </div>
            <div>
              <span className="inventory-note">Diff check</span>
              <strong>{report.diff_check === 'clean' ? <><Check size={13} /> Clean</> : report.diff_check.replaceAll('_', ' ')}</strong>
            </div>
            <time className="inventory-note" dateTime={report.captured_at}>
              Captured {new Date(report.captured_at).toLocaleString()}
            </time>
          </div>
          {(report.status_truncated || report.diff_truncated || report.branches_truncated) && (
            <p className="inventory-warning">
              One or more lists are capped. Totals are shown, but omitted entries are not included.
            </p>
          )}
          {report.filters_disabled > 0 && (
            <p className="inventory-warning">
              {report.filters_disabled} local filter {report.filters_disabled === 1 ? 'driver was' : 'drivers were'} disabled.
              Filter-dependent status or diff statistics can differ from a normal Git command.
            </p>
          )}
          <div className="inventory-grid">
            <div>
              <h4>Working tree <span>{report.status.length} of {report.status_total}</span></h4>
              {report.status.length === 0 ? <p className="inventory-note">No status entries.</p> : report.status.map((entry, index) => (
                <div className="inventory-row" key={`${entry.code}-${entry.path}-${index}`}>
                  <strong>{entry.path}</strong>
                  <small>Status code: {JSON.stringify(entry.code)}</small>
                </div>
              ))}
            </div>
            <div>
              <h4>Diff statistics <span>{report.diff.length} of {report.diff_total}</span></h4>
              <p className="inventory-note">Line counts only; no source or patch is returned.</p>
              {report.diff.length === 0 ? <p className="inventory-note">No tracked diff entries.</p> : report.diff.map((entry, index) => (
                <div className="inventory-row" key={`${entry.path}-${index}`}>
                  <strong>{entry.path}</strong>
                  <small>{entry.binary ? 'Binary file; line counts unavailable' : `+${entry.additions} / −${entry.deletions}`}</small>
                </div>
              ))}
            </div>
            <div>
              <h4>Local branches <span>{report.branches.length}{report.branches_truncated ? '+' : ''}</span></h4>
              {report.branches.length === 0 ? <p className="inventory-note">No local branches.</p> : report.branches.map((branch) => (
                <div className="inventory-row" key={branch}><strong>{branch}</strong></div>
              ))}
            </div>
            <div>
              <h4>Recent commit subjects <span>up to 5</span></h4>
              {report.commits.length === 0 ? <p className="inventory-note">No commit subjects available.</p> : report.commits.map((commit) => (
                <div className="inventory-row" key={commit.id}>
                  <strong>{commit.subject || '(empty subject)'}</strong>
                  <small>{commit.short_id}</small>
                </div>
              ))}
            </div>
          </div>
          <button className="secondary-button inventory-refresh" type="button" onClick={inspect} disabled={loading}>
            <RefreshCw size={14} /> Refresh on demand
          </button>
          <p className="inventory-note">{report.note}</p>
        </div>
      )}
    </section>
  )
}
