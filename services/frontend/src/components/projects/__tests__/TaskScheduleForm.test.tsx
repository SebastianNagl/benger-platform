/**
 * @jest-environment jsdom
 *
 * A task's schedule form (flag task_schedules), edited in place in the
 * project settings: the window and the time limit each inherit the
 * project's value or are the task's own, and the two switches are
 * independent. Inheriting shows the project's value; saving sends both
 * groups to PATCH /projects/{id}/tasks/{taskId}; only a changed, valid
 * schedule can be saved, and a change can be discarded. The read-only badge
 * shows what governs the task now and links editors to the settings.
 */
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen } from '@testing-library/react'

import { TaskScheduleBadge } from '../TaskScheduleBadge'
import { TaskScheduleForm } from '../TaskScheduleForm'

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

function renderForm(task = INHERITING, overrides = {}) {
  const props = {
    projectId: 'project-1',
    task,
    project: PROJECT,
    onSaved: jest.fn(),
    onError: jest.fn(),
    ...overrides,
  }
  const view = render(<TaskScheduleForm {...props} />)
  return { props, ...view }
}

const save = () => screen.getByTestId('task-schedule-save')

beforeEach(() => {
  mockUpdateTaskSchedule.mockReset()
})

describe('TaskScheduleForm', () => {
  it('shows the project values while the task inherits them', () => {
    renderForm()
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
    const { props } = renderForm()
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
  })

  it('saves an own window and an own limit without minutes as no limit', async () => {
    mockUpdateTaskSchedule.mockResolvedValue({ id: 'task-1' })
    renderForm()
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
    renderForm()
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
    renderForm({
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
    renderForm()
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
    renderForm({
      ...INHERITING,
      window_mode: 'own',
      window_start_at: '2030-04-01T10:00:00.000Z',
      window_end_at: '2030-04-01T08:00:00.000Z',
    } as any)
    expect(save()).toBeDisabled()
  })

  it('keeps the edit and reports a failed save', async () => {
    const failure = new Error('boom')
    mockUpdateTaskSchedule.mockRejectedValue(failure)
    const { props } = renderForm()
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: '45' },
    })
    await act(async () => {
      fireEvent.click(save())
    })
    expect(props.onError).toHaveBeenCalledWith(failure)
    expect(props.onSaved).not.toHaveBeenCalled()
    expect(screen.getByTestId('task-schedule-minutes')).toHaveValue(45)
    expect(save()).toBeEnabled()
  })

  it('offers saving and discarding only after a change', () => {
    renderForm()
    expect(save()).toBeDisabled()
    expect(screen.getByTestId('task-schedule-discard')).toBeDisabled()
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: '30' },
    })
    expect(save()).toBeEnabled()
    fireEvent.click(screen.getByTestId('task-schedule-discard'))
    expect(
      screen.queryByTestId('task-schedule-minutes'),
    ).not.toBeInTheDocument()
    expect(
      screen.getByTestId('task-schedule-project-limit'),
    ).toBeInTheDocument()
    expect(save()).toBeDisabled()
  })

  it('discarding puts an own window back to the stored times', () => {
    renderForm({
      ...INHERITING,
      window_mode: 'own',
      window_start_at: '2030-04-01T08:00:00.000Z',
      window_end_at: '2030-04-01T10:00:00.000Z',
    } as any)
    const opens = () =>
      document.getElementById(
        'task-schedule-task-1-window-opens',
      ) as HTMLInputElement
    const stored = opens().value
    // Switching the window off clears both times.
    fireEvent.click(screen.getByTestId('access-window-toggle'))
    expect(screen.getByTestId('access-window-toggle')).not.toBeChecked()
    fireEvent.click(screen.getByTestId('task-schedule-discard'))
    expect(screen.getByTestId('access-window-toggle')).toBeChecked()
    expect(opens().value).toBe(stored)
  })

  it('counts a saved schedule as unchanged', () => {
    const own = {
      ...INHERITING,
      time_limit_mode: 'own',
      time_limit_seconds: 1800,
    } as any
    const { rerender, props } = renderForm()
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: '30' },
    })
    expect(save()).toBeEnabled()
    // The parent merges the saved fields into the task.
    rerender(<TaskScheduleForm {...props} task={own} />)
    expect(save()).toBeDisabled()
  })

  it('keeps the ids of two forms on one page apart', () => {
    render(
      <>
        <TaskScheduleForm
          projectId="project-1"
          task={{ ...INHERITING, id: 'a' }}
          project={PROJECT}
          onSaved={jest.fn()}
        />
        <TaskScheduleForm
          projectId="project-1"
          task={{ ...INHERITING, id: 'b' }}
          project={PROJECT}
          onSaved={jest.fn()}
        />
      </>,
    )
    expect(
      document.getElementById('task-schedule-a-window-mode'),
    ).not.toBeNull()
    expect(
      document.getElementById('task-schedule-b-window-mode'),
    ).not.toBeNull()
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
    expect(screen.getByTestId('badge-source')).toHaveTextContent(
      'Wie im Projekt',
    )
    // Read-only: no button, and no link without editHref.
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('shows the effective times and marks an own schedule', () => {
    render(
      <TaskScheduleBadge
        task={{
          window_mode: null,
          time_limit_mode: 'own',
          effective_window_start_at: null,
          effective_window_end_at: null,
          effective_time_limit_seconds: 1800,
        }}
        data-testid="badge"
      />,
    )
    expect(screen.getByTestId('badge-source')).toHaveTextContent(
      'Eigener Zeitplan',
    )
    const times = screen.getByTestId('badge-times')
    expect(times).toHaveTextContent('Bearbeitungszeitraum: kein Zeitraum')
    expect(times).toHaveTextContent('Bearbeitungszeit: 30 Minuten')
  })

  it('links editors to the schedule in the project settings', () => {
    render(
      <TaskScheduleBadge
        task={{
          window_mode: 'own',
          time_limit_mode: null,
          effective_window_start_at: '2030-04-01T08:00:00.000Z',
          effective_window_end_at: '2030-04-01T10:00:00.000Z',
          effective_time_limit_seconds: null,
        }}
        editHref="/projects/p1#task-schedule-t1"
        data-testid="badge"
      />,
    )
    const link = screen.getByRole('link', {
      name: /In den Einstellungen bearbeiten/,
    })
    expect(link).toHaveAttribute('href', '/projects/p1#task-schedule-t1')
    expect(screen.getByTestId('badge-times')).toHaveTextContent('2030')
  })

  it('does not let the link open the task of its table row', () => {
    const openRow = jest.fn()
    render(
      <div onClick={openRow}>
        <TaskScheduleBadge
          task={{
            window_mode: null,
            time_limit_mode: null,
            effective_window_start_at: null,
            effective_window_end_at: null,
            effective_time_limit_seconds: null,
          }}
          editHref="/projects/p1#task-schedule-t1"
        />
      </div>,
    )
    fireEvent.click(screen.getByRole('link'))
    expect(openRow).not.toHaveBeenCalled()
  })
})
