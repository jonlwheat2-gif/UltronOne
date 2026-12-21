import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock3,
  History,
  RefreshCw,
  ShieldCheck,
  Wrench,
} from 'lucide-react'
import { api } from '../api'
import type {
  AgentRunHistoryDetail,
  AgentRunHistoryList,
  AgentRunHistorySummary,
  AgentRunJournalEntry,
} from '../types'

interface RunsPageProps {
  dataVersion: number
  activeRun: string | null
  notify: (message: string, kind?: 'success' | 'error') => void
}

type RunFilter = 'all' | 'active' | 'finished'

const PAGE_SIZE = 25

const isActive = (run: AgentRunHistorySummary) => (
  run.active || run.status === 'running' || run.status === 'awaiting_approval'
)

const formatDate = (value: string | null) => {
  if (!value) return 'Not recorded'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Unknown time' : date.toLocaleString()
}

const statusLabel = (status: string) => status.replaceAll('_', ' ')

/** Render explicit safe fields, never arbitrary journal JSON. */
function journalSummary(entry: AgentRunJournalEntry): string {
  const data = entry.data
  switch (entry.kind) {
    case 'run_started':
      return `Status: ${data.status || 'running'}`
    case 'provider_selected':
      return [data.provider, data.model].filter(Boolean).join(' · ') || 'Provider metadata omitted'
    case 'approval_requested': {
      const count = data.call_count ?? 0
      const names = data.tool_names?.length ? ` · ${data.tool_names.join(', ')}` : ''
      return `${count} exact call${count === 1 ? '' : 's'}${names} · arguments omitted`
    }
    case 'approval_decided':
      return `Decision: ${data.decision || 'not recorded'} · ${data.call_count ?? 0} calls`
    case 'provider_fallback':
      return `${[data.provider, data.model].filter(Boolean).join(' · ') || 'Provider metadata omitted'} · before tools: ${data.before_tools ? 'yes' : 'not recorded'}`
    case 'tool_started':
      return `${data.tool || 'Unknown tool'} · start recorded; finish not implied`
    case 'tool_completed':
      return `${data.tool || 'Unknown tool'} · ${data.status || 'status not recorded'}`
    case 'cancel_requested':
      return `Source: ${data.source || 'not recorded'}`
    case 'run_completed':
      return `Terminal status: ${data.status || 'not recorded'}`
    case 'run_cancelled':
      return `Reason: ${data.reason || 'cancelled'}`
    case 'run_failed':
      return `Error category: ${data.error_kind || 'unexpected'} · raw error omitted`
    case 'runtime_restarted':
      return `Recovery: failed closed · authorization resumed: ${data.authorization_resumed ? 'yes' : 'no'}`
    default:
      return 'No additional metadata'
  }
}

export default function RunsPage({ dataVersion, activeRun, notify }: RunsPageProps) {
  const [listing, setListing] = useState<AgentRunHistoryList | null>(null)
  const [offset, setOffset] = useState(0)
  const [filter, setFilter] = useState<RunFilter>('all')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [detail, setDetail] = useState<AgentRunHistoryDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)

  useEffect(() => {
    let disposed = false
    setLoading(true)
    setLoadError('')
    api.agentRuns(PAGE_SIZE, offset).then((result) => {
      if (disposed) return
      setListing(result)
      setSelectedId((current) => (
        current && result.runs.some((run) => run.id === current)
          ? current
          : result.runs[0]?.id || null
      ))
    }).catch((error) => {
      if (disposed) return
      const message = error instanceof Error ? error.message : 'Could not load run history.'
      setLoadError(message)
      notify(message, 'error')
    }).finally(() => {
      if (!disposed) setLoading(false)
    })
    return () => { disposed = true }
  }, [offset, dataVersion, activeRun, reloadKey, notify])

  useEffect(() => {
    let disposed = false
    setDetail(null)
    setDetailError('')
    if (!selectedId) {
      setDetailLoading(false)
      return () => { disposed = true }
    }
    setDetailLoading(true)
    api.agentRunHistory(selectedId).then((result) => {
      if (!disposed) setDetail(result)
    }).catch((error) => {
      if (disposed) return
      const message = error instanceof Error ? error.message : 'Could not load run details.'
      setDetailError(message)
      notify(message, 'error')
    }).finally(() => {
      if (!disposed) setDetailLoading(false)
    })
    return () => { disposed = true }
  }, [selectedId, dataVersion, activeRun, reloadKey, notify])

  const runs = useMemo(() => listing?.runs || [], [listing])
  const visibleRuns = runs.filter((run) => {
    if (filter === 'active') return isActive(run)
    if (filter === 'finished') return !isActive(run)
    return true
  })
  const unknownTools = detail?.tools.filter((tool) => tool.outcome_unknown > 0) || []
  const total = listing?.total || 0
  const first = total === 0 || runs.length === 0 ? 0 : offset + 1
  const last = offset + runs.length

  const changePage = (nextOffset: number) => {
    setOffset(nextOffset)
    setSelectedId(null)
    setDetail(null)
  }

  return (
    <div className="runs-page">
      <header className="page-header">
        <div>
          <span className="eyebrow">DURABLE LOCAL HISTORY</span>
          <h1>Run history</h1>
          <p>Inspect bounded run metadata and safety journals. Conversation content, exact tool arguments/results, credentials, and raw errors stay out of this view.</p>
        </div>
        <button className="secondary-button" onClick={() => setReloadKey((value) => value + 1)}>
          <RefreshCw size={15} className={loading ? 'spin' : ''} /> Refresh
        </button>
      </header>

      <div className="run-history-boundary">
        <ShieldCheck size={17} />
        <p><strong>Read-only by design.</strong> No retry or approval-resume controls are offered. Pending authorization is process-local and fails closed on restart; an interrupted tool outcome may be unknown.</p>
      </div>

      <div className="run-history-layout">
        <section className="panel run-history-list-panel" aria-label="Run history list">
          <div className="panel-heading">
            <div><span className="eyebrow">LOCAL RUNS</span><h3>Latest activity</h3></div>
            <History size={17} />
          </div>
          <div className="filter-tabs run-history-filters" role="group" aria-label="Filter current page by status">
            {(['all', 'active', 'finished'] as RunFilter[]).map((value) => (
              <button key={value} className={filter === value ? 'is-active' : ''} aria-pressed={filter === value} onClick={() => setFilter(value)}>
                {value === 'all' ? 'All' : value === 'active' ? 'Active' : 'Finished'}
              </button>
            ))}
          </div>
          <p className="run-history-filter-note">Status filters apply only to the current 25-run page; pagination totals include all runs.</p>

          {loading && <div className="loading-state" role="status">Loading run history…</div>}
          {loadError && <div className="run-history-error" role="alert">{loadError}</div>}
          {!loading && !loadError && visibleRuns.length === 0 && (
            <div className="empty-state empty-state--compact">
              <History size={25} />
              <h3>No runs in this view</h3>
              <p>{runs.length ? 'Choose another status filter.' : 'Agent runs will appear here after you send a directive.'}</p>
            </div>
          )}
          <div className="run-history-list">
            {visibleRuns.map((run) => (
              <button
                key={run.id}
                className={`run-history-item ${selectedId === run.id ? 'is-selected' : ''}`}
                aria-label={`Inspect run ${run.id}`}
                aria-pressed={selectedId === run.id}
                onClick={() => setSelectedId(run.id)}
              >
                <span className="run-history-item__heading">
                  <strong>Run {run.id.slice(0, 8)}</strong>
                  <span className={`run-state run-state--${run.status}`}><span className="status-dot" />{statusLabel(run.status)}</span>
                </span>
                <span className="run-history-item__meta">{formatDate(run.created_at)} · {run.provider || 'Provider not recorded'}</span>
                <span className="run-history-item__meta">Session {run.session_id.slice(0, 8)} · {run.journal_entries} journal entr{run.journal_entries === 1 ? 'y' : 'ies'}</span>
                {run.error_kind && <span className="run-history-item__error">Error category: {run.error_kind}</span>}
              </button>
            ))}
          </div>

          <div className="run-history-pagination">
            <span>{first}–{last} of {total}</span>
            <div>
              <button className="icon-button" aria-label="Previous run page" disabled={offset === 0} onClick={() => changePage(Math.max(0, offset - PAGE_SIZE))}><ChevronLeft size={16} /></button>
              <button className="icon-button" aria-label="Next run page" disabled={!listing?.has_more} onClick={() => changePage(offset + PAGE_SIZE)}><ChevronRight size={16} /></button>
            </div>
          </div>
          <p className="run-history-retention">25 runs/page · {listing?.run_journal_limit || 100} journal entries/run · {listing?.journal_limit || 5000} retained journal events</p>
        </section>

        <section className="panel run-history-detail-panel" aria-label="Run history detail">
          {!selectedId && !detailLoading && <div className="empty-state empty-state--tall"><Clock3 size={28} /><h3>Select a run</h3><p>Its metadata-only lifecycle journal will appear here.</p></div>}
          {detailLoading && <div className="loading-state" role="status">Loading run journal…</div>}
          {detailError && <div className="run-history-error" role="alert">{detailError}</div>}
          {detail && !detailLoading && (
            <>
              <div className="panel-heading run-history-detail__heading">
                <div><span className="eyebrow">RUN DETAIL</span><h3>Run {detail.run.id.slice(0, 8)}</h3></div>
                <span className={`run-state run-state--${detail.run.status}`}><span className="status-dot" />{statusLabel(detail.run.status)}</span>
              </div>
              <dl className="run-history-metadata">
                <div><dt>Run ID</dt><dd><code>{detail.run.id}</code></dd></div>
                <div><dt>Session ID</dt><dd><code>{detail.run.session_id}</code></dd></div>
                <div><dt>Created</dt><dd>{formatDate(detail.run.created_at)}</dd></div>
                <div><dt>Completed</dt><dd>{formatDate(detail.run.completed_at)}</dd></div>
                <div><dt>Provider</dt><dd>{detail.run.provider || 'Not recorded'}</dd></div>
                <div><dt>Model</dt><dd>{detail.run.model || 'Not recorded'}</dd></div>
                <div><dt>Live task</dt><dd>{detail.run.active ? 'Active in this process' : 'Not active'}</dd></div>
                <div><dt>Error category</dt><dd>{detail.run.error_kind || 'Not recorded'} · raw error omitted</dd></div>
              </dl>

              {!detail.journal_available && <div className="run-history-notice"><Clock3 size={15} /><p><strong>No readable lifecycle journal.</strong> Only existing run-row metadata is available; no events have been fabricated. This can reflect an older run, retention pruning, or missing best-effort journal writes.</p></div>}
              {detail.journal_truncated && <div className="run-history-notice run-history-notice--warning"><AlertTriangle size={15} /><p>Retention limits may have removed older entries. Tool counts may be incomplete.</p></div>}
              {detail.invalid_journal_entries > 0 && <div className="run-history-notice run-history-notice--warning"><AlertTriangle size={15} /><p>{detail.invalid_journal_entries} unreadable journal entr{detail.invalid_journal_entries === 1 ? 'y was' : 'ies were'} omitted.</p></div>}
              {unknownTools.length > 0 && <div className="run-history-notice run-history-notice--warning"><AlertTriangle size={15} /><p><strong>Outcome unknown:</strong> {unknownTools.map((tool) => tool.name).join(', ')} started without a retained finish. Inspect the conversation before any manual action; no automatic retry is available.</p></div>}

              <div className="run-journal-section">
                <div className="run-history-section-heading"><h3>Lifecycle journal</h3><span>{detail.journal.length} retained</span></div>
                {detail.journal.length === 0 ? <p className="muted-copy">No readable journal entries.</p> : (
                  <ol className="run-journal-list">
                    {detail.journal.map((entry) => (
                      <li key={entry.id}>
                        <span className="run-journal-list__marker">{entry.kind === 'run_completed' ? <CheckCircle2 size={13} /> : <Clock3 size={13} />}</span>
                        <div><strong>{entry.title}</strong><p>{journalSummary(entry)}</p><time>{formatDate(entry.created_at)}</time></div>
                      </li>
                    ))}
                  </ol>
                )}
              </div>

              <div className="run-journal-section">
                <div className="run-history-section-heading"><h3>Tool event counts</h3><Wrench size={14} /></div>
                {detail.tools.length === 0 ? <p className="muted-copy">No retained model-selected tool events. This is not a complete side-effect audit.</p> : (
                  <div className="run-tool-table" role="table" aria-label="Tool event counts">
                    <div className="run-tool-table__row run-tool-table__header" role="row"><span>Tool</span><span>Started</span><span>Done</span><span>Failed</span><span>Active</span><span>Unknown</span></div>
                    {detail.tools.map((tool) => <div className="run-tool-table__row" role="row" key={tool.name}><strong>{tool.name}</strong><span>{tool.started}</span><span>{tool.completed}</span><span>{tool.failed}</span><span>{tool.in_progress}</span><span>{tool.outcome_unknown}</span></div>)}
                  </div>
                )}
                <p className="run-history-counts-note">Counts cover retained model-selected journal events only, not a complete side-effect audit. Best-effort writes can be missing.</p>
                {!detail.counts_complete && <p className="run-history-counts-note">{detail.journal_available ? 'Counts have a known retention or readability gap and may be incomplete.' : 'Tool counts are unavailable because no readable lifecycle journal was retained.'}</p>}
              </div>
              <p className="run-history-privacy"><ShieldCheck size={13} /> Metadata only. Pending plan digests and authorization are not restored from this history.</p>
            </>
          )}
        </section>
      </div>
    </div>
  )
}
