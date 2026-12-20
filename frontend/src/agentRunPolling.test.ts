import { describe, expect, it, vi } from 'vitest'
import { ApiError } from './api'
import { pollAgentRunUntilTerminal } from './agentRunPolling'
import type { AgentRunStatus } from './types'

const runStatus = (status: AgentRunStatus['run']['status']): AgentRunStatus => ({
  run: {
    id: 'run-1', session_id: 'session-1', status,
    provider: 'Fake', model: 'fake-model', error: null,
    created_at: '2026-12-18T00:00:00+00:00', completed_at: null,
  },
  active: status === 'running' || status === 'awaiting_approval',
  plan: null,
})

describe('agent run HTTP recovery', () => {
  it('retries a transient failure and resumes the same run until terminal', async () => {
    const fetchStatus = vi.fn()
      .mockRejectedValueOnce(new Error('connection reset'))
      .mockResolvedValueOnce(runStatus('running'))
      .mockResolvedValueOnce(runStatus('completed'))
    const sleep = vi.fn().mockResolvedValue(undefined)
    const onStatus = vi.fn()
    const onRetry = vi.fn()

    await expect(pollAgentRunUntilTerminal({
      isCurrent: () => true,
      fetchStatus,
      onStatus,
      onRetry,
      sleep,
    })).resolves.toBe('terminal')

    expect(fetchStatus).toHaveBeenCalledTimes(3)
    expect(onRetry).toHaveBeenCalledWith(expect.any(Error), 1, 400)
    expect(sleep.mock.calls.map(([delay]) => delay)).toEqual([400, 400])
    expect(onStatus.mock.calls.map(([status]) => status.run.status)).toEqual(['running', 'completed'])
  })

  it('keeps retrying transient failures with exponential backoff capped at five seconds', async () => {
    const fetchStatus = vi.fn()
    for (let index = 0; index < 7; index += 1) fetchStatus.mockRejectedValueOnce(new Error('offline'))
    fetchStatus.mockResolvedValueOnce(runStatus('completed'))
    const sleep = vi.fn().mockResolvedValue(undefined)
    const onRetry = vi.fn()

    await expect(pollAgentRunUntilTerminal({
      isCurrent: () => true,
      fetchStatus,
      onStatus: vi.fn(),
      onRetry,
      sleep,
    })).resolves.toBe('terminal')

    expect(sleep.mock.calls.map(([delay]) => delay)).toEqual([400, 800, 1600, 3200, 5000, 5000, 5000])
    expect(onRetry).toHaveBeenCalledTimes(7)
  })

  it('does not retry a permanent missing-run response', async () => {
    const sleep = vi.fn().mockResolvedValue(undefined)
    const onRetry = vi.fn()
    await expect(pollAgentRunUntilTerminal({
      isCurrent: () => true,
      fetchStatus: vi.fn().mockRejectedValue(new ApiError('Agent run not found.', 404)),
      onStatus: vi.fn(),
      onRetry,
      sleep,
    })).rejects.toMatchObject({ status: 404 })
    expect(sleep).not.toHaveBeenCalled()
    expect(onRetry).not.toHaveBeenCalled()
  })

  it('stops without applying a stale response after a session or run change', async () => {
    let current = true
    const onStatus = vi.fn()
    const sleep = vi.fn().mockResolvedValue(undefined)
    await expect(pollAgentRunUntilTerminal({
      isCurrent: () => current,
      fetchStatus: async () => {
        current = false
        return runStatus('running')
      },
      onStatus,
      sleep,
    })).resolves.toBe('stale')
    expect(onStatus).not.toHaveBeenCalled()
    expect(sleep).not.toHaveBeenCalled()
  })
})
