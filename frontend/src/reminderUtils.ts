import type { Reminder } from './types'

/** A retry is the same presentation only when both identity and due revision match. */
export function reminderPresentationKey(reminder: Pick<Reminder, 'id' | 'due_at'>) {
  return `${reminder.id}:${reminder.due_at}`
}

export type ReminderRevision = Pick<Reminder, 'id' | 'due_at' | 'status'>

export function compareReminderRevisions(left: Pick<Reminder, 'due_at'>, right: Pick<Reminder, 'due_at'>) {
  const leftTime = Date.parse(left.due_at)
  const rightTime = Date.parse(right.due_at)
  if (Number.isFinite(leftTime) && Number.isFinite(rightTime)) {
    return leftTime === rightTime ? 0 : leftTime < rightTime ? -1 : 1
  }
  return left.due_at === right.due_at ? 0 : Number.NaN
}

/**
 * Order queued revisions using the backend's future-scheduled/past-due invariant.
 * Scheduled edits may move earlier; only the matching scheduled due time may mature.
 */
export function shouldAcceptReminderRevision(current: ReminderRevision | undefined, incoming: ReminderRevision) {
  if (!current) return true
  if (current.id !== incoming.id) return false
  if (current.status === 'delivered' || current.status === 'cancelled') return false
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
  revisions.set(reminder.id, { id: reminder.id, due_at: reminder.due_at, status: reminder.status })
  return true
}

export function upsertReminder(items: Reminder[], reminder: Reminder) {
  const index = items.findIndex((item) => item.id === reminder.id)
  if (index < 0) return [...items, reminder]
  const current = items[index]
  if (current.status === 'due' && reminder.status === 'due'
    && compareReminderRevisions(current, reminder) > 0) return items
  if (current.title === reminder.title && current.kind === reminder.kind
    && current.due_at === reminder.due_at && current.created_at === reminder.created_at
    && current.status === reminder.status) return items
  return items.map((item) => item.id === reminder.id ? reminder : item)
}

export function withoutReminder(items: Reminder[], id: string) {
  return items.filter((item) => item.id !== id)
}

/** Claim one browser/native presentation per due revision and prune older revisions. */
export function claimReminderPresentation(presented: Set<string>, reminder: Pick<Reminder, 'id' | 'due_at'>) {
  const key = reminderPresentationKey(reminder)
  const prefix = `${reminder.id}:`
  const hasNewerPresentation = [...presented].some((candidate) => candidate.startsWith(prefix)
    && compareReminderRevisions(reminder, { due_at: candidate.slice(prefix.length) }) < 0)
  if (hasNewerPresentation) return false
  const firstPresentation = !presented.has(key)
  for (const candidate of [...presented]) {
    if (candidate.startsWith(prefix) && candidate !== key) presented.delete(candidate)
  }
  if (firstPresentation) presented.add(key)
  return firstPresentation
}

export function clearReminderPresentations(presented: Set<string>, id: string) {
  const prefix = `${id}:`
  for (const candidate of [...presented]) {
    if (candidate.startsWith(prefix)) presented.delete(candidate)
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
export function reminderEditDueInput(reminder: Pick<Reminder, 'due_at'>, now = Date.now()) {
  const due = new Date(reminder.due_at)
  if (Number.isNaN(due.getTime())) return ''
  return toLocalDateTimeInput(due.getTime() > now ? due : new Date(now + 5 * 60_000))
}

export function localDateTimeInputToIso(value: string) {
  const date = new Date(value)
  if (!value || Number.isNaN(date.getTime()) || date.getTime() <= Date.now()) {
    throw new Error('Choose a valid future date and time.')
  }
  return date.toISOString()
}
