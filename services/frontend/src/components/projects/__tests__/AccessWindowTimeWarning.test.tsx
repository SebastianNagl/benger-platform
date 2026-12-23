/**
 * @jest-environment jsdom
 *
 * The warning when an access window leaves too little room for the time
 * limit: the window closes before an attempt started at the opening can end
 * (with a strict timer it is still handed in at its end, without one a later
 * hand-in is accepted and marked late), or without a strict timer less than
 * 30 minutes remain for pauses. Only where the exam timer runs (the
 * TimerIntegration slot): the community edition shows nothing.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'

import { AccessWindowFields } from '../AccessWindowFields'
import {
  AccessWindowTimeWarning,
  PAUSE_MARGIN_SECONDS,
  accessWindowTimeProblem,
} from '../AccessWindowTimeWarning'
import { TaskScheduleForm } from '../TaskScheduleForm'

let mockTimer: unknown = () => null
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: (name: string) => (name === 'TimerIntegration' ? mockTimer : null),
}))
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: { updateTaskSchedule: jest.fn() },
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

const START = '2030-03-01T08:00:00.000Z'
const at = (minutes: number) =>
  new Date(Date.parse(START) + minutes * 60 * 1000).toISOString()
const HOURS_2 = 2 * 3600

beforeEach(() => {
  mockTimer = () => null
})

describe('accessWindowTimeProblem', () => {
  const problem = (endMinutes: number, strictTimer: boolean, limit = HOURS_2) =>
    accessWindowTimeProblem({
      windowStartAt: START,
      windowEndAt: at(endMinutes),
      timeLimitSeconds: limit,
      strictTimer,
    })

  it('is too short when the window closes before the limit ends', () => {
    expect(problem(119, true)).toEqual({ kind: 'too_short' })
    expect(problem(119, false)).toEqual({ kind: 'too_short' })
  })

  it('leaves a lenient timer too little room for pauses under 30 minutes', () => {
    expect(problem(120, false)).toEqual({ kind: 'tight', marginMinutes: 0 })
    expect(problem(149, false)).toEqual({ kind: 'tight', marginMinutes: 29 })
    expect(problem(150, false)).toBeNull()
    expect(PAUSE_MARGIN_SECONDS).toBe(1800)
  })

  it('a strict timer cannot pause, so any fitting window is fine', () => {
    expect(problem(120, true)).toBeNull()
    expect(problem(125, true)).toBeNull()
  })

  it('says nothing without both bounds, a limit or a valid window', () => {
    const base = {
      windowStartAt: START,
      windowEndAt: at(60),
      strictTimer: false,
    }
    expect(
      accessWindowTimeProblem({ ...base, timeLimitSeconds: null }),
    ).toBeNull()
    expect(
      accessWindowTimeProblem({
        ...base,
        windowStartAt: null,
        timeLimitSeconds: HOURS_2,
      }),
    ).toBeNull()
    expect(
      accessWindowTimeProblem({
        ...base,
        windowEndAt: null,
        timeLimitSeconds: HOURS_2,
      }),
    ).toBeNull()
    expect(
      accessWindowTimeProblem({
        ...base,
        windowEndAt: at(-10),
        timeLimitSeconds: HOURS_2,
      }),
    ).toBeNull()
  })
})

describe('AccessWindowTimeWarning', () => {
  const renderWarning = (endMinutes: number, strictTimer: boolean) =>
    render(
      <AccessWindowTimeWarning
        windowStartAt={START}
        windowEndAt={at(endMinutes)}
        timeLimitSeconds={HOURS_2}
        strictTimer={strictTimer}
      />,
    )
  const warning = () => screen.queryByTestId('access-window-time-warning')

  it('strict and too short: still handed in at the end', () => {
    renderWarning(90, true)
    expect(warning()).toHaveTextContent(
      'Das Zeitfenster ist kürzer als die Bearbeitungszeit',
    )
    expect(warning()).toHaveTextContent('automatisch abgegeben')
    expect(warning()).not.toHaveTextContent('verspätet')
  })

  it('lenient and too short: pauses, and a later hand-in is marked late', () => {
    renderWarning(90, false)
    expect(warning()).toHaveTextContent(
      'Das Zeitfenster ist kürzer als die Bearbeitungszeit',
    )
    expect(warning()).toHaveTextContent('Pausen verschieben')
    expect(warning()).toHaveTextContent('als verspätet markiert')
  })

  it('lenient with a tight margin: names the minutes left', () => {
    renderWarning(140, false)
    expect(warning()).toHaveTextContent('nur 20 Minuten')
    expect(warning()).toHaveTextContent('Pausen verschieben')
    expect(warning()).not.toHaveTextContent('kürzer als die Bearbeitungszeit')
  })

  it('nothing when the window has room', () => {
    renderWarning(180, false)
    expect(warning()).not.toBeInTheDocument()
  })

  it('nothing in the community edition (no exam timer)', () => {
    mockTimer = null
    renderWarning(90, true)
    expect(warning()).not.toBeInTheDocument()
  })
})

describe('in the window fields', () => {
  const value = { window_start_at: START, window_end_at: at(90) }

  it('warns under the fields when the host passes the limit', () => {
    render(
      <AccessWindowFields
        value={value}
        onChange={jest.fn()}
        timeLimitSeconds={HOURS_2}
        strictTimer
      />,
    )
    expect(screen.getByTestId('access-window-time-warning')).toBeInTheDocument()
  })

  it('stays quiet without a limit, or when the host warns itself', () => {
    const { rerender } = render(
      <AccessWindowFields
        value={value}
        onChange={jest.fn()}
        timeLimitSeconds={null}
      />,
    )
    expect(
      screen.queryByTestId('access-window-time-warning'),
    ).not.toBeInTheDocument()
    rerender(<AccessWindowFields value={value} onChange={jest.fn()} />)
    expect(
      screen.queryByTestId('access-window-time-warning'),
    ).not.toBeInTheDocument()
  })
})

describe('in a task schedule', () => {
  const PROJECT = {
    window_start_at: START,
    window_end_at: at(180),
    annotation_time_limit_enabled: true,
    annotation_time_limit_seconds: HOURS_2,
    strict_timer_enabled: false,
  }
  const task = (overrides = {}) => ({
    id: 'task-1',
    window_mode: null,
    window_start_at: null,
    window_end_at: null,
    time_limit_mode: null,
    time_limit_seconds: null,
    ...overrides,
  })
  const renderForm = (t: ReturnType<typeof task>, project = PROJECT) =>
    render(
      <TaskScheduleForm
        projectId="p"
        task={t as any}
        project={project}
        onSaved={jest.fn()}
      />,
    )
  const warning = () => screen.queryByTestId('access-window-time-warning')

  it('warns for an own window too short for the inherited limit', () => {
    renderForm(
      task({
        window_mode: 'own',
        window_start_at: START,
        window_end_at: at(60),
      }),
    )
    expect(warning()).toHaveTextContent('kürzer als die Bearbeitungszeit')
  })

  it('warns for an own limit too long for the inherited window', () => {
    renderForm(task({ time_limit_mode: 'own', time_limit_seconds: 4 * 3600 }))
    expect(warning()).toHaveTextContent('kürzer als die Bearbeitungszeit')
  })

  it('follows the minutes being typed', () => {
    renderForm(task({ time_limit_mode: 'own', time_limit_seconds: 60 * 60 }))
    expect(warning()).not.toBeInTheDocument()
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: '170' },
    })
    expect(warning()).toHaveTextContent('nur 10 Minuten')
  })

  it('a strict project timer only warns when the time does not fit', () => {
    renderForm(task({ time_limit_mode: 'own', time_limit_seconds: 170 * 60 }), {
      ...PROJECT,
      strict_timer_enabled: true,
    })
    expect(warning()).not.toBeInTheDocument()
  })

  it('leaves an all-inherited task to the project window above', () => {
    renderForm(task(), { ...PROJECT, window_end_at: at(60) })
    expect(warning()).not.toBeInTheDocument()
  })
})
