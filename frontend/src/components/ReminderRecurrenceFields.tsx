import type { ReminderRecurrenceInput, ReminderRecurrenceType } from '../types'

interface ReminderRecurrenceFieldsProps {
  value: ReminderRecurrenceInput
  onChange: (value: ReminderRecurrenceInput) => void
  disabled?: boolean
  labelPrefix: string
}

const limitFor = (value: ReminderRecurrenceInput) => {
  if (value.type === 'daily') return 365
  if (value.type === 'weekly') return 52
  if (value.type === 'interval' && value.unit === 'minutes') return 10_080
  if (value.type === 'interval' && value.unit === 'hours') return 168
  return 365
}

/** Explicit recurrence only: no cron expression or autonomous prompt field. */
export default function ReminderRecurrenceFields({ value, onChange, disabled = false, labelPrefix }: ReminderRecurrenceFieldsProps) {
  const changeType = (type: ReminderRecurrenceType) => {
    const unit = type === 'daily' ? 'days' : type === 'weekly' ? 'weeks'
      : type === 'none' || value.unit === 'weeks' ? 'minutes' : value.unit
    onChange({ ...value, type, unit })
  }

  return (
    <div className="reminder-recurrence-fields">
      <label>
        <span>Repeat</span>
        <select
          aria-label={`${labelPrefix} recurrence`}
          value={value.type}
          disabled={disabled}
          onChange={(event) => changeType(event.target.value as ReminderRecurrenceType)}
        >
          <option value="none">One shot</option>
          <option value="interval">Every interval</option>
          <option value="daily">Local daily</option>
          <option value="weekly">Local weekly</option>
        </select>
      </label>
      {value.type !== 'none' && (
        <>
          <div className="reminder-recurrence-fields__interval">
            <label>
              <span>Every</span>
              <input
                aria-label={`${labelPrefix} recurrence interval`}
                type="number"
                min={1}
                max={limitFor(value)}
                step={1}
                value={value.interval}
                disabled={disabled}
                onChange={(event) => onChange({ ...value, interval: Math.max(1, Number(event.target.value) || 1) })}
              />
            </label>
            {value.type === 'interval' ? (
              <label>
                <span>Unit</span>
                <select
                  aria-label={`${labelPrefix} interval unit`}
                  value={value.unit}
                  disabled={disabled}
                  onChange={(event) => onChange({ ...value, unit: event.target.value as ReminderRecurrenceInput['unit'] })}
                >
                  <option value="minutes">Minutes (elapsed)</option>
                  <option value="hours">Hours (elapsed)</option>
                  <option value="days">Days (elapsed)</option>
                </select>
              </label>
            ) : <span className="reminder-recurrence-fields__unit">{value.type === 'daily' ? 'local day(s)' : 'local week(s)'}</span>}
          </div>
          <label className="reminder-recurrence-fields__timezone">
            <span>Timezone</span>
            <input
              aria-label={`${labelPrefix} recurrence timezone`}
              value={value.timezone}
              maxLength={100}
              disabled={disabled}
              autoComplete="off"
              onChange={(event) => onChange({ ...value, timezone: event.target.value })}
            />
          </label>
          <small className="muted-copy">
            {value.type === 'interval'
              ? 'The due field uses this zone; later intervals are elapsed UTC time and keep their phase. Missed occurrences coalesce.'
              : 'The due field and later occurrences use this zone’s wall time. DST gaps shift forward; ambiguous times use the earlier instant.'}
          </small>
        </>
      )}
    </div>
  )
}
