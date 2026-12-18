import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Brain,
  Clock3,
  Database,
  GitBranch,
  LoaderCircle,
  Network,
  Plus,
  Save,
  Search,
  Trash2,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { MemoryGraph, MemoryItem, Stats } from '../types'

interface MemoryPageProps {
  dataVersion: number
  onDataChange: () => void
  notify: (message: string, kind?: 'success' | 'error') => void
}

export default function MemoryPage({ dataVersion, onDataChange, notify }: MemoryPageProps) {
  const [memories, setMemories] = useState<MemoryItem[]>([])
  const [graph, setGraph] = useState<MemoryGraph>({ nodes: [], links: [] })
  const [stats, setStats] = useState<Stats['memory']>({ memories: 0, connections: 0, latest: null })
  const [query, setQuery] = useState('')
  const [activeQuery, setActiveQuery] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [showAdd, setShowAdd] = useState(false)
  const [content, setContent] = useState('')
  const [tags, setTags] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [memoryResult, graphResult] = await Promise.all([api.memories(activeQuery), api.memoryGraph()])
      setMemories(memoryResult.memories)
      setStats(memoryResult.stats)
      setGraph(graphResult)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load memory.', 'error')
    } finally {
      setLoading(false)
    }
  }, [activeQuery, notify])

  useEffect(() => { void load() }, [load, dataVersion])

  const positions = useMemo(() => {
    const centerX = 320
    const centerY = 190
    const count = Math.max(1, graph.nodes.length)
    return new Map(graph.nodes.map((node, index) => {
      const angle = (index / count) * Math.PI * 2 - Math.PI / 2
      const ring = index % 3 === 0 ? 112 : index % 3 === 1 ? 148 : 78
      return [node.id, {
        x: centerX + Math.cos(angle) * ring * 1.35,
        y: centerY + Math.sin(angle) * ring * 0.78,
      }]
    }))
  }, [graph.nodes])

  const selected = memories.find((item) => item.id === selectedId) || graph.nodes.find((node) => node.id === selectedId)

  const addMemory = async () => {
    if (!content.trim()) return
    setBusy(true)
    try {
      const result = await api.createMemory(content.trim(), tags.split(',').map((tag) => tag.trim()).filter(Boolean))
      setContent('')
      setTags('')
      setShowAdd(false)
      setSelectedId(result.memory.id)
      notify('Memory saved locally.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not save memory.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const removeMemory = async (id: string) => {
    if (!window.confirm('Delete this memory and its graph connections?')) return
    try {
      await api.deleteMemory(id)
      if (selectedId === id) setSelectedId(null)
      notify('Memory deleted.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not delete memory.', 'error')
    }
  }

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div>
          <div className="eyebrow">PROJECT CEREBRO <span className="eyebrow-divider">/</span> LOCAL KNOWLEDGE GRAPH</div>
          <h1>Memory that stays yours.</h1>
          <p>Facts, preferences, and connections are stored in local SQLite. Recall uses FTS and lightweight lexical matching—no embedding provider required.</p>
        </div>
        <button className="primary-button" onClick={() => setShowAdd((value) => !value)}>{showAdd ? <X size={16} /> : <Plus size={16} />}{showAdd ? 'Cancel' : 'Add memory'}</button>
      </header>

      <section className="metric-grid">
        <div className="metric-card"><div className="metric-card__icon"><Database size={18} /></div><div><strong>{stats.memories}</strong><span>Stored memories</span></div><small>LOCAL SQLITE</small></div>
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--cyan"><GitBranch size={18} /></div><div><strong>{stats.connections}</strong><span>Graph connections</span></div><small>WEIGHTED EDGES</small></div>
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--amber"><Clock3 size={18} /></div><div><strong>{stats.latest ? new Date(stats.latest).toLocaleDateString() : '—'}</strong><span>Latest imprint</span></div><small>Persisted across restarts</small></div>
      </section>

      {showAdd && (
        <section className="panel add-memory-panel">
          <div className="panel-heading"><div><div className="eyebrow">NEW IMPRINT</div><h3>What should Ultron remember?</h3></div><Brain size={20} /></div>
          <textarea value={content} onChange={(event) => setContent(event.target.value)} placeholder="For example: I prefer concise status updates and use America/Chicago for scheduling." rows={3} maxLength={20000} />
          <div className="form-row form-row--align-end">
            <label className="field field--grow"><span>Tags <em>optional, comma separated</em></span><input value={tags} onChange={(event) => setTags(event.target.value)} placeholder="preferences, work, schedule" /></label>
            <button className="primary-button" onClick={() => void addMemory()} disabled={busy || !content.trim()}>{busy ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />} Save locally</button>
          </div>
        </section>
      )}

      <div className="memory-layout">
        <section className="panel memory-list-panel">
          <div className="panel-heading"><div><div className="eyebrow">IMPRINT INDEX</div><h3>Local memories</h3></div><span className="count-badge">{memories.length}</span></div>
          <form className="search-field" onSubmit={(event) => { event.preventDefault(); setActiveQuery(query.trim()) }}>
            <Search size={15} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search facts, tags, preferences…" />{activeQuery && <button type="button" onClick={() => { setQuery(''); setActiveQuery('') }} aria-label="Clear search"><X size={14} /></button>}
          </form>
          <div className="memory-list">
            {loading ? <div className="loading-state"><LoaderCircle className="spin" size={20} /> Reading local index…</div> : memories.length === 0 ? (
              <div className="empty-state"><Brain size={28} /><h3>{activeQuery ? 'No matching imprints' : 'A quiet graph, for now'}</h3><p>{activeQuery ? 'Try a broader phrase or clear the search.' : 'Add a fact manually or ask Ultron to remember something in chat.'}</p>{!activeQuery && <button className="text-button" onClick={() => setShowAdd(true)}>Create the first memory <span>↗</span></button>}</div>
            ) : memories.map((item) => (
              <article key={item.id} className={`memory-item ${selectedId === item.id ? 'is-selected' : ''}`} onClick={() => setSelectedId(item.id)}>
                <div className="memory-item__top"><span className="memory-source">{item.source}</span><time>{new Date(item.created_at).toLocaleDateString()}</time><button className="icon-button icon-button--small" onClick={(event) => { event.stopPropagation(); void removeMemory(item.id) }} aria-label="Delete memory"><Trash2 size={13} /></button></div>
                <p>{item.content}</p>
                {!!item.tags.length && <div className="tag-list">{item.tags.map((tag) => <span key={tag}>#{tag}</span>)}</div>}
                {typeof item.score === 'number' && item.score > 0 && <div className="relevance-line"><span style={{ width: `${Math.min(100, item.score * 100)}%` }} /></div>}
              </article>
            ))}
          </div>
        </section>

        <section className="panel graph-panel">
          <div className="panel-heading"><div><div className="eyebrow">RELATIONSHIP TOPOLOGY</div><h3>Cerebro graph</h3></div><Network size={19} /></div>
          <div className="graph-canvas">
            {graph.nodes.length === 0 ? (
              <div className="graph-empty"><div className="graph-empty__orbit"><span /><span /><i /></div><h3>No connections yet</h3><p>Related memories will appear here as weighted edges.</p></div>
            ) : (
              <svg viewBox="0 0 640 380" role="img" aria-label="Memory relationship graph">
                <defs><radialGradient id="graphGlow"><stop offset="0%" stopColor="#ff5a49" stopOpacity=".18" /><stop offset="100%" stopColor="#ff5a49" stopOpacity="0" /></radialGradient></defs>
                <circle cx="320" cy="190" r="170" fill="url(#graphGlow)" />
                {[78, 112, 148].map((radius) => <ellipse key={radius} cx="320" cy="190" rx={radius * 1.35} ry={radius * 0.78} className="graph-orbit" />)}
                {graph.links.map((link, index) => {
                  const source = positions.get(link.source)
                  const target = positions.get(link.target)
                  if (!source || !target) return null
                  return <line key={`${link.source}-${link.target}-${index}`} x1={source.x} y1={source.y} x2={target.x} y2={target.y} className="graph-link" style={{ opacity: 0.2 + link.weight * 0.65 }}><title>{link.relation} · weight {link.weight}</title></line>
                })}
                {graph.nodes.map((node, index) => {
                  const point = positions.get(node.id)!
                  const isSelected = selectedId === node.id
                  return <g key={node.id} transform={`translate(${point.x}, ${point.y})`} className={`graph-node ${isSelected ? 'is-selected' : ''}`} onClick={() => setSelectedId(node.id)} role="button" tabIndex={0} onKeyDown={(event) => { if (event.key === 'Enter') setSelectedId(node.id) }}>
                    <circle r={isSelected ? 13 : 9} className="graph-node__halo" /><circle r={isSelected ? 6 : 4} className="graph-node__core" />
                    {(isSelected || index < 7) && <text x="12" y="4">{node.label.length > 24 ? `${node.label.slice(0, 24)}…` : node.label}</text>}
                    <title>{node.label}</title>
                  </g>
                })}
              </svg>
            )}
          </div>
          {selected && <div className="graph-detail"><div className="eyebrow">SELECTED IMPRINT</div><p>{'content' in selected ? selected.content : selected.label}</p>{'content' in selected && <button className="text-button" onClick={() => setSelectedId(null)}>Close detail <X size={12} /></button>}</div>}
          <div className="graph-legend"><span><i className="legend-dot legend-dot--user" /> User</span><span><i className="legend-dot legend-dot--agent" /> Agent</span><span><i className="legend-line" /> Shared concepts</span></div>
        </section>
      </div>
    </div>
  )
}
