import { describe, expect, it, vi } from 'vitest'
import type { Reminder } from './types'
import {
  acceptReminderRevision,
  claimReminderPresentation,
  clearReminderPresentations,
  defaultReminderRecurrence,
  describeReminderRecurrence,
  localDateTimeInputToIso,
  reminderDueInputToApi,
  reminderEditDueInput,
  reminderPresentationKey,
  reminderRecurrenceInput,
  toLocalDateTimeInput,
  toZonedDateTimeInput,
  upsertReminder,
  withoutReminder,
} from './reminderUtils'
import type { ReminderRevision } from './reminderUtils'

const reminder: Reminder = {
  id: 'one', title: 'Call Mom', kind: 'reminder', due_at: '2026-12-19T18:00:00+00:00',
  created_at: '2026-12-19T17:00:00+00:00', status: 'due',
  recurrence_type: 'none', recurrence_interval: 1, recurrence_unit: 'minutes',
  recurrence_timezone: 'UTC', revision: 2, last_acknowledged_at: null,
}

describe('persistent reminder presentation', () => {
  it('deduplicates retries but treats an edited due time as a new presentation', () => {
    const revised = { ...reminder, due_at: '2026-12-19T19:00:00+00:00', revision: 3 }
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
    const edited = { ...reminder, title: 'Edited', status: 'scheduled' as const, revision: 3 }
    const current = [reminder]
    expect(upsertReminder(current, { ...reminder })).toBe(current)
    expect(upsertReminder(current, edited)).toEqual([edited])
    expect(upsertReminder([], reminder)).toEqual([reminder])
    expect(withoutReminder([reminder], reminder.id)).toEqual([])
  })

  it('rejects stale queued revisions before upsert or presentation', () => {
    const newer = { ...reminder, due_at: '2026-12-19T19:00:00+00:00', revision: 3 }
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

  it('uses monotonic revisions for presentations when an edit moves earlier', () => {
    const presented = new Set<string>()
    const presentationRevisions = new Map<string, number>()
    const later = { ...reminder, due_at: '2026-12-19T19:00:00+00:00', revision: 3 }
    const earlier = { ...reminder, due_at: '2026-12-19T18:30:00+00:00', revision: 4 }
    expect(claimReminderPresentation(presented, later, presentationRevisions)).toBe(true)
    expect(claimReminderPresentation(presented, earlier, presentationRevisions)).toBe(true)
    expect(presented).toEqual(new Set([reminderPresentationKey(earlier)]))
    expect(claimReminderPresentation(presented, later, presentationRevisions)).toBe(false)
  })

  it('orders scheduled/due ties and keeps terminal revisions closed', () => {
    const scheduled = { ...reminder, status: 'scheduled' as const, revision: 1 }
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, scheduled)).toBe(true)
    expect(acceptReminderRevision(revisions, reminder)).toBe(true)
    expect(acceptReminderRevision(revisions, scheduled)).toBe(false)
    expect(acceptReminderRevision(revisions, { ...reminder, status: 'delivered', revision: 3 })).toBe(true)
    expect(acceptReminderRevision(revisions, { ...reminder, due_at: '2026-12-20T19:00:00+00:00', revision: 4 })).toBe(false)

    const cancelled = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(cancelled, { ...reminder, status: 'cancelled', revision: 3 })).toBe(true)
    expect(acceptReminderRevision(cancelled, reminder)).toBe(false)
  })

  it('uses monotonic revisions when an edit event is missed', () => {
    const later = { ...reminder, due_at: '2026-12-20T18:00:00+00:00', status: 'scheduled' as const, revision: 2 }
    const earlier = { ...reminder, due_at: '2026-12-19T18:30:00+00:00', status: 'scheduled' as const, revision: 3 }
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, later)).toBe(true)
    expect(acceptReminderRevision(revisions, earlier)).toBe(true)
    expect(revisions.get(reminder.id)?.due_at).toBe(earlier.due_at)
    // A lower-revision due event for the replaced schedule is stale.
    expect(acceptReminderRevision(revisions, { ...reminder, due_at: later.due_at, revision: 2 })).toBe(false)
    // If the edit event was missed, the newer due event is still authoritative.
    const missedEdit = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(missedEdit, later)).toBe(true)
    expect(acceptReminderRevision(missedEdit, { ...reminder, due_at: earlier.due_at, revision: 4 })).toBe(true)
  })

  it('accepts identical due retries without allowing equal-revision conflicts', () => {
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, reminder)).toBe(true)
    expect(acceptReminderRevision(revisions, { ...reminder })).toBe(true)
    expect(acceptReminderRevision(revisions, { ...reminder, due_at: '2026-12-19T19:00:00+00:00' })).toBe(false)
    expect(acceptReminderRevision(revisions, { ...reminder, status: 'scheduled' })).toBe(false)
    expect(upsertReminder([reminder], { ...reminder, title: 'conflicting content' })).toEqual([reminder])
  })

  it('advances a recurring acknowledgment without accepting its stale due event', () => {
    const recurring = {
      ...reminder,
      recurrence_type: 'interval' as const,
      recurrence_interval: 5,
      recurrence_unit: 'minutes' as const,
    }
    const next = {
      ...recurring,
      status: 'scheduled' as const,
      due_at: '2026-12-19T18:05:00+00:00',
      revision: 3,
      last_acknowledged_at: '2026-12-19T18:00:00+00:00',
    }
    const revisions = new Map<string, ReminderRevision>()
    expect(acceptReminderRevision(revisions, recurring)).toBe(true)
    expect(acceptReminderRevision(revisions, next)).toBe(true)
    expect(acceptReminderRevision(revisions, recurring)).toBe(false)
    expect(acceptReminderRevision(revisions, { ...next, status: 'due', revision: 4 })).toBe(true)
    expect(acceptReminderRevision(revisions, { ...next, status: 'scheduled', revision: 3 })).toBe(false)
    expect(upsertReminder([recurring], next)).toEqual([next])
    expect(upsertReminder([next], recurring)).toEqual([next])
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

  it('uses the rule timezone for recurring edit prefill and naive API wall times', () => {
    expect(toZonedDateTimeInput('2026-03-08T08:30:00Z', 'America/Chicago')).toBe('2026-03-08T03:30')
    const rule = { type: 'daily' as const, interval: 1, unit: 'days' as const, timezone: 'America/Chicago' }
    expect(reminderDueInputToApi('2026-03-09T02:30', rule)).toBe('2026-03-09T02:30')
    expect(reminderEditDueInput(reminder, Date.parse('2026-03-08T07:00:00Z'), 'America/Chicago'))
      .toBe('2026-12-19T12:00')
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-19T17:00:00Z'))
    try {
      expect(reminderDueInputToApi('2026-12-19T18:00', { ...rule, type: 'none' }))
        .toBe(new Date('2026-12-19T18:00').toISOString())
    } finally {
      vi.useRealTimers()
    }
  })

  it('describes explicit recurrence and round-trips its editable input', () => {
    const recurring = {
      ...reminder,
      recurrence_type: 'daily' as const,
      recurrence_interval: 2,
      recurrence_unit: 'days' as const,
      recurrence_timezone: 'America/Chicago',
    }
    expect(reminderRecurrenceInput(recurring)).toEqual({
      type: 'daily', interval: 2, unit: 'days', timezone: 'America/Chicago',
    })
    expect(describeReminderRecurrence(recurring)).toBe('Every 2 days · America/Chicago')
    expect(describeReminderRecurrence(reminder)).toBe('')
    expect(defaultReminderRecurrence().type).toBe('none')
    expect(describeReminderRecurrence({ ...recurring, recurrence_type: 'interval', recurrence_unit: 'hours' }))
      .toBe('Every 2 hours · elapsed time')
  })
})
