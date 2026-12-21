// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it } from 'vitest'
import { defaultReminderRecurrence } from '../reminderUtils'
import type { ReminderRecurrenceInput } from '../types'
import ReminderRecurrenceFields from './ReminderRecurrenceFields'

afterEach(cleanup)

function Harness() {
  const [value, setValue] = useState<ReminderRecurrenceInput>(() => defaultReminderRecurrence())
  return <><ReminderRecurrenceFields value={value} onChange={setValue} labelPrefix="Test" /><output data-testid="rule">{JSON.stringify(value)}</output></>
}

describe('ReminderRecurrenceFields', () => {
  it('edits an explicit elapsed interval and its IANA timezone', () => {
    render(<Harness />)
    fireEvent.change(screen.getByLabelText('Test recurrence'), { target: { value: 'interval' } })
    fireEvent.change(screen.getByLabelText('Test recurrence interval'), { target: { value: '5' } })
    fireEvent.change(screen.getByLabelText('Test interval unit'), { target: { value: 'hours' } })
    fireEvent.change(screen.getByLabelText('Test recurrence timezone'), { target: { value: 'America/Chicago' } })
    expect(JSON.parse(screen.getByTestId('rule').textContent || '{}')).toEqual({
      type: 'interval', interval: 5, unit: 'hours', timezone: 'America/Chicago',
    })
    expect(screen.getByText(/elapsed UTC time and keep their phase/)).toBeInTheDocument()
    expect(screen.queryByLabelText(/cron/i)).not.toBeInTheDocument()
  })

  it('uses calendar units and explains the DST policy for local rules', () => {
    render(<Harness />)
    fireEvent.change(screen.getByLabelText('Test recurrence'), { target: { value: 'daily' } })
    expect(screen.getByText('local day(s)')).toBeInTheDocument()
    expect(screen.getByText(/DST gaps shift forward/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Test recurrence'), { target: { value: 'weekly' } })
    expect(screen.getByText('local week(s)')).toBeInTheDocument()
    expect(JSON.parse(screen.getByTestId('rule').textContent || '{}').unit).toBe('weeks')
    fireEvent.change(screen.getByLabelText('Test recurrence'), { target: { value: 'none' } })
    expect(screen.queryByLabelText('Test recurrence interval')).not.toBeInTheDocument()
  })
})
