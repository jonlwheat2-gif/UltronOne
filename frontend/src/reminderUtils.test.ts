import { describe, expect, it, vi } from 'vitest'
import type { Reminder } from './types'
import { acceptReminderRevision, claimReminderPresentation, clearReminderPresentations, localDateTimeInputToIso, reminderEditDueInput, reminderPresentationKey, toLocalDateTimeInput, upsertReminder, withoutReminder } from './reminderUtils'
import type { ReminderRevision } from './reminderUtils'

const reminder: Reminder = {
  id: 'one', title: 'Call Mom', kind: 'reminder', due_at: '2026-12-19T18:00:00+00:00',
  created_at: '2026-12-19T17:00:00+00:00', status: 'due',
}

describe('persistent reminder presentation', () => {
  it('deduplicates retries but treats an edited due time as a new presentation', () => {
    const revised = { ...reminder, due_at: '2026-12-19T19:00:00+00:00' }
    expect(reminderPresentationKey(reminder)).toBe(reminderPresentationKey({ ...reminder }))
    expect(reminderPresentationKey(reminder)).not.toBe(reminderPresentationKey(revised))

    const presented = new Set<string>()
    expect(claimReminderPresentation(presented, reminder)).toBe(true)
    expect(claimReminderPresentation(presented, { ...reminder })).toBe(false)
    expect(claimReminderPresentation(presented, revised)).toBe(true)
    expect(presented).toEqual(new Set([reminderPresentationKey(revised)]))
    clearReminderPresentations(presented, reminder.id)
    expect(presented.size).toBe(0)
  })

  it('upserts by ID and removes acknowledged or cancelled items', () => {
    const edited = { ...reminder, title: 'Edited', status: 'scheduled' as const }
    const current = [reminder]
    expect(upsertReminder(current, { ...reminder })).toBe(current)
    expect(upsertReminder(current, edited)).toEqual([edited])
    expect(upsertReminder([], reminder)).toEqual([reminder])
    expect(withoutReminder([reminder], reminder.id)).toEqual([])
  })

  it('rejects stale queued revisions before upsert or presentation', () => {
    const newer = { ...reminder, due_at: '2026-12-19T19:00:00+00:00' }
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, newer)).toBe(true)
    expect(acceptReminderRevision(revisions, reminder)).toBe(false)
    expect(revisions.get(reminder.id)?.due_at).toBe(newer.due_at)
    expect(upsertReminder([newer], reminder)).toEqual([newer])
    expect(upsertReminder([reminder], newer)).toEqual([newer])

    const presented = new Set<string>()
    expect(claimReminderPresentation(presented, newer)).toBe(true)
    expect(claimReminderPresentation(presented, reminder)).toBe(false)
    expect(presented).toEqual(new Set([reminderPresentationKey(newer)]))
  })

  it('orders scheduled/due ties and keeps terminal revisions closed', () => {
    const scheduled = { ...reminder, status: 'scheduled' as const }
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, scheduled)).toBe(true)
    expect(acceptReminderRevision(revisions, reminder)).toBe(true)
    expect(acceptReminderRevision(revisions, scheduled)).toBe(false)
    expect(acceptReminderRevision(revisions, { ...reminder, status: 'delivered' })).toBe(true)
    expect(acceptReminderRevision(revisions, { ...reminder, due_at: '2026-12-20T19:00:00+00:00' })).toBe(false)

    const cancelled = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(cancelled, { ...reminder, status: 'cancelled' })).toBe(true)
    expect(acceptReminderRevision(cancelled, reminder)).toBe(false)
  })

  it('allows earlier scheduled edits but rejects due events for the replaced schedule', () => {
    const later = { ...reminder, due_at: '2026-12-20T18:00:00+00:00', status: 'scheduled' as const }
    const earlier = { ...reminder, due_at: '2026-12-19T18:30:00+00:00', status: 'scheduled' as const }
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, later)).toBe(true)
    expect(acceptReminderRevision(revisions, earlier)).toBe(true)
    expect(revisions.get(reminder.id)?.due_at).toBe(earlier.due_at)
    expect(acceptReminderRevision(revisions, { ...reminder, due_at: later.due_at })).toBe(false)
    expect(acceptReminderRevision(revisions, { ...reminder, due_at: earlier.due_at })).toBe(true)
  })

  it('keeps future edit dates and prefills overdue rows with a future reschedule time', () => {
    const now = Date.parse('2026-12-19T17:00:00Z')
    expect(reminderEditDueInput(reminder, now)).toBe(toLocalDateTimeInput(reminder.due_at))
    const overdue = { ...reminder, due_at: '2026-12-19T16:00:00+00:00' }
    expect(reminderEditDueInput(overdue, now)).toBe(toLocalDateTimeInput(new Date(now + 5 * 60_000)))
    expect(new Date(reminderEditDueInput(overdue, now)).getTime()).toBeGreaterThan(now)
  })

  it('round-trips datetime-local values through the browser timezone and rejects past dates', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-19T17:00:00Z'))
    try {
      const input = toLocalDateTimeInput(reminder.due_at)
      expect(input).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/)
      expect(new Date(localDateTimeInputToIso(input)).toISOString()).toBe(new Date(reminder.due_at).toISOString())
      expect(() => localDateTimeInputToIso('not-a-date')).toThrow('valid future')
      expect(() => localDateTimeInputToIso(toLocalDateTimeInput(new Date(Date.now() - 60_000)))).toThrow('valid future')
    } finally {
      vi.useRealTimers()
    }
  })
})
