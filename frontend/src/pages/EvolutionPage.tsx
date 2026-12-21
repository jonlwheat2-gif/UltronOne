import { useCallback, useEffect, useState } from 'react'
import {
  Archive,
  ArrowRight,
  Check,
  CheckCircle2,
  Clock3,
  Code2,
  FlaskConical,
  LoaderCircle,
  Play,
  Plus,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react'
import { api } from '../api'
import Modal from '../components/Modal'
import type { Capability, Proposal, Stats } from '../types'

interface EvolutionPageProps {
  dataVersion: number
  onDataChange: () => void
  notify: (message: string, kind?: 'success' | 'error') => void
  onPrefillChat: (text: string) => void
}

const emptyForm = {
  name: '',
  description: '',
  instructions: '',
  allowed_tools: [] as string[],
}

type ProposalFilter = 'all' | 'pending' | 'active' | 'history'

export default function EvolutionPage({ dataVersion, onDataChange, notify, onPrefillChat }: EvolutionPageProps) {
  const [proposals, setProposals] = useState<Proposal[]>([])
  const [capabilities, setCapabilities] = useState<Capability[]>([])
  const [counts, setCounts] = useState<Stats['proposals']>({ pending: 0, active: 0, rejected: 0, archived: 0 })
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [filter, setFilter] = useState<ProposalFilter>('all')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [showCreate, setShowCreate] = useState(false)
  const [editing, setEditing] = useState<Proposal | null>(null)
  const [editingHeadVersion, setEditingHeadVersion] = useState(1)
  const [form, setForm] = useState(emptyForm)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const result = await api.proposals()
      setProposals(result.proposals)
      setCapabilities(result.capabilities)
      setCounts(result.counts)
      setSelectedId((current) => current && result.proposals.some((item) => item.id === current) ? current : result.proposals[0]?.id || null)
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not load evolution queue.', 'error')
    } finally {
      setLoading(false)
    }
  }, [notify])

  useEffect(() => { void load() }, [load, dataVersion])

  const selected = proposals.find((item) => item.id === selectedId) || null
  const visible = proposals.filter((item) => {
    if (filter === 'all') return true
    if (filter === 'history') return ['archived', 'rejected', 'superseded'].includes(item.status)
    return item.status === filter
  })
  const safeTools = capabilities.filter((item) => item.status === 'built-in' && item.name !== 'propose_skill')
  const lineage = selected
    ? proposals.filter((item) => item.lineage_id === selected.lineage_id).sort((a, b) => b.version - a.version)
    : []
  const headVersion = lineage[0]?.version || selected?.version || 1
  const pendingRevision = lineage.find((item) => item.status === 'pending')
  const supersededBy = selected?.superseded_by_id
    ? proposals.find((item) => item.id === selected.superseded_by_id)
    : null

  const openCreate = () => {
    setEditing(null)
    setForm(emptyForm)
    setShowCreate(true)
  }

  const openRevision = (proposal: Proposal) => {
    const versions = proposals.filter((item) => item.lineage_id === proposal.lineage_id)
    setEditing(proposal)
    setEditingHeadVersion(Math.max(proposal.version, ...versions.map((item) => item.version)))
    setForm({
      name: proposal.name,
      description: proposal.description,
      instructions: proposal.instructions,
      allowed_tools: [...proposal.allowed_tools],
    })
    setShowCreate(true)
  }

  const closeModal = () => {
    setShowCreate(false)
    setEditing(null)
  }

  const review = async (proposal: Proposal, approve: boolean) => {
    setBusy(true)
    try {
      const result = await api.reviewProposal(proposal.id, approve, proposal.version)
      setSelectedId(result.proposal.id)
      notify(
        approve
          ? `${proposal.name} v${result.proposal.version} is now active; the prior version is retained as history.`
          : `Revision v${proposal.version} rejected. No capability changed.`,
        'success',
      )
      onDataChange()
      await load()
      return result
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Review failed.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const archive = async (proposal: Proposal) => {
    if (!window.confirm(`Archive ${proposal.name} v${proposal.version}? If it is live, it will be removed from the active tool registry; history is retained.`)) return
    setBusy(true)
    try {
      const result = await api.archiveProposal(proposal.id, proposal.version)
      setSelectedId(result.proposal.id)
      notify('Skill revision archived. Other versions were not changed.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not archive skill.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const restore = async (proposal: Proposal) => {
    if (!window.confirm(`Restore ${proposal.name} v${proposal.version} as a new pending draft? The current active version will remain live until you approve the restored draft.`)) return
    setBusy(true)
    try {
      const result = await api.reviseProposal(proposal.id, {
        expected_version: proposal.version,
        expected_head_version: headVersion,
      })
      setSelectedId(result.proposal.id)
      setFilter('all')
      notify(`Restored as pending v${result.proposal.version}. Review is still required.`)
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not restore this version.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const save = async () => {
    setBusy(true)
    try {
      const result = editing
        ? await api.reviseProposal(editing.id, {
            ...form,
            expected_version: editing.version,
            expected_head_version: editingHeadVersion,
          })
        : await api.createProposal(form)
      setShowCreate(false)
      setEditing(null)
      setForm(emptyForm)
      setSelectedId(result.proposal.id)
      setFilter('all')
      notify(editing
        ? `Pending revision v${result.proposal.version} created. The approved version is unchanged.`
        : 'Proposal created. Review it before activation.')
      onDataChange()
      await load()
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Could not save proposal.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const toggleTool = (name: string) => {
    setForm((current) => ({
      ...current,
      allowed_tools: current.allowed_tools.includes(name) ? current.allowed_tools.filter((tool) => tool !== name) : [...current.allowed_tools, name],
    }))
  }

  return (
    <div className="standard-page page-enter">
      <header className="page-header">
        <div>
          <div className="eyebrow">PROJECT PROMETHEUS <span className="eyebrow-divider">/</span> SUPERVISED EVOLUTION</div>
          <h1>New capabilities. Your permission.</h1>
          <p>Ultron can draft prompt-based skills from a request. Every edit is a new pending version; nothing hot-loads until you inspect and approve it.</p>
        </div>
        <button className="primary-button" onClick={openCreate}><Plus size={16} /> New proposal</button>
      </header>

      <section className="evolution-principle"><ShieldCheck size={21} /><div><strong>Evolution without a blank check.</strong><span>Declarative skills only · append-only versions · no generated Python · no shell access · no self-approval · execution-time tool allowlists</span></div><span className="live-badge"><i /> REVIEW GATE ON</span></section>

      <section className="metric-grid metric-grid--four">
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--amber"><Clock3 size={18} /></div><div><strong>{counts.pending}</strong><span>Awaiting review</span></div></div>
        <div className="metric-card"><div className="metric-card__icon"><CheckCircle2 size={18} /></div><div><strong>{counts.active}</strong><span>Active skills</span></div></div>
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--cyan"><FlaskConical size={18} /></div><div><strong>{capabilities.filter((item) => item.dynamic).length}</strong><span>Hot-loaded tools</span></div></div>
        <div className="metric-card"><div className="metric-card__icon metric-card__icon--muted"><Archive size={18} /></div><div><strong>{counts.archived + counts.rejected + (counts.superseded || 0)}</strong><span>Retired / rejected</span></div></div>
      </section>

      <div className="evolution-layout">
        <section className="panel proposal-list-panel">
          <div className="panel-heading"><div><div className="eyebrow">EVOLUTION QUEUE</div><h3>Proposals & skills</h3></div><span className="count-badge">{proposals.length}</span></div>
          <div className="filter-tabs">{(['all', 'pending', 'active', 'history'] as const).map((item) => <button key={item} className={filter === item ? 'is-active' : ''} onClick={() => setFilter(item)}>{item}</button>)}</div>
          <div className="proposal-list">
            {loading ? <div className="loading-state"><LoaderCircle className="spin" size={20} /> Reading evolution queue…</div> : visible.length === 0 ? (
              <div className="empty-state"><Sparkles size={27} /><h3>No proposals here</h3><p>Ask Ultron to create a skill in chat, or draft one manually.</p><button className="text-button" onClick={openCreate}>Open the proposal forge <ArrowRight size={13} /></button></div>
            ) : visible.map((proposal) => (
              <button key={proposal.id} className={`proposal-item ${selectedId === proposal.id ? 'is-selected' : ''}`} onClick={() => setSelectedId(proposal.id)}>
                <div className="proposal-item__top"><span className={`status-badge status-badge--${proposal.status}`}>{proposal.status}</span><span className="proposal-source">{proposal.source === 'agent' ? 'AGENT DRAFT' : 'MANUAL'}</span></div>
                <strong>{proposal.name}</strong><p>{proposal.description}</p>
                <div className="proposal-item__footer"><span>v{proposal.version}</span><span>{new Date(proposal.created_at).toLocaleDateString()}</span><ArrowRight size={13} /></div>
              </button>
            ))}
          </div>
        </section>

        <section className="panel proposal-detail-panel">
          {selected ? (
            <>
              <div className="panel-heading"><div><div className="eyebrow">PROPOSAL INSPECTOR</div><h3>{selected.name} <span className="version-heading">v{selected.version}</span></h3></div><span className={`status-badge status-badge--${selected.status}`}>{selected.status}</span></div>
              {selected.status === 'pending' && <div className="approval-banner"><Clock3 size={17} /><div><strong>Inactive until you approve</strong><span>This revision cannot be called by the agent or execute tools. Any currently approved version remains live.</span></div></div>}
              {selected.status === 'active' && <div className="approval-banner approval-banner--active"><CheckCircle2 size={17} /><div><strong>Active in the live registry</strong><span>Available to the next agent run. Its allowlist is enforced on every call.</span></div></div>}
              {selected.status === 'active' && pendingRevision && <div className="approval-banner"><Clock3 size={17} /><div><strong>Pending v{pendingRevision.version} awaits review</strong><span>This active v{selected.version} remains unchanged until that revision is approved.</span></div></div>}
              {selected.status === 'superseded' && <div className="approval-banner"><Archive size={17} /><div><strong>Retained as version history</strong><span>This row is not callable.{supersededBy ? ` Superseded by v${supersededBy.version}.` : ''}</span></div></div>}
              <div className="detail-section"><label>DESCRIPTION</label><p>{selected.description}</p></div>
              <div className="detail-section"><label>PROMPT INSTRUCTIONS</label><pre className="instructions-block">{selected.instructions}</pre></div>
              <div className="detail-section"><label>ALLOWED TOOLS <span>{selected.allowed_tools.length} / 8</span></label>{selected.allowed_tools.length ? <div className="tool-allowlist">{selected.allowed_tools.map((tool) => <code key={tool}><Check size={11} />{tool}</code>)}</div> : <p className="muted-copy">No tools. This is a prompt-only skill.</p>}</div>
              <div className="detail-metadata"><span>Source · {selected.source}</span><span>Created · {new Date(selected.created_at).toLocaleString()}</span>{selected.reviewed_at && <span>Reviewed · {new Date(selected.reviewed_at).toLocaleString()}</span>}</div>

              <div className="detail-section skill-history">
                <label>VERSION HISTORY <span>{lineage.length} retained · latest v{headVersion}</span></label>
                <div className="skill-history-list">{lineage.map((item) => (
                  <button type="button" key={item.id} aria-label={`Version ${item.version}: ${item.status}`} className={item.id === selected.id ? 'is-selected' : ''} onClick={() => setSelectedId(item.id)}>
                    <span>v{item.version}</span><span className={`status-badge status-badge--${item.status}`}>{item.status}</span><small>{new Date(item.created_at).toLocaleDateString()}</small>
                  </button>
                ))}</div>
                <p className="muted-copy">Restore creates a new pending version. It never rewrites history or bypasses approval.</p>
              </div>

              <div className="detail-actions">
                {selected.status === 'pending' && <><button className="primary-button" disabled={busy} onClick={() => void review(selected, true)}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />} Approve & activate</button><button className="secondary-button" disabled={busy} onClick={() => openRevision(selected)}>Edit draft</button><button className="secondary-button danger-button" disabled={busy} onClick={() => void review(selected, false)}><X size={15} /> Reject</button></>}
                {selected.status === 'active' && <><button className="primary-button" onClick={() => onPrefillChat(`Use the approved skill ${selected.name} to help me with: `)}><Play size={15} /> Use in chat</button>{!pendingRevision && <button className="secondary-button" disabled={busy} onClick={() => openRevision(selected)}>New revision</button>}<button className="secondary-button" disabled={busy} onClick={() => void archive(selected)}><Archive size={15} /> Archive</button></>}
                {['rejected', 'archived', 'superseded'].includes(selected.status) && !pendingRevision && <><button className="primary-button" disabled={busy} onClick={() => void restore(selected)}>Restore as new draft</button><button className="secondary-button" disabled={busy} onClick={() => openRevision(selected)}>Edit as new revision</button></>}
                {['rejected', 'archived', 'superseded'].includes(selected.status) && pendingRevision && <div className="muted-copy">Review or archive pending v{pendingRevision.version} before creating another revision.</div>}
              </div>
            </>
          ) : <div className="empty-state empty-state--tall"><Code2 size={30} /><h3>Select a proposal</h3><p>Inspect its prompt, permissions, status, and version history before making a change.</p></div>}
        </section>
      </div>

      {showCreate && (
        <Modal title={editing ? `Revise ${editing.name} v${editing.version}` : 'Forge a new skill'} eyebrow={editing ? 'APPEND-ONLY REVISION · REVIEW REQUIRED' : 'MANUAL PROPOSAL · REVIEW REQUIRED'} onClose={closeModal} wide>
          <div className="form-stack">
            {editing && <div className="approval-banner"><ShieldCheck size={17} /><div><strong>The live version will not change</strong><span>Saving creates pending v{editingHeadVersion + 1}. Names are immutable within a lineage; approval is a separate action.</span></div></div>}
            <div className="form-row">
              <label className="field"><span>Skill name {editing && <em>Immutable across revisions</em>}</span><input value={form.name} disabled={Boolean(editing)} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder="research_brief" /></label>
              <label className="field"><span>Short description</span><input value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} placeholder="Research a topic and produce a sourced brief" /></label>
            </div>
            <label className="field"><span>Prompt instructions <em>Be specific about the desired outcome and success criteria.</em></span><textarea rows={6} value={form.instructions} onChange={(event) => setForm({ ...form, instructions: event.target.value })} placeholder="When invoked, clarify the topic, search for recent reliable sources, compare the findings, and return a concise brief with links. State uncertainty…" /></label>
            <div className="field"><span>Tool allowlist <em>Only selected tools will be exposed during this skill.</em></span><div className="tool-picker">{safeTools.map((tool) => <label key={tool.name} className={form.allowed_tools.includes(tool.name) ? 'is-selected' : ''}><input type="checkbox" checked={form.allowed_tools.includes(tool.name)} onChange={() => toggleTool(tool.name)} /><span><strong>{tool.name}</strong><small>{tool.category.replaceAll('_', ' ')} · {tool.description}</small></span>{form.allowed_tools.includes(tool.name) && <Check size={14} />}</label>)}</div></div>
            <div className="modal-actions"><span className="muted-copy">{editing ? 'Creating a revision does not activate it or alter the live registry.' : 'Creating a proposal does not activate it.'}</span><button className="secondary-button" onClick={closeModal}>Cancel</button><button className="primary-button" disabled={busy || !form.name || !form.description || !form.instructions} onClick={() => void save()}>{busy ? <LoaderCircle className="spin" size={15} /> : <Sparkles size={15} />} {editing ? 'Create pending revision' : 'Create proposal'}</button></div>
          </div>
        </Modal>
      )}
    </div>
  )
}
