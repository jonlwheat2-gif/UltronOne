import type { Reminder } from './types'

/** A retry is the same presentation only when both identity and due revision match. */
export function reminderPresentationKey(reminder: Pick<Reminder, 'id' | 'due_at'>) {
  return `${reminder.id}:${reminder.due_at}`
}

export function upsertReminder(items: Reminder[], reminder: Reminder) {
  const index = items.findIndex((item) => item.id === reminder.id)
  if (index < 0) return [...items, reminder]
  const current = items[index]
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
  const firstPresentation = !presented.has(key)
  const prefix = `${reminder.id}:`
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
