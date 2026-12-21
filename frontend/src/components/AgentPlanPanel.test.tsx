// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { AgentPlan } from '../types'
import AgentPlanPanel from './AgentPlanPanel'

function plan(overrides: Partial<AgentPlan> = {}): AgentPlan {
  return {
    id: 'plan-one',
    run_id: 'run-one',
    session_id: 'session-one',
    status: 'pending',
    digest: 'a'.repeat(64),
    calls: [{
      id: 'call-one',
      name: 'record',
      arguments: { value: 'original', nested: { enabled: true } },
      digest: 'b'.repeat(64),
      category: 'local_write',
      description: 'Record an exact value.',
    }],
    call_count: 1,
    summary: 'I prepared one exact call.',
    review_reasons: ['Per-tool review: record'],
    skill: null,
    allowed_tools: null,
    created_at: '2026-12-18T00:00:00+00:00',
    expires_at: '2026-12-18T00:05:00+00:00',
    expires_in_seconds: 300,
    decided_at: null,
    ...overrides,
  }
}

afterEach(cleanup)

describe('AgentPlanPanel', () => {
  it('shows exact arguments and integrity data without auto-approving', () => {
    const onReview = vi.fn()
    const item = plan()
    render(<AgentPlanPanel plan={item} busy={false} onReview={onReview} />)
    expect(screen.getByRole('region', { name: 'Tool plan approval' })).toBeInTheDocument()
    expect(screen.getByLabelText('record arguments')).toHaveTextContent('"value": "original"')
    expect(screen.getByLabelText('record arguments')).toHaveTextContent('"enabled": true')
    expect(screen.getByText('LOCAL WRITE')).toBeInTheDocument()
    expect(screen.getByText(item.digest)).toBeInTheDocument()
    expect(screen.getByLabelText('Approval reasons')).toHaveTextContent('Per-tool review: record')
    expect(screen.getByText(/NOTHING IN THIS BATCH HAS RUN/i)).toBeInTheDocument()
    expect(onReview).not.toHaveBeenCalled()
  })

  it('returns the exact plan and explicit decision for approve and reject', () => {
    const onReview = vi.fn()
    const item = plan()
    const { unmount } = render(<AgentPlanPanel plan={item} busy={false} onReview={onReview} />)
    fireEvent.click(screen.getByRole('button', { name: /Approve exact tool plan/i }))
    expect(onReview).toHaveBeenCalledWith(item, true)
    unmount()
    render(<AgentPlanPanel plan={item} busy={false} onReview={onReview} />)
    fireEvent.click(screen.getByRole('button', { name: /Reject and stop run/i }))
    expect(onReview).toHaveBeenLastCalledWith(item, false)
    expect(onReview).toHaveBeenCalledTimes(2)
  })

  it('discloses external egress and disables duplicate decisions while busy', () => {
    const onReview = vi.fn()
    const item = plan({
      calls: [{ ...plan().calls[0], name: 'web_search', category: 'external_search', arguments: { query: 'private plan text' } }],
    })
    render(<AgentPlanPanel plan={item} busy onReview={onReview} />)
    expect(screen.getByText(/External search sends the displayed query/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Approve exact tool plan/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Reject and stop run/i })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: /Approve exact tool plan/i }))
    expect(onReview).not.toHaveBeenCalled()
  })
})
