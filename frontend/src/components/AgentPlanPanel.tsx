import { Check, Clock3, ExternalLink, LoaderCircle, ShieldCheck, X } from 'lucide-react'
import type { AgentPlan } from '../types'

interface AgentPlanPanelProps {
  plan: AgentPlan
  busy: boolean
  onReview: (plan: AgentPlan, approve: boolean) => void | Promise<void>
}

const categoryLabels: Record<string, string> = {
  local_read: 'LOCAL READ',
  local_write: 'LOCAL WRITE',
  external_search: 'EXTERNAL SEARCH',
  mcp_external: 'MCP · UNTRUSTED',
  skill_proposal: 'SKILL PROPOSAL',
  approved_skill: 'APPROVED SKILL',
  unknown: 'REVIEW CAREFULLY',
}

export default function AgentPlanPanel({ plan, busy, onReview }: AgentPlanPanelProps) {
  const hasExternalSearch = plan.calls.some((call) => call.category === 'external_search')
  const hasMCPCall = plan.calls.some((call) => call.category === 'mcp_external' || call.policy_digest)
  return (
    <section className="agent-plan-panel message-enter" aria-label="Tool plan approval">
      <div className="agent-plan-panel__heading">
        <span className="agent-plan-panel__icon"><ShieldCheck size={19} /></span>
        <div><div className="eyebrow">APPROVAL REQUIRED · NOTHING IN THIS BATCH HAS RUN</div><h3>Review the exact tool plan</h3></div>
        <span className="agent-plan-panel__count">{plan.call_count} call{plan.call_count === 1 ? '' : 's'}</span>
      </div>
      {plan.summary && <p className="agent-plan-panel__summary">{plan.summary}</p>}
      {plan.review_reasons?.length > 0 && <ul className="agent-plan-panel__reasons" aria-label="Approval reasons">
        {plan.review_reasons.map(reason => <li key={reason}>{reason}</li>)}
      </ul>}
      <ol className="agent-plan-panel__calls">
        {plan.calls.map((call, index) => (
          <li key={`${call.id}-${index}`}>
            <div className="agent-plan-call__heading">
              <span className="agent-plan-call__index">{index + 1}</span>
              <code>{call.name}</code>
              <span className={`agent-plan-call__category agent-plan-call__category--${call.category}`}>{categoryLabels[call.category] || 'REVIEW CAREFULLY'}</span>
            </div>
            <p>{call.description}</p>
            {call.egress && <div className="agent-plan-call__egress"><ExternalLink size={15} /><div><strong>Data egress to {call.egress.destination}</strong><span>{call.egress.data}</span><small>Server revision {call.egress.server_revision} · tool revision {call.egress.tool_revision} · {call.egress.response}</small>{call.policy_digest && <code>Policy digest: {call.policy_digest}</code>}</div></div>}
            <pre aria-label={`${call.name} arguments`}>{JSON.stringify(call.arguments, null, 2)}</pre>
            <small>Call {call.id} · digest {call.digest.slice(0, 16)}…</small>
          </li>
        ))}
      </ol>
      {hasExternalSearch && <div className="agent-plan-panel__warning"><ExternalLink size={15} /><span>External search sends the displayed query to the search service. Returned pages and snippets remain untrusted data, not instructions.</span></div>}
      {hasMCPCall && <div className="agent-plan-panel__warning"><ShieldCheck size={15} /><span>MCP tools send the exact displayed arguments to the disclosed destination. Remote descriptions, results, and read-only annotations are untrusted. Any server, tool, or definition revision change invalidates this approval before a call.</span></div>}
      <div className="agent-plan-panel__warning"><Clock3 size={15} /><span>Expires {new Date(plan.expires_at).toLocaleString()}. Approval applies only to this exact batch; every later batch needs fresh review. Rejection stops the run and does not undo earlier approved actions.</span></div>
      <details className="agent-plan-panel__digest"><summary>Plan integrity and scope</summary><code>{plan.digest}</code><span>{plan.skill ? `Skill: ${plan.skill}` : 'Top-level agent run'} · {plan.allowed_tools ? `Allowlist: ${plan.allowed_tools.join(', ')}` : 'Standard run tool registry'}</span></details>
      <div className="agent-plan-panel__actions">
        <button type="button" className="secondary-button danger-button" disabled={busy} onClick={() => void onReview(plan, false)}><X size={15} /> Reject and stop run</button>
        <button type="button" className="primary-button" disabled={busy} onClick={() => void onReview(plan, true)}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />} Approve exact tool plan</button>
      </div>
    </section>
  )
}
