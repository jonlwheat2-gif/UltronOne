import type { Reminder, ReminderRecurrenceInput, ReminderRecurrenceType } from './types'

/** A retry is the same presentation only when identity and due occurrence match. */
export function reminderPresentationKey(reminder: Pick<Reminder, 'id' | 'due_at'>) {
  return `${reminder.id}:${reminder.due_at}`
}

export type ReminderRevision = Pick<Reminder, 'id' | 'due_at' | 'status'> & {
  revision?: number
}

export function compareReminderRevisions(left: Pick<Reminder, 'due_at'>, right: Pick<Reminder, 'due_at'>) {
  const leftTime = Date.parse(left.due_at)
  const rightTime = Date.parse(right.due_at)
  if (Number.isFinite(leftTime) && Number.isFinite(rightTime)) {
    return leftTime === rightTime ? 0 : leftTime < rightTime ? -1 : 1
  }
  return left.due_at === right.due_at ? 0 : Number.NaN
}

function revisionNumber(value: number | undefined) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined
}

/**
 * Order queued revisions using the backend's monotonic row revision. The
 * due-time fallback keeps old queued events from a pre-revision runtime from
 * being interpreted as newer than a versioned row.
 */
export function shouldAcceptReminderRevision(current: ReminderRevision | undefined, incoming: ReminderRevision) {
  if (!current) return true
  if (current.id !== incoming.id) return false
  if (current.status === 'delivered' || current.status === 'cancelled') {
    // Terminal rows are closed, but an identical retry is harmless and keeps
    // HTTP recovery idempotent. No terminal row can be reopened by an event.
    return current.status === incoming.status && current.due_at === incoming.due_at
      && revisionNumber(current.revision) === revisionNumber(incoming.revision)
  }

  const currentRevision = revisionNumber(current.revision)
  const incomingRevision = revisionNumber(incoming.revision)
  if (currentRevision !== undefined || incomingRevision !== undefined) {
    if (currentRevision === undefined) return incomingRevision !== undefined
    if (incomingRevision === undefined || incomingRevision < currentRevision) return false
    if (incomingRevision === currentRevision) {
      // Due retries intentionally repeat the same row revision. They may
      // refresh the outbox, but must not change its occurrence or state.
      return current.due_at === incoming.due_at && current.status === incoming.status
    }
    // A strictly newer backend revision is authoritative even when an edit
    // changed the due instant and its intermediate socket event was missed.
    // Older revisions are rejected above, so a replaced schedule cannot win.
    return true
  }

  // Legacy fallback for events created before schema v7. New backend rows
  // always take the monotonic-revision branch above.
  if (current.status === 'scheduled' && incoming.status === 'scheduled') return true
  const order = compareReminderRevisions(incoming, current)
  if (!Number.isFinite(order)) return false
  if (current.status === 'scheduled') return order === 0
  if (incoming.status === 'scheduled') return order > 0
  return order >= 0
}

/** Gate queued socket events before they can alter state or presentation. */
export function acceptReminderRevision(revisions: Map<string, ReminderRevision>, reminder: ReminderRevision) {
  if (!shouldAcceptReminderRevision(revisions.get(reminder.id), reminder)) return false
  revisions.set(reminder.id, {
    id: reminder.id,
    due_at: reminder.due_at,
    status: reminder.status,
    revision: reminder.revision,
  })
  return true
}

export function upsertReminder(items: Reminder[], reminder: Reminder) {
  const index = items.findIndex((item) => item.id === reminder.id)
  if (index < 0) return [...items, reminder]
  const current = items[index]
  if (current.revision !== undefined || reminder.revision !== undefined) {
    if (!shouldAcceptReminderRevision(current, reminder)) return items
    // Equal revisions are idempotent retries, not permission to replace a
    // row with different content. The presentation claim is handled apart.
    if (current.revision === reminder.revision) return items
  } else if (current.status === 'due' && reminder.status === 'due'
    && compareReminderRevisions(current, reminder) > 0) return items
  if (current.title === reminder.title && current.kind === reminder.kind
    && current.due_at === reminder.due_at && current.created_at === reminder.created_at
    && current.status === reminder.status
    && current.recurrence_type === reminder.recurrence_type
    && current.recurrence_interval === reminder.recurrence_interval
    && current.recurrence_unit === reminder.recurrence_unit
    && current.recurrence_timezone === reminder.recurrence_timezone
    && current.revision === reminder.revision
    && current.last_acknowledged_at === reminder.last_acknowledged_at) return items
  return items.map((item) => item.id === reminder.id ? reminder : item)
}

export function withoutReminder(items: Reminder[], id: string) {
  return items.filter((item) => item.id !== id)
}

/**
 * Claim one browser/native presentation per due occurrence and prune older occurrences.
 * The optional revision index lets the App distinguish a newer edit that moves
 * earlier from a stale queued event; the occurrence key itself remains stable
 * so identical retries are still deduplicated.
 */
export function claimReminderPresentation(
  presented: Set<string>,
  reminder: Pick<Reminder, 'id' | 'due_at'> & { revision?: number },
  presentationRevisions?: Map<string, number>,
) {
  const key = reminderPresentationKey(reminder)
  const prefix = `${reminder.id}:`
  const incomingRevision = revisionNumber(reminder.revision)
  const candidates = new Set([...presented, ...(presentationRevisions?.keys() || [])])
  const hasNewerPresentation = [...candidates].some((candidate) => {
    if (!candidate.startsWith(prefix)) return false
    const candidateRevision = presentationRevisions?.get(candidate)
    if (incomingRevision !== undefined && candidateRevision !== undefined) {
      return incomingRevision < candidateRevision
    }
    return compareReminderRevisions(reminder, { due_at: candidate.slice(prefix.length) }) < 0
  })
  if (hasNewerPresentation) return false
  const firstPresentation = !candidates.has(key)
  for (const candidate of candidates) {
    if (candidate.startsWith(prefix) && candidate !== key) {
      presented.delete(candidate)
      presentationRevisions?.delete(candidate)
    }
  }
  if (firstPresentation) {
    presented.add(key)
    if (incomingRevision === undefined) presentationRevisions?.delete(key)
    else presentationRevisions?.set(key, incomingRevision)
  } else if (incomingRevision !== undefined) {
    const previousRevision = presentationRevisions?.get(key)
    if (previousRevision === undefined || incomingRevision > previousRevision) {
      presentationRevisions?.set(key, incomingRevision)
    }
  }
  return firstPresentation
}

export function clearReminderPresentations(
  presented: Set<string>,
  id: string,
  presentationRevisions?: Map<string, number>,
) {
  const prefix = `${id}:`
  const candidates = new Set([...presented, ...(presentationRevisions?.keys() || [])])
  for (const candidate of candidates) {
    if (candidate.startsWith(prefix)) {
      presented.delete(candidate)
      presentationRevisions?.delete(candidate)
    }
  }
}

/** Convert an ISO instant to the value required by datetime-local. */
export function toLocalDateTimeInput(value: string | Date) {
  const date = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 16)
}

/** Keep future edits intact; prefill overdue rows with a visible reschedule time. */
export function toZonedDateTimeInput(value: string | Date, timeZone: string) {
  const date = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  try {
    const parts = new Intl.DateTimeFormat('en-US', {
      timeZone,
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).formatToParts(date)
    const part = (type: string) => parts.find((candidate) => candidate.type === type)?.value || ''
    return `${part('year')}-${part('month')}-${part('day')}T${part('hour')}:${part('minute')}`
  } catch {
    return toLocalDateTimeInput(date)
  }
}

export function reminderEditDueInput(reminder: Pick<Reminder, 'due_at'>, now = Date.now(), timeZone?: string) {
  const due = new Date(reminder.due_at)
  if (Number.isNaN(due.getTime())) return ''
  const value = due.getTime() > now ? due : new Date(now + 5 * 60_000)
  return timeZone ? toZonedDateTimeInput(value, timeZone) : toLocalDateTimeInput(value)
}

export function localDateTimeInputToIso(value: string) {
  const date = new Date(value)
  if (!value || Number.isNaN(date.getTime()) || date.getTime() <= Date.now()) {
    throw new Error('Choose a valid future date and time.')
  }
  return date.toISOString()
}

/**
 * Recurring forms submit wall time plus their explicit zone so the backend can
 * apply its DST policy. One-shot forms retain the original ISO-instant contract.
 * The backend still performs the authoritative future/zone validation.
 */
export function reminderDueInputToApi(value: string, recurrence?: ReminderRecurrenceInput) {
  if (!value || Number.isNaN(new Date(value).getTime())) {
    throw new Error('Choose a valid future date and time.')
  }
  if (recurrence && recurrence.type !== 'none') return value
  return localDateTimeInputToIso(value)
}

export function browserReminderTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

export function defaultReminderRecurrence(): ReminderRecurrenceInput {
  return { type: 'none', interval: 1, unit: 'minutes', timezone: browserReminderTimezone() }
}

export function reminderRecurrenceInput(reminder: Partial<Reminder>): ReminderRecurrenceInput {
  const type = (reminder.recurrence_type || 'none') as ReminderRecurrenceType
  return {
    type,
    interval: reminder.recurrence_interval || 1,
    unit: reminder.recurrence_unit || (type === 'daily' ? 'days' : type === 'weekly' ? 'weeks' : 'minutes'),
    timezone: reminder.recurrence_timezone || browserReminderTimezone(),
  }
}

export function isRecurringReminder(reminder: Partial<Reminder>) {
  return (reminder.recurrence_type || 'none') !== 'none'
}

export function describeReminderRecurrence(reminder: Partial<Reminder>) {
  const type = reminder.recurrence_type || 'none'
  const interval = reminder.recurrence_interval || 1
  if (type === 'none') return ''
  if (type === 'interval') {
    const unit = reminder.recurrence_unit || 'minutes'
    const singular = unit === 'minutes' ? 'minute' : unit === 'hours' ? 'hour' : 'day'
    return `Every ${interval} ${singular}${interval === 1 ? '' : 's'} · elapsed time`
  }
  const unit = type === 'daily' ? 'day' : 'week'
  return `Every ${interval} ${unit}${interval === 1 ? '' : 's'} · ${reminder.recurrence_timezone || 'local time'}`
}
