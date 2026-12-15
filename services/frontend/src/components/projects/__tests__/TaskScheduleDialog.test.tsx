/**
 * @jest-environment jsdom
 *
 * A task's schedule dialog (flag task_schedules): the window and the time
 * limit each inherit the project's value or are the task's own, and the two
 * switches are independent. Inheriting shows the project's value; saving
 * sends both groups to PATCH /projects/{id}/tasks/{taskId}; an invalid own
 * window or time limit cannot be saved. The badge shows the state that
 * governs the task now.
 */
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen } from '@testing-library/react'

import { TaskScheduleBadge } from '../TaskScheduleBadge'
import { TaskScheduleDialog } from '../TaskScheduleDialog'

const mockUpdateTaskSchedule = jest.fn()
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    updateTaskSchedule: (...args: unknown[]) => mockUpdateTaskSchedule(...args),
  },
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

const INHERITING = {
  id: 'task-1',
  window_mode: null,
  window_start_at: null,
  window_end_at: null,
  time_limit_mode: null,
  time_limit_seconds: null,
} as const

const PROJECT = {
  window_start_at: '2030-03-01T08:00:00.000Z',
  window_end_at: '2030-03-01T10:00:00.000Z',
  annotation_time_limit_enabled: true,
  annotation_time_limit_seconds: 7200,
}

function renderDialog(task = INHERITING, overrides = {}) {
  const props = {
    open: true,
    onClose: jest.fn(),
    projectId: 'project-1',
    task,
    project: PROJECT,
    onSaved: jest.fn(),
    onError: jest.fn(),
    ...overrides,
  }
  render(<TaskScheduleDialog {...props} />)
  return props
}

const save = () => screen.getByTestId('task-schedule-save')

beforeEach(() => {
  mockUpdateTaskSchedule.mockReset()
})

describe('TaskScheduleDialog', () => {
  it('shows the project values while the task inherits them', () => {
    renderDialog()
    expect(
      screen.getByTestId('task-schedule-project-window'),
    ).toHaveTextContent('Im Projekt:')
    expect(screen.getByTestId('task-schedule-project-limit')).toHaveTextContent(
      'Im Projekt: 120 Minuten',
    )
    expect(screen.queryByTestId('access-window-fields')).not.toBeInTheDocument()
    expect(
      screen.queryByTestId('task-schedule-minutes'),
    ).not.toBeInTheDocument()
  })

  it('saves an own time limit and keeps the inherited window', async () => {
    mockUpdateTaskSchedule.mockResolvedValue({
      id: 'task-1',
      time_limit_mode: 'own',
    })
    const props = renderDialog()
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: '90' },
    })
    await act(async () => {
      fireEvent.click(save())
    })
    expect(mockUpdateTaskSchedule).toHaveBeenCalledWith('project-1', 'task-1', {
      window_mode: null,
      window_start_at: null,
      window_end_at: null,
      time_limit_mode: 'own',
      time_limit_seconds: 5400,
    })
    expect(props.onSaved).toHaveBeenCalledWith({
      id: 'task-1',
      time_limit_mode: 'own',
    })
    expect(props.onClose).toHaveBeenCalled()
  })

  it('saves an own window and an own limit without minutes as no limit', async () => {
    mockUpdateTaskSchedule.mockResolvedValue({ id: 'task-1' })
    renderDialog()
    fireEvent.change(screen.getByTestId('task-schedule-window-mode'), {
      target: { value: 'own' },
    })
    // Switching the own window on proposes two hours from now.
    fireEvent.click(screen.getByTestId('access-window-toggle'))
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    await act(async () => {
      fireEvent.click(save())
    })
    const [, , schedule] = mockUpdateTaskSchedule.mock.calls[0]
    expect(schedule.window_mode).toBe('own')
    expect(
      new Date(schedule.window_end_at).getTime() -
        new Date(schedule.window_start_at).getTime(),
    ).toBe(2 * 3600 * 1000)
    expect(schedule.time_limit_mode).toBe('own')
    expect(schedule.time_limit_seconds).toBeNull()
  })

  it('an own window switched off is saved as an own window without times', async () => {
    mockUpdateTaskSchedule.mockResolvedValue({ id: 'task-1' })
    renderDialog()
    fireEvent.change(screen.getByTestId('task-schedule-window-mode'), {
      target: { value: 'own' },
    })
    await act(async () => {
      fireEvent.click(save())
    })
    expect(mockUpdateTaskSchedule.mock.calls[0][2]).toMatchObject({
      window_mode: 'own',
      window_start_at: null,
      window_end_at: null,
    })
  })

  it('returns an own schedule to the project values', async () => {
    mockUpdateTaskSchedule.mockResolvedValue({ id: 'task-1' })
    renderDialog({
      id: 'task-1',
      window_mode: 'own',
      window_start_at: '2030-04-01T08:00:00.000Z',
      window_end_at: '2030-04-01T10:00:00.000Z',
      time_limit_mode: 'own',
      time_limit_seconds: 3600,
    } as any)
    expect(screen.getByTestId('task-schedule-minutes')).toHaveValue(60)
    fireEvent.change(screen.getByTestId('task-schedule-window-mode'), {
      target: { value: 'inherit' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'inherit' },
    })
    await act(async () => {
      fireEvent.click(save())
    })
    expect(mockUpdateTaskSchedule.mock.calls[0][2]).toEqual({
      window_mode: null,
      window_start_at: null,
      window_end_at: null,
      time_limit_mode: null,
      time_limit_seconds: null,
    })
  })

  it.each(['0', '-5', '1.5', '20000'])('refuses %s minutes', (minutes) => {
    renderDialog()
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: minutes },
    })
    expect(save()).toBeDisabled()
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

  it('refuses a window that closes before it opens', () => {
    renderDialog({
      ...INHERITING,
      window_mode: 'own',
      window_start_at: '2030-04-01T10:00:00.000Z',
      window_end_at: '2030-04-01T08:00:00.000Z',
    } as any)
    expect(save()).toBeDisabled()
  })

  it('keeps the dialog open and reports a failed save', async () => {
    const failure = new Error('boom')
    mockUpdateTaskSchedule.mockRejectedValue(failure)
    const props = renderDialog()
    await act(async () => {
      fireEvent.click(save())
    })
    expect(props.onError).toHaveBeenCalledWith(failure)
    expect(props.onClose).not.toHaveBeenCalled()
    expect(props.onSaved).not.toHaveBeenCalled()
  })
})

describe('TaskScheduleBadge', () => {
  const hour = 3600 * 1000
  const iso = (offset: number) => new Date(Date.now() + offset).toISOString()

  it.each([
    [iso(hour), iso(2 * hour), 'Öffnet'],
    [iso(-hour), iso(hour), 'Offen'],
    [iso(-2 * hour), iso(-hour), 'Beendet'],
    [null, null, 'Immer offen'],
  ])('shows the effective state (%s - %s)', (start, end, label) => {
    render(
      <TaskScheduleBadge
        task={{
          window_mode: null,
          time_limit_mode: null,
          effective_window_start_at: start,
          effective_window_end_at: end,
          effective_time_limit_seconds: null,
        }}
        data-testid="badge"
      />,
    )
    expect(screen.getByTestId('badge')).toHaveTextContent(label)
    expect(screen.queryByTestId('badge-own')).not.toBeInTheDocument()
    // Read-only without a handler.
    expect(screen.getByTestId('badge').tagName).toBe('SPAN')
  })

  it('marks an own schedule and opens the dialog for editors', () => {
    const onClick = jest.fn()
    render(
      <TaskScheduleBadge
        task={{
          window_mode: null,
          time_limit_mode: 'own',
          effective_window_start_at: null,
          effective_window_end_at: null,
          effective_time_limit_seconds: 1800,
        }}
        onClick={onClick}
        data-testid="badge"
      />,
    )
    expect(screen.getByTestId('badge-own')).toHaveTextContent(
      'Eigener Zeitplan',
    )
    expect(screen.getByTestId('badge').parentElement).toHaveAttribute(
      'title',
      expect.stringContaining('30 Minuten'),
    )
    fireEvent.click(screen.getByTestId('badge'))
    expect(onClick).toHaveBeenCalled()
  })
})
