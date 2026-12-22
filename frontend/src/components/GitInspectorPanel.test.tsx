// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import type { GitInspection } from '../types'
import GitInspectorPanel from './GitInspectorPanel'

vi.mock('../api', () => ({ api: { gitInspection: vi.fn() } }))

const report: GitInspection = {
  captured_at: '2026-12-21T23:00:00+00:00',
  branch: 'feature/read-only',
  detached: false,
  has_commits: true,
  head: 'a'.repeat(40),
  branches: ['main', 'feature/read-only'],
  branches_truncated: true,
  status: [{ code: ' M', path: '<img src=x onerror=alert(1)>' }],
  status_total: 201,
  status_truncated: true,
  diff: [{ additions: 2, deletions: 1, binary: false, path: 'src/example.ts' }],
  diff_total: 101,
  diff_truncated: true,
  diff_check: 'issues_found',
  commits: [{ id: 'b'.repeat(40), short_id: 'bbbbbbb', subject: '<script>window.injected=true</script>' }],
  filters_disabled: 1,
  text_limit: 240,
  read_only: true,
  note: 'Metadata only; repository text is not sent to a model.',
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.useRealTimers()
})

describe('GitInspectorPanel explicit read boundary', () => {
  it('does not poll or inspect merely because access is enabled', async () => {
    vi.useFakeTimers()
    const view = render(<GitInspectorPanel enabled={false} available />)
    expect(screen.getByText(/Inspection is disabled/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Inspect repository' })).not.toBeInTheDocument()

    view.rerender(<GitInspectorPanel enabled available={false} />)
    expect(screen.getByText(/Git or the fixed root directory is unavailable/)).toBeInTheDocument()
    view.rerender(<GitInspectorPanel enabled available />)
    const button = screen.getByRole('button', { name: 'Inspect repository' })
    await act(async () => { vi.advanceTimersByTime(120_000) })
    expect(api.gitInspection).not.toHaveBeenCalled()
    vi.useRealTimers()

    vi.mocked(api.gitInspection).mockResolvedValue(report)
    fireEvent.click(button)
    await act(async () => { await Promise.resolve() })
    expect(api.gitInspection).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('src/example.ts')).toBeInTheDocument()
  })

  it('renders repository text as text and discloses list/filter limits', async () => {
    vi.mocked(api.gitInspection).mockResolvedValue(report)
    const { container } = render(<GitInspectorPanel enabled available />)
    fireEvent.click(screen.getByRole('button', { name: 'Inspect repository' }))

    expect(await screen.findByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
    expect(screen.getByText('<script>window.injected=true</script>')).toBeInTheDocument()
    expect(container.querySelector('img')).not.toBeInTheDocument()
    expect(container.querySelector('script')).not.toBeInTheDocument()
    expect(screen.getByText(/One or more lists are capped/)).toBeInTheDocument()
    expect(screen.getByText(/Filter-dependent status or diff statistics can differ/)).toBeInTheDocument()
    expect(screen.getByText(/201/)).toBeInTheDocument()
    expect(screen.getByText(/101/)).toBeInTheDocument()
    expect(screen.getByText(/Metadata only; repository text is not sent to a model/)).toBeInTheDocument()
  })

  it('clears displayed repository data on opt-out or availability loss', async () => {
    vi.mocked(api.gitInspection).mockResolvedValue(report)
    const view = render(<GitInspectorPanel enabled available />)
    fireEvent.click(screen.getByRole('button', { name: 'Inspect repository' }))
    expect(await screen.findByText('src/example.ts')).toBeInTheDocument()

    view.rerender(<GitInspectorPanel enabled={false} available />)
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
    expect(screen.queryByText('feature/read-only')).not.toBeInTheDocument()

    view.rerender(<GitInspectorPanel enabled available />)
    fireEvent.click(screen.getByRole('button', { name: 'Inspect repository' }))
    expect(await screen.findByText('src/example.ts')).toBeInTheDocument()
    view.rerender(<GitInspectorPanel enabled available={false} />)
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Inspect/ })).not.toBeInTheDocument()
    expect(api.gitInspection).toHaveBeenCalledTimes(2)
  })

  it('invalidates an in-flight response when access is revoked and requires a new press', async () => {
    const pending = deferred<GitInspection>()
    vi.mocked(api.gitInspection).mockReturnValue(pending.promise)
    const view = render(<GitInspectorPanel enabled available />)
    fireEvent.click(screen.getByRole('button', { name: 'Inspect repository' }))
    expect(api.gitInspection).toHaveBeenCalledTimes(1)

    view.rerender(<GitInspectorPanel enabled={false} available />)
    await act(async () => { pending.resolve(report) })
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    view.rerender(<GitInspectorPanel enabled available />)
    expect(api.gitInspection).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Inspect repository' })).toBeEnabled()
  })

  it('removes stale results on refresh failure and prevents duplicate in-flight reads', async () => {
    const pending = deferred<GitInspection>()
    vi.mocked(api.gitInspection)
      .mockResolvedValueOnce(report)
      .mockReturnValueOnce(pending.promise)
    render(<GitInspectorPanel enabled available />)
    fireEvent.click(screen.getByRole('button', { name: 'Inspect repository' }))
    expect(await screen.findByText('src/example.ts')).toBeInTheDocument()

    const refresh = screen.getByRole('button', { name: 'Inspect again' })
    fireEvent.click(refresh)
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Inspecting…' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Inspecting…' }))
    expect(api.gitInspection).toHaveBeenCalledTimes(2)

    await act(async () => { pending.reject(new Error('Git inspection exceeded its time limit; no retry was attempted.')) })
    expect(await screen.findByRole('alert')).toHaveTextContent('exceeded its time limit')
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Inspect repository' })).toBeEnabled())
  })

  it('resynchronizes Desktop status when the backend revokes access', async () => {
    const onAvailabilityLost = vi.fn()
    vi.mocked(api.gitInspection).mockRejectedValue(Object.assign(
      new Error('Git inspection is unavailable for the fixed repository root.'),
      { status: 503 },
    ))
    render(<GitInspectorPanel enabled available onAvailabilityLost={onAvailabilityLost} />)
    fireEvent.click(screen.getByRole('button', { name: 'Inspect repository' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('unavailable for the fixed repository root')
    expect(onAvailabilityLost).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('src/example.ts')).not.toBeInTheDocument()
  })
})
