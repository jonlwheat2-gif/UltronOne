import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Brain,
  Clock3,
  Database,
  FileText,
  GitBranch,
  LoaderCircle,
  Network,
  Pencil,
  Plus,
  Save,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  X,
} from 'lucide-react'
import { api } from '../api'
import { memoryReviewPhrase, memoryTrustClass, memoryTrustLabel } from '../memoryTrust'
import type { KnowledgeDocument, KnowledgeDocumentDetail, MemoryCurationProposal, MemoryGraph, MemoryItem, MemorySuppression, Stats } from '../types'

function curationConsequence(proposal: MemoryCurationProposal, approve: boolean) {
  if (!approve) return 'This only rejects the suggestion. Memories, trust, ranking, and graph edges remain unchanged.'
  if (proposal.kind === 'link') return 'This adds an approved related edge for bounded trusted recall. It does not change either memory’s trust.'
  if (proposal.kind === 'conflict') return 'This keeps the first target and quarantines the second as conflicting. The cue match is not verified semantics; nothing is deleted, and the conflict edge is not traversed for recall.'
  if (proposal.kind === 'deduplicate') return 'This quarantines the second target as a duplicate. The first target and all content remain stored; nothing is deleted.'
  return 'This quarantines the exact target and excludes it from recall. Nothing is deleted.'
}

function curationTargetLabel(proposal: MemoryCurationProposal, index: number) {
  if (proposal.kind === 'deduplicate') return index === 0 ? 'KEEP' : 'DUPLICATE'
  if (proposal.kind === 'conflict') return index === 0 ? 'KEEP IF APPROVED' : 'QUARANTINE IF APPROVED'
  if (proposal.kind === 'link') return `TARGET ${index + 1}`
  return 'EXACT MEMORY'
}

interface MemoryPageProps {
  dataVersion: number
  onDataChange: () => void
  notify: (message: string, kind?: 'success' | 'error') => void
}

export default function MemoryPage({ dataVersion, onDataChange, notify }: MemoryPageProps) {
  const [memories, setMemories] = useState<MemoryItem[]>([])
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([])
  const [curation, setCuration] = useState<MemoryCurationProposal[]>([])
  const [suppressions, setSuppressions] = useState<MemorySuppression[]>([])
  const [editing, setEditing] = useState<{ item: MemoryItem; content: string; tags: string } | null>(null)
  const [ingesting, setIngesting] = useState(false)
  const [graph, setGraph] = useState<MemoryGraph>({ nodes: [], links: [] })
  const [stats, setStats] = useState<Stats['memory']>({ memories: 0, suppressions: 0, connections: 0, latest: null, trusted: 0, pending: 0, quarantined: 0, unknown: 0, recall_policy: 'trusted_only' })
  const [query, setQuery] = useState('')
  const [activeQuery, setActiveQuery] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [showAdd, setShowAdd] = useState(false)
  const [content, setContent] = useState('')
  const [tags, setTags] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [memoryReview, setMemoryReview] = useState<{ item: MemoryItem; trust: 'trusted' | 'untrusted' } | null>(null)
  const [documentReview, setDocumentReview] = useState<KnowledgeDocumentDetail | null>(null)
  const [curationReview, setCurationReview] = useState<{ proposal: MemoryCurationProposal; approve: boolean } | null>(null)
  const [reviewConfirmation, setReviewConfirmation] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [memoryResult, graphResult, documentResult, curationResult, suppressionResult] = await Promise.all([
        api.memories(activeQuery), api.memoryGraph(), api.knowledgeDocuments(), api.memoryCuration(), api.memorySuppressions(),
      ])
      setMemories(memoryResult.memories)
      setStats(memoryResult.stats)
      setGraph(graphResult)
      setDocuments(documentResult.documents)
      setCuration(curationResult.proposals)
      setSuppressions(suppressionResult.suppressions)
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
  const reviewPhrase = curationReview
    ? (curationReview.approve ? 'APPLY MEMORY CHANGE' : 'DISMISS MEMORY CHANGE')
    : memoryReview ? memoryReviewPhrase(memoryReview.trust) : memoryReviewPhrase('document')

  const addMemory = async () => {
    if (!content.trim()) return
    setBusy(true)
    try {
      const result = await api.createMemory(content.trim(), tags.split(',').map((tag) => tag.trim()).filter(Boolean))
      setContent('')
      setTags('')
      setShowAdd(false)
      setSelectedId(result.memory.id)
      notify(result.memory.trust === 'untrusted' ? 'Memory quarantined for review; it will not be recalled unless you explicitly trust it.' : 'Memory saved locally for review; it will not enter model recall until you explicitly trust it.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not save memory.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const saveEdit = async () => {
    if (!editing || !editing.content.trim()) return
    setBusy(true)
    try {
      const result = await api.updateMemory(
        editing.item.id,
        editing.item.content,
        editing.content.trim(),
        editing.tags.split(',').map((tag) => tag.trim()).filter(Boolean),
      )
      setEditing(null)
      setSelectedId(result.memory.id)
      notify('Memory updated. Prior trust, feedback, and approved relations were not carried forward; review the exact new text before recall.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not edit memory.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const suppress = async (item: MemoryItem) => {
    if (!window.confirm(`Do not remember this exact text?\n\n“${item.content.slice(0, 240)}”\n\nThe row will be quarantined, not deleted, and future exact normalized saves will be blocked until you allow them again.`)) return
    setBusy(true)
    try {
      await api.suppressMemory(item.id, item.content)
      notify('Do-not-remember saved. The row is quarantined and future exact normalized saves are blocked; nothing was deleted.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not suppress memory.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const allowSuppression = async (suppression: MemorySuppression) => {
    if (!window.confirm('Allow future exact saves of this text again? Existing quarantined rows will remain quarantined until separately reviewed.')) return
    setBusy(true)
    try {
      await api.allowMemorySuppression(suppression.content_hash, suppression.content)
      notify('Future exact saves are allowed. Existing quarantined rows were not trusted or restored.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not allow this text again.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const ingestFile = async (file?: File) => {
    if (!file) return
    const binary = /\.(pdf|docx|pptx)$/i.test(file.name)
    if (file.size > (binary ? 5_000_000 : 150_000)) {
      notify(binary ? 'PDF/DOCX/PPTX files are limited to 5 MB.' : 'Text files are limited to 150 KB.', 'error')
      return
    }
    setIngesting(true)
    try {
      let result
      if (binary) {
        const dataUrl = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader()
          reader.onload = () => resolve(String(reader.result || ''))
          reader.onerror = () => reject(new Error('Could not read the selected file.'))
          reader.readAsDataURL(file)
        })
        result = await api.ingestKnowledgeDocument(file.name, null, dataUrl.split(',')[1] || '')
      } else {
        const text = await file.text()
        if (text.length > 150_000) throw new Error('Extracted text is limited to 150,000 characters.')
        result = await api.ingestKnowledgeDocument(file.name, text)
      }
      notify(`Indexed ${result.document.filename} into ${result.document.chunks} local chunks.`)
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not index the selected document.', 'error')
    } finally {
      setIngesting(false)
    }
  }

  const beginEdit = (item: MemoryItem) => {
    setMemoryReview(null)
    setDocumentReview(null)
    setCurationReview(null)
    setReviewConfirmation('')
    setEditing({ item, content: item.content, tags: item.tags.join(', ') })
  }

  const beginMemoryReview = (item: MemoryItem, trust: 'trusted' | 'untrusted') => {
    setEditing(null)
    setDocumentReview(null)
    setCurationReview(null)
    setMemoryReview({ item, trust })
    setReviewConfirmation('')
  }

  const beginDocumentReview = async (document: KnowledgeDocument) => {
    setEditing(null)
    setMemoryReview(null)
    setCurationReview(null)
    setDocumentReview(null)
    setReviewConfirmation('')
    setBusy(true)
    try {
      const result = await api.knowledgeDocument(document.id)
      setDocumentReview(result.document)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load the exact document revision.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const beginCurationReview = (proposal: MemoryCurationProposal, approve: boolean) => {
    setEditing(null)
    setMemoryReview(null)
    setDocumentReview(null)
    setCurationReview({ proposal, approve })
    setReviewConfirmation('')
  }

  const organize = async () => {
    setBusy(true)
    try {
      const result = await api.organizeMemory()
      notify(result.created ? `${result.created} local suggestion${result.created === 1 ? '' : 's'} created. Nothing was applied.` : 'No new high-confidence suggestions found.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not organize local memory.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const feedback = async (item: MemoryItem, signal: 'helpful' | 'not_helpful') => {
    setBusy(true)
    try {
      const result = await api.feedbackMemory(item.id, item.content, signal)
      if (!result.changed) {
        notify('That feedback signal is already recorded.')
      } else if (result.proposal) {
        notify('Ranking lowered and a forget suggestion created. The memory is still visible and its trust has not changed.')
      } else {
        notify(signal === 'helpful' ? 'Recall ranking reinforced. Trust was not changed.' : 'Recall ranking lowered. Trust was not changed.')
      }
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not record memory feedback.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const cancelReview = () => {
    if (busy) return
    setMemoryReview(null)
    setDocumentReview(null)
    setCurationReview(null)
    setReviewConfirmation('')
  }

  const submitReview = async () => {
    if (!memoryReview && !documentReview && !curationReview) return
    setBusy(true)
    try {
      if (curationReview) {
        const { proposal, approve } = curationReview
        await api.reviewMemoryCuration(proposal.id, approve, proposal.revision, reviewConfirmation)
        notify(approve ? `${proposal.kind} applied after exact-revision review.` : 'Suggestion dismissed. No memory or graph data changed.')
      } else if (memoryReview) {
        const { item, trust } = memoryReview
        const result = await api.reviewMemory(item.id, item.content, trust, reviewConfirmation)
        notify(trust === 'trusted' ? 'Memory trusted for model recall.' : 'Memory quarantined and excluded from model recall.')
        setSelectedId(result.memory.id)
      } else if (documentReview) {
        await api.reviewKnowledgeDocument(documentReview.id, documentReview.filename, documentReview.chunks, documentReview.revision, reviewConfirmation)
        notify(`Trusted ${documentReview.chunks} reviewed document chunks for model recall.`)
      }
      setMemoryReview(null)
      setDocumentReview(null)
      setCurationReview(null)
      setReviewConfirmation('')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not review the selected data.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const removeDocument = async (document: typeof documents[number]) => {
    if (!window.confirm(`Remove ${document.filename} and all of its indexed chunks?`)) return
    try {
      await api.deleteKnowledgeDocument(document.id)
      notify(`Removed ${document.filename} from local knowledge.`)
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not remove this document.', 'error')
    }
  }

  const removeMemory = async (item: MemoryItem) => {
    if (!window.confirm(`Delete this memory and its graph connections?${item.suppressed ? ' Its do-not-remember suppression will remain active.' : ''}`)) return
    setBusy(true)
    try {
      await api.deleteMemory(item.id)
      if (selectedId === item.id) setSelectedId(null)
      notify(item.suppressed ? 'Memory deleted. Its do-not-remember suppression remains active.' : 'Memory deleted.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not delete memory.', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div>
          <div className="eyebrow">PROJECT CEREBRO <span className="eyebrow-divider">/</span> LOCAL KNOWLEDGE GRAPH</div>
          <h1>Memory that stays yours.</h1>
          <p>Facts, preferences, and connections are stored in local SQLite. Local inspection uses FTS and lexical matching; only explicitly trusted rows enter model context.</p>
        </div>
        <div className="memory-header-actions">
          <label className={`secondary-button ${ingesting ? 'is-disabled' : ''}`}>
            {ingesting ? <LoaderCircle className="spin" size={16} /> : <FileText size={16} />} Index text file
            <input type="file" accept=".txt,.md,.markdown,.rst,.csv,.json,.pdf,.docx,.pptx,text/plain,text/markdown,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.presentationml.presentation" disabled={ingesting} onChange={(event) => { const file = event.target.files?.[0]; void ingestFile(file); event.currentTarget.value = '' }} />
          </label>
          <button className="primary-button" onClick={() => setShowAdd((value) => !value)}>{showAdd ? <X size={16} /> : <Plus size={16} />}{showAdd ? 'Cancel' : 'Add memory'}</button>
        </div>
      </header>

      <section className="metric-grid">
        <div className="metric-card"><div className="metric-card__icon"><Database size={18} /></div><div><strong>{stats.memories}</strong><span>Stored memories</span></div><small>LOCAL SQLITE</small></div>
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--cyan"><GitBranch size={18} /></div><div><strong>{stats.connections}</strong><span>Graph connections</span></div><small>WEIGHTED EDGES</small></div>
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--amber"><Clock3 size={18} /></div><div><strong>{stats.latest ? new Date(stats.latest).toLocaleDateString() : '—'}</strong><span>Latest imprint</span></div><small>Persisted across restarts</small></div>
      </section>

      <section className="memory-trust-summary" aria-label="Memory recall trust summary">
        <ShieldCheck size={18} />
        <div><strong>{stats.trusted} trusted for model recall</strong><span>{stats.pending} pending review · {stats.quarantined} quarantined · {stats.unknown} unknown/blocked · {stats.suppressions} active do-not-remember choices</span></div>
        <p>Searching this page inspects local data and does not mark it as used. New manual, demo, agent, import, legacy, and document rows require review before provider context.</p>
      </section>

      <section className="panel memory-curation-panel">
        <div className="panel-heading"><div><div className="eyebrow">AGENTIC LOCAL LEARNING</div><h3>Memory organizer</h3></div><button className="secondary-button" disabled={busy} onClick={() => void organize()}>{busy ? <LoaderCircle className="spin" size={14} /> : <Sparkles size={14} />} Run local organizer</button></div>
        <p className="muted-copy">Feedback adjusts recall ranking, never trust. The organizer uses bounded local lexical analysis to suggest links, exact deduplication, narrow cue-based conflicts, or forgetting. Enable automatic suggestions in Settings or run it here; every action still requires your review. Document chunks and quarantined rows are excluded from automatic organization.</p>
        {curation.length === 0 ? <div className="empty-state empty-state--compact"><Sparkles size={22} /><p>No curation suggestions yet. Add related facts or mark a memory not helpful, then run the organizer.</p></div> : <div className="memory-curation-list">{curation.slice(0, 20).map((proposal) => <article key={proposal.id} className="memory-curation-item">
          <div className="memory-curation-item__top"><span className={`status-badge status-badge--${proposal.status}`}>{proposal.status}</span><strong>{proposal.kind}</strong><span>{proposal.kind === 'link' || proposal.kind === 'conflict' ? `weight ${proposal.weight.toFixed(2)}` : 'exact targets'}</span></div>
          <p>{proposal.reason}</p>
          {proposal.stale && <span className="memory-trust memory-trust--untrusted">Targets or feedback changed · apply blocked; dismiss and run the organizer again</span>}
          <div className="memory-curation-targets">{proposal.targets.map((target, index) => <div key={target.id}><span>{curationTargetLabel(proposal, index)} · {target.trust} · ranking {target.reinforcement > 0 ? '+' : ''}{target.reinforcement.toFixed(1)}{target.feedback_signal ? ` · ${target.feedback_signal.replaceAll('_', ' ')}` : ''}</span><p>{target.content}</p></div>)}</div>
          {proposal.targets.length !== (proposal.kind === 'forget' ? 1 : 2) && <p className="muted-copy">A target was deleted. This suggestion cannot be applied.</p>}
          {proposal.status === 'pending' && <div className="memory-review-actions"><button className="primary-button" disabled={busy || proposal.stale} onClick={() => beginCurationReview(proposal, true)}><ShieldCheck size={13} /> {proposal.kind === 'conflict' ? 'Review resolution' : 'Review apply'}</button><button className="secondary-button" disabled={busy} onClick={() => beginCurationReview(proposal, false)}><X size={13} /> Dismiss</button></div>}
        </article>)}</div>}
      </section>

      {suppressions.length > 0 && <section className="panel memory-curation-panel memory-suppression-panel">
        <div className="panel-heading"><div><div className="eyebrow">PRIVACY CHOICES</div><h3>Do-not-remember suppressions</h3></div><ShieldAlert size={18} /></div>
        <p className="muted-copy">Each choice blocks future exact normalized saves of the shown text, even if the original row is deleted or retention removes it. Allowing future saves does not trust existing rows. An explicit memory wipe or full reset clears these choices.</p>
        <div className="memory-curation-list">{suppressions.map((suppression) => <article key={suppression.content_hash} className="memory-curation-item">
          <div className="memory-curation-item__top"><span className="status-badge status-badge--untrusted">active</span><strong>exact text blocked</strong><span>{suppression.source} · {new Date(suppression.created_at).toLocaleDateString()}</span></div>
          <p>{suppression.content}</p>
          <button className="secondary-button" disabled={busy} onClick={() => void allowSuppression(suppression)}>Allow future saves</button>
        </article>)}</div>
      </section>}

      <section className="panel knowledge-panel">
        <div className="panel-heading"><div><div className="eyebrow">SELECTED DOCUMENTS</div><h3>Local knowledge index</h3></div><FileText size={18} /></div>
        <p className="muted-copy">TXT, Markdown, CSV, RST, and JSON text files up to 150 KB plus PDF/DOCX/PPTX files up to 5 MB are parsed locally and chunked into inspection search. The original file is not retained. New chunks are pending review and are not sent to a provider until you trust the exact document revision.</p>
        {documents.length ? <div className="knowledge-document-list">{documents.map((document) => <article key={document.id} className="knowledge-document"><div><strong>{document.filename}</strong><small>{document.chunks} chunks · {document.trusted_chunks} trusted · indexed {new Date(document.created_at).toLocaleDateString()}</small>{document.review_required && <span className="memory-trust memory-trust--auto">Review required before model recall</span>}</div><div className="knowledge-document__actions">{document.review_required && <button className="text-button" disabled={busy} onClick={() => void beginDocumentReview(document)}><ShieldCheck size={13} /> Review & trust</button>}<button className="icon-button icon-button--small" onClick={() => void removeDocument(document)} aria-label={`Remove ${document.filename}`}><Trash2 size={14} /></button></div></article>)}</div> : <p className="knowledge-empty">No documents indexed. Choose a text file to add it to local inspection search.</p>}
      </section>

      {editing && <section className="panel add-memory-panel memory-edit-panel">
        <div className="panel-heading"><div><div className="eyebrow">EXACT-REVISION EDIT</div><h3>Edit local memory</h3></div><Pencil size={19} /></div>
        <p className="muted-copy">Saving checks the originally displayed text. Prior trust, feedback, and approved graph relations are not transferred to the new revision; the row becomes pending or remains quarantined until review.</p>
        <textarea value={editing.content} onChange={(event) => setEditing({ ...editing, content: event.target.value })} rows={4} maxLength={20000} />
        <div className="form-row form-row--align-end">
          <label className="field field--grow"><span>Tags <em>comma separated</em></span><input value={editing.tags} onChange={(event) => setEditing({ ...editing, tags: event.target.value })} /></label>
          <button className="secondary-button" disabled={busy} onClick={() => setEditing(null)}>Cancel</button>
          <button className="primary-button" disabled={busy || !editing.content.trim()} onClick={() => void saveEdit()}>{busy ? <LoaderCircle className="spin" size={15} /> : <Save size={15} />} Save exact edit</button>
        </div>
      </section>}

      {showAdd && (
        <section className="panel add-memory-panel">
          <div className="panel-heading"><div><div className="eyebrow">NEW IMPRINT</div><h3>What should Ultron remember?</h3></div><Brain size={20} /></div>
          <textarea value={content} onChange={(event) => setContent(event.target.value)} placeholder="For example: I prefer concise status updates and use America/Chicago for scheduling." rows={3} maxLength={20000} />
          <div className="form-row form-row--align-end">
            <label className="field field--grow"><span>Tags <em>optional, comma separated</em></span><input value={tags} onChange={(event) => setTags(event.target.value)} placeholder="preferences, work, schedule" /></label>
            <button className="primary-button" onClick={() => void addMemory()} disabled={busy || !content.trim()}>{busy ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />} Save for review</button>
          </div>
        </section>
      )}

      {(memoryReview || documentReview || curationReview) && (
        <section className="panel memory-review-panel" role="dialog" aria-labelledby="memory-review-title">
          <div className="panel-heading"><div><div className="eyebrow">EXPLICIT USER REVIEW</div><h3 id="memory-review-title">{curationReview ? `${curationReview.approve ? 'Apply' : 'Dismiss'} ${curationReview.proposal.kind} suggestion` : memoryReview ? `${memoryReview.trust === 'trusted' ? 'Trust' : 'Quarantine'} exact memory` : `Review ${documentReview?.filename}`}</h3></div><ShieldAlert size={19} /></div>
          <p className="muted-copy">{curationReview ? curationConsequence(curationReview.proposal, curationReview.approve) : memoryReview?.trust === 'trusted' || documentReview ? `${memoryReview?.item.suppressed ? 'Trusting also removes the active do-not-remember suppression for this exact text. ' : ''}Trusted content may be included in prompts sent to your selected provider when memory retrieval is enabled. Review the exact text and confirm that you intend this egress.` : 'This excludes the exact memory from subsequent model recall. Existing conversation history is not rewritten.'}</p>
          {curationReview && <div className="memory-review-document">{curationReview.proposal.targets.map((target, index) => <section key={target.id}><strong>{curationTargetLabel(curationReview.proposal, index)} · revision {curationReview.proposal.revision.slice(0, 12)}</strong><p className="muted-copy">Current trust: {target.trust} · ranking: {target.reinforcement > 0 ? '+' : ''}{target.reinforcement.toFixed(1)}{target.feedback_signal ? ` · feedback: ${target.feedback_signal.replaceAll('_', ' ')}` : ' · no feedback'}</p><p>{target.content}</p></section>)}</div>}
          {memoryReview && <p className="memory-review-preview">{memoryReview.item.content}</p>}
          {documentReview && <div className="memory-review-document"><p className="muted-copy">{documentReview.chunks} exact chunks · revision {documentReview.revision.slice(0, 12)}. The backend rejects the review if any chunk ID or content changed.</p>{documentReview.items.map((item, index) => <section key={item.id}><strong>Chunk {index + 1} · {item.trust}</strong><p>{item.content}</p></section>)}</div>}
          <label className="field"><span>Type {reviewPhrase} exactly</span><input autoFocus value={reviewConfirmation} onChange={(event) => setReviewConfirmation(event.target.value)} autoComplete="off" /></label>
          <div className="memory-review-panel__actions"><button className="secondary-button" onClick={cancelReview} disabled={busy}>Cancel</button><button className="primary-button" onClick={() => void submitReview()} disabled={busy || reviewConfirmation !== reviewPhrase}>{busy ? <LoaderCircle className="spin" size={15} /> : <ShieldCheck size={15} />} Confirm review</button></div>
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
              <article key={item.id} className={`memory-item ${selectedId === item.id ? 'is-selected' : ''} memory-item--${memoryTrustClass(item.trust)}`} onClick={() => setSelectedId(item.id)}>
                <div className="memory-item__top"><span className="memory-source">{item.source}</span><time>{new Date(item.created_at).toLocaleDateString()}</time><button className="icon-button icon-button--small" onClick={(event) => { event.stopPropagation(); void removeMemory(item) }} aria-label="Delete memory"><Trash2 size={13} /></button></div>
                <span className={`memory-trust memory-trust--${memoryTrustClass(item.trust)}`}>{item.recallable ? <ShieldCheck size={12} /> : <ShieldAlert size={12} />}{memoryTrustLabel(item.trust)}</span>
                {item.suppressed && <span className="memory-trust memory-trust--untrusted">Do not remember · future exact saves blocked</span>}
                <p>{item.content}</p>
                {!!item.tags.length && <div className="tag-list">{item.tags.map((tag) => <span key={tag}>#{tag}</span>)}</div>}
                {!!item.trust_reason && <small className="memory-trust-reason">{item.trust_reason.replaceAll('_', ' ')}</small>}
                {!!item.feedback_count && <small className="memory-trust-reason">Feedback {item.feedback_signal.replaceAll('_', ' ')} · ranking {item.reinforcement > 0 ? '+' : ''}{item.reinforcement.toFixed(1)} · trust unchanged</small>}
                <div className="memory-review-actions" onClick={(event) => event.stopPropagation()}>
                  {!item.recallable && <button className="text-button" disabled={busy} onClick={() => beginMemoryReview(item, 'trusted')}><ShieldCheck size={13} /> Trust exact text</button>}
                  {item.trust !== 'untrusted' && <button className="text-button text-button--warning" disabled={busy} onClick={() => beginMemoryReview(item, 'untrusted')}><ShieldAlert size={13} /> Quarantine</button>}
                  {!item.source.startsWith('doc:') && !item.suppressed && <><button className="text-button" disabled={busy} onClick={() => beginEdit(item)}><Pencil size={13} /> Edit</button><button className="text-button text-button--warning" disabled={busy} onClick={() => void suppress(item)}><ShieldAlert size={13} /> Do not remember</button></>}
                  <button className="text-button" disabled={busy || item.feedback_signal === 'helpful'} onClick={() => void feedback(item, 'helpful')} title="Boost recall ranking without changing trust"><ThumbsUp size={13} /> Helpful</button>
                  <button className="text-button" disabled={busy || item.feedback_signal === 'not_helpful'} onClick={() => void feedback(item, 'not_helpful')} title="Lower ranking and suggest reviewable forgetting; do not hide automatically"><ThumbsDown size={13} /> Not helpful</button>
                </div>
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
                  return <line key={`${link.source}-${link.target}-${index}`} x1={source.x} y1={source.y} x2={target.x} y2={target.y} className={`graph-link ${link.relation === 'related' ? 'is-approved' : 'is-candidate'}`} style={{ opacity: 0.2 + link.weight * 0.65 }}><title>{link.relation} · weight {link.weight}</title></line>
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
          <div className="graph-legend"><span><i className="legend-dot legend-dot--user" /> User</span><span><i className="legend-dot legend-dot--agent" /> Agent</span><span><i className="legend-line" /> Lexical candidate</span><span><i className="legend-line legend-line--approved" /> Approved relation</span></div>
        </section>
      </div>
    </div>
  )
}
