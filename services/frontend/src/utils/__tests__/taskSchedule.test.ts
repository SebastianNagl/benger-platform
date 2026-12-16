/**
 * The schedule helpers (flag task_schedules): window and limit text, the
 * project's limit as the backend applies it (300 s when switched on
 * without a number), the effective window and limit of a task from its own
 * switches and the project's current values, and the settings link.
 */
import {
  effectiveSchedule,
  formatTimeLimit,
  formatWindow,
  hasOwnSchedule,
  projectLimitSeconds,
  taskScheduleSettingsHref,
} from '../taskSchedule'

const t = (key: string, vars?: Record<string, unknown>) =>
  vars ? `${key}:${JSON.stringify(vars)}` : key

const START = '2030-03-01T08:00:00.000Z'
const END = '2030-03-01T10:00:00.000Z'

const INHERITING = {
  window_mode: null,
  window_start_at: null,
  window_end_at: null,
  time_limit_mode: null,
  time_limit_seconds: null,
} as const

describe('formatWindow', () => {
  it('names both bounds, one bound or none', () => {
    expect(formatWindow(START, END, t, 'de')).toContain(
      'tasks.schedule.windowRange',
    )
    expect(formatWindow(START, null, t, 'de')).toContain(
      'tasks.schedule.windowFrom',
    )
    expect(formatWindow(null, END, t, 'de')).toContain(
      'tasks.schedule.windowUntil',
    )
    expect(formatWindow(null, undefined, t, 'de')).toBeNull()
  })
})

describe('formatTimeLimit', () => {
  it('gives minutes or the no-limit text', () => {
    expect(formatTimeLimit(5400, t)).toBe('tasks.schedule.minutes:{"count":90}')
    expect(formatTimeLimit(null, t)).toBe('tasks.schedule.noTimeLimit')
    expect(formatTimeLimit(0, t)).toBe('tasks.schedule.noTimeLimit')
  })
})

describe('projectLimitSeconds', () => {
  it('is null while the limit is off and 300 s without a number', () => {
    expect(projectLimitSeconds({ annotation_time_limit_enabled: false })).toBe(
      null,
    )
    expect(
      projectLimitSeconds({
        annotation_time_limit_enabled: true,
        annotation_time_limit_seconds: null,
      }),
    ).toBe(300)
    expect(
      projectLimitSeconds({
        annotation_time_limit_enabled: true,
        annotation_time_limit_seconds: 1200,
      }),
    ).toBe(1200)
  })
})

describe('effectiveSchedule', () => {
  const project = {
    window_start_at: START,
    window_end_at: END,
    annotation_time_limit_enabled: true,
    annotation_time_limit_seconds: 3600,
  }

  it('takes the project values while the task inherits', () => {
    expect(effectiveSchedule(INHERITING, project)).toEqual({
      start: START,
      end: END,
      limitSeconds: 3600,
    })
    expect(effectiveSchedule(INHERITING, {})).toEqual({
      start: null,
      end: null,
      limitSeconds: null,
    })
  })

  it('takes the own values, an own window or limit without values being none', () => {
    expect(
      effectiveSchedule(
        { ...INHERITING, window_mode: 'own', time_limit_mode: 'own' },
        project,
      ),
    ).toEqual({ start: null, end: null, limitSeconds: null })
    expect(
      effectiveSchedule(
        {
          ...INHERITING,
          window_mode: 'own',
          window_start_at: END,
          time_limit_mode: 'own',
          time_limit_seconds: 600,
        },
        project,
      ),
    ).toEqual({ start: END, end: null, limitSeconds: 600 })
  })
})

describe('hasOwnSchedule', () => {
  it('is true when either switch is own', () => {
    expect(hasOwnSchedule(INHERITING)).toBe(false)
    expect(hasOwnSchedule({ window_mode: 'own', time_limit_mode: null })).toBe(
      true,
    )
    expect(hasOwnSchedule({ window_mode: null, time_limit_mode: 'own' })).toBe(
      true,
    )
  })
})

describe('taskScheduleSettingsHref', () => {
  it('points at the section or at one task in it', () => {
    expect(taskScheduleSettingsHref('p1')).toBe('/projects/p1#access-window')
    expect(taskScheduleSettingsHref('p1', 't1')).toBe(
      '/projects/p1#task-schedule-t1',
    )
  })
})
