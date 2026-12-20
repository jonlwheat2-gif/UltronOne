import { ApiError } from './api'
import type { AgentRunStatus } from './types'

export const terminalAgentRun = (status: AgentRunStatus['run']['status']) =>
  ['completed', 'cancelled', 'failed'].includes(status)

interface PollAgentRunOptions {
  isCurrent: () => boolean
  fetchStatus: () => Promise<AgentRunStatus>
  onStatus: (status: AgentRunStatus) => void
  onRetry?: (error: unknown, attempt: number, delayMs: number) => void
  sleep?: (delayMs: number) => Promise<void>
}

const defaultSleep = (delayMs: number) => new Promise<void>((resolve) => {
  window.setTimeout(resolve, delayMs)
})

/**
 * Poll only while the caller's run/session is still current. Transport and 5xx
 * failures retry with bounded exponential backoff; permanent API responses do
 * not create an endless request loop. Deduplication remains the caller's job.
 */
export async function pollAgentRunUntilTerminal({
  isCurrent,
  fetchStatus,
  onStatus,
  onRetry,
  sleep = defaultSleep,
}: PollAgentRunOptions): Promise<'terminal' | 'stale'> {
  let failures = 0
  while (isCurrent()) {
    let status: AgentRunStatus
    try {
      status = await fetchStatus()
    } catch (error) {
      if (!isCurrent()) return 'stale'
      if (error instanceof ApiError && error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) {
        throw error
      }
      failures += 1
      const delayMs = Math.min(400 * 2 ** (failures - 1), 5000)
      onRetry?.(error, failures, delayMs)
      await sleep(delayMs)
      continue
    }
    if (!isCurrent()) return 'stale'
    failures = 0
    onStatus(status)
    if (terminalAgentRun(status.run.status)) return 'terminal'
    await sleep(400)
  }
  return 'stale'
}
