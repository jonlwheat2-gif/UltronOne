import { useState } from 'react'
import { Bell, Check, Clock3, ExternalLink, LoaderCircle, Pencil, Trash2, X } from 'lucide-react'
import type { Reminder, ReminderRecurrenceInput } from '../types'
import {
  describeReminderRecurrence,
  isRecurringReminder,
  reminderDueInputToApi,
  reminderEditDueInput,
  reminderRecurrenceInput,
} from '../reminderUtils'
import ReminderRecurrenceFields from './ReminderRecurrenceFields'

interface DueReminderTrayProps {
  reminders: Reminder[]
  busyId: string
  onAcknowledge: (id: string) => Promise<boolean>
  onSnooze: (id: string, minutes: number) => Promise<boolean>
  onEdit: (id: string, title: string, dueAt: string, recurrence?: ReminderRecurrenceInput) => Promise<boolean>
  onCancel: (id: string) => Promise<boolean>
  onOpenDesktop: () => void
  onDismiss: (id: string) => void
}

/**
 * A visible, persistent representation of the server-side due outbox.
 * Dismissing a card is only a local visual choice; it never acknowledges the
 * server row. The Desktop outbox and a later due revision remain available.
 */
export default function DueReminderTray({
  reminders, busyId, onAcknowledge, onSnooze, onEdit, onCancel, onOpenDesktop, onDismiss,
}: DueReminderTrayProps) {
  const [editingId, setEditingId] = useState('')
  const [title, setTitle] = useState('')
  const [dueAt, setDueAt] = useState('')
  const [recurrence, setRecurrence] = useState<ReminderRecurrenceInput>(() => reminderRecurrenceInput({}))
  const [formError, setFormError] = useState('')

  if (reminders.length === 0) return null

  const beginEdit = (reminder: Reminder) => {
    setEditingId(reminder.id)
    setTitle(reminder.title)
    setDueAt(reminderEditDueInput(reminder, Date.now(), isRecurringReminder(reminder) ? reminder.recurrence_timezone : undefined))
    setRecurrence(reminderRecurrenceInput(reminder))
    setFormError('')
  }

  const saveEdit = async (id: string) => {
    try {
      const dueValue = reminderDueInputToApi(dueAt, recurrence)
      if (await onEdit(id, title.trim(), dueValue, recurrence)) setEditingId('')
    } catch (error) {
      setFormError(error instanceof Error ? error.message : 'Choose a valid future date and time.')
    }
  }

  return (
    <aside className="due-reminder-tray" aria-label="Due reminders" aria-live="polite">
      <div className="due-reminder-tray__heading">
        <div><Bell size={16} /><strong>Due now</strong><span>{reminders.length} awaiting acknowledgment</span></div>
        <button className="icon-button icon-button--small" onClick={onOpenDesktop} aria-label="Open reminder settings"><ExternalLink size={14} /></button>
      </div>
      <p className="due-reminder-tray__note">Notifications are best-effort. Acknowledge only after you have seen the reminder; dismissing this tray does not acknowledge it. Recurring rows advance once, and missed occurrences coalesce.</p>
      <div className="due-reminder-tray__list">
        {reminders.map((reminder) => {
          const busy = busyId === reminder.id
          const editing = editingId === reminder.id
          return (
            <article className="due-reminder-card" key={reminder.id}>
              <div className="due-reminder-card__top">
                <div className="reminder-item__icon">{reminder.kind === 'timer' ? <Clock3 size={15} /> : <Bell size={15} />}</div>
                <div><strong>{reminder.title}</strong><span>{new Date(reminder.due_at).toLocaleString()} · {reminder.kind}{describeReminderRecurrence(reminder) ? ` · ${describeReminderRecurrence(reminder)}` : ''}</span></div>
                <button className="icon-button icon-button--small" disabled={busy} onClick={() => onDismiss(reminder.id)} aria-label={`Dismiss ${reminder.title} from this view`}><X size={13} /></button>
              </div>
              {editing ? (
                <div className="due-reminder-card__edit">
                  <small className="muted-copy">Saving reschedules this due reminder. Review the future date before saving.</small>
                  <input value={title} maxLength={200} onChange={(event) => setTitle(event.target.value)} aria-label="Edit reminder title" />
                  <input type="datetime-local" value={dueAt} onChange={(event) => setDueAt(event.target.value)} aria-label="Edit reminder due time" />
                  <ReminderRecurrenceFields value={recurrence} onChange={setRecurrence} disabled={busy} labelPrefix="Due reminder" />
                  {formError && <span className="form-error">{formError}</span>}
                  <div><button className="secondary-button" disabled={busy || !title.trim()} onClick={() => void saveEdit(reminder.id)}>{busy ? <LoaderCircle className="spin" size={13} /> : <Check size={13} />} Save</button><button className="secondary-button" disabled={busy} onClick={() => setEditingId('')}>Cancel edit</button></div>
                </div>
              ) : (
                <div className="due-reminder-card__actions">
                  <button className="primary-button" disabled={busy} onClick={() => void onAcknowledge(reminder.id)}>{busy ? <LoaderCircle className="spin" size={13} /> : <Check size={13} />} {isRecurringReminder(reminder) ? 'Acknowledge & schedule next' : 'Mark delivered'}</button>
                  <button className="secondary-button" disabled={busy} onClick={() => void onSnooze(reminder.id, 5)}><Clock3 size={13} /> +5 min</button>
                  <button className="secondary-button" disabled={busy} onClick={() => void onSnooze(reminder.id, 15)}><Clock3 size={13} /> +15 min</button>
                  <button className="icon-button icon-button--small" disabled={busy} onClick={() => beginEdit(reminder)} aria-label={`Edit ${reminder.title}`}><Pencil size={13} /></button>
                  <button className="icon-button icon-button--small" disabled={busy} onClick={() => void onCancel(reminder.id)} aria-label={`Cancel ${reminder.title}`}><Trash2 size={13} /></button>
                </div>
              )}
            </article>
          )
        })}
      </div>
    </aside>
  )
}
