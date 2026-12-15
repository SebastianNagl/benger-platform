/**
 * @jest-environment jsdom
 *
 * The task schedules under the project's access window in the settings
 * (flag task_schedules): every task by its title or "Aufgabe n", whether it
 * follows the project or has its own schedule, the window and time limit
 * that govern it (inherited ones from the project passed in, so a project
 * change shows at once), editing in place, paging, and the linked task
 * (#task-schedule-<id>) loaded, opened and scrolled to.
 */
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen } from '@testing-library/react'

import { TaskScheduleList } from '../TaskScheduleList'

const mockGetTasksPage = jest.fn()
const mockGetTask = jest.fn()
const mockUpdateTaskSchedule = jest.fn()
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    getTasksPage: (...args: unknown[]) => mockGetTasksPage(...args),
    getTask: (...args: unknown[]) => mockGetTask(...args),
    updateTaskSchedule: (...args: unknown[]) => mockUpdateTaskSchedule(...args),
  },
}))
const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))
jest.mock('@/lib/utils/logger', () => ({
  logger: { error: jest.fn(), warn: jest.fn() },
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

const PROJECT = {
  window_start_at: '2030-03-01T08:00:00.000Z',
  window_end_at: '2030-03-01T10:00:00.000Z',
  annotation_time_limit_enabled: true,
  annotation_time_limit_seconds: 7200,
}

const task = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  project_id: 'project-1',
  data: {},
  window_mode: null,
  window_start_at: null,
  window_end_at: null,
  time_limit_mode: null,
  time_limit_seconds: null,
  ...extra,
})

const page = (items: unknown[], total = items.length) => ({
  items,
  total,
  page: 1,
  page_size: 50,
  pages: 1,
})

async function renderList(props: Record<string, unknown> = {}) {
  let view: ReturnType<typeof render> | undefined
  await act(async () => {
    view = render(
      <TaskScheduleList projectId="project-1" project={PROJECT} {...props} />,
    )
  })
  return view!
}

beforeEach(() => {
  mockGetTasksPage.mockReset()
  mockGetTask.mockReset()
  mockUpdateTaskSchedule.mockReset()
  mockAddToast.mockReset()
  Element.prototype.scrollIntoView = jest.fn()
})

describe('TaskScheduleList', () => {
  it('lists every task by title or number with its source and schedule', async () => {
    mockGetTasksPage.mockResolvedValue(
      page([
        task('a', { inner_id: 1, title: 'Klausur Zivilrecht' }),
        task('b', {
          inner_id: 2,
          time_limit_mode: 'own',
          time_limit_seconds: 1800,
        }),
      ]),
    )
    await renderList()
    expect(mockGetTasksPage).toHaveBeenCalledWith('project-1', {
      page: 1,
      pageSize: 50,
      sortBy: 'created',
      sortOrder: 'asc',
    })
    const first = screen.getByTestId('task-schedule-item-a')
    expect(first).toHaveTextContent('Klausur Zivilrecht')
    expect(first).toHaveTextContent('Wie im Projekt')
    expect(first).toHaveTextContent('Bearbeitungszeit: 120 Minuten')
    expect(first).toHaveTextContent('2030')
    const second = screen.getByTestId('task-schedule-item-b')
    expect(second).toHaveTextContent('Aufgabe 2')
    expect(second).toHaveTextContent('Eigener Zeitplan')
    expect(second).toHaveTextContent('Bearbeitungszeit: 30 Minuten')
    // Collapsed: no form until a task is opened.
    expect(screen.queryByTestId('task-schedule-form')).not.toBeInTheDocument()
  })

  it('shows a project change for inheriting tasks without refetching', async () => {
    mockGetTasksPage.mockResolvedValue(page([task('a', { inner_id: 1 })]))
    const view = await renderList()
    expect(screen.getByTestId('task-schedule-item-a')).toHaveTextContent(
      '120 Minuten',
    )
    view.rerender(
      <TaskScheduleList
        projectId="project-1"
        project={{ ...PROJECT, annotation_time_limit_enabled: false }}
      />,
    )
    expect(screen.getByTestId('task-schedule-item-a')).toHaveTextContent(
      'keine Begrenzung',
    )
    expect(mockGetTasksPage).toHaveBeenCalledTimes(1)
  })

  it('saves an own schedule in place and shows it', async () => {
    mockGetTasksPage.mockResolvedValue(page([task('a', { inner_id: 1 })]))
    mockUpdateTaskSchedule.mockResolvedValue({
      id: 'a',
      time_limit_mode: 'own',
      time_limit_seconds: 2700,
    })
    await renderList()
    fireEvent.click(screen.getByTestId('task-schedule-item-a-toggle'))
    fireEvent.change(screen.getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(screen.getByTestId('task-schedule-minutes'), {
      target: { value: '45' },
    })
    await act(async () => {
      fireEvent.click(screen.getByTestId('task-schedule-save'))
    })
    expect(mockUpdateTaskSchedule).toHaveBeenCalledWith(
      'project-1',
      'a',
      expect.objectContaining({
        time_limit_mode: 'own',
        time_limit_seconds: 2700,
      }),
    )
    const item = screen.getByTestId('task-schedule-item-a')
    expect(item).toHaveTextContent('Eigener Zeitplan')
    expect(item).toHaveTextContent('Bearbeitungszeit: 45 Minuten')
    expect(mockAddToast).toHaveBeenCalledWith(
      'Der Zeitplan wurde gespeichert',
      'success',
    )
    expect(screen.getByTestId('task-schedule-save')).toBeDisabled()
  })

  it('reports a failed save with a toast', async () => {
    mockGetTasksPage.mockResolvedValue(page([task('a', { inner_id: 1 })]))
    mockUpdateTaskSchedule.mockRejectedValue(new Error('boom'))
    await renderList()
    fireEvent.click(screen.getByTestId('task-schedule-item-a-toggle'))
    fireEvent.change(screen.getByTestId('task-schedule-window-mode'), {
      target: { value: 'own' },
    })
    await act(async () => {
      fireEvent.click(screen.getByTestId('task-schedule-save'))
    })
    expect(mockAddToast).toHaveBeenCalledWith(
      'Der Zeitplan konnte nicht gespeichert werden',
      'error',
    )
    expect(screen.getByTestId('task-schedule-item-a')).toHaveTextContent(
      'Wie im Projekt',
    )
  })

  it('loads further pages on demand', async () => {
    mockGetTasksPage
      .mockResolvedValueOnce(page([task('a', { inner_id: 1 })], 2))
      .mockResolvedValueOnce(page([task('b', { inner_id: 2 })], 2))
    await renderList()
    const more = screen.getByTestId('task-schedule-load-more')
    expect(more).toHaveTextContent('1 von 2')
    await act(async () => {
      fireEvent.click(more)
    })
    expect(mockGetTasksPage).toHaveBeenLastCalledWith(
      'project-1',
      expect.objectContaining({ page: 2 }),
    )
    expect(screen.getByTestId('task-schedule-item-b')).toBeInTheDocument()
    expect(
      screen.queryByTestId('task-schedule-load-more'),
    ).not.toBeInTheDocument()
  })

  it('says when the project has no tasks', async () => {
    mockGetTasksPage.mockResolvedValue(page([]))
    await renderList()
    expect(
      screen.getByText('Das Projekt hat noch keine Aufgaben.'),
    ).toBeInTheDocument()
  })

  it('offers a retry when loading fails', async () => {
    mockGetTasksPage
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(page([task('a', { inner_id: 1 })]))
    await renderList()
    expect(
      screen.getByText('Die Aufgaben konnten nicht geladen werden.'),
    ).toBeInTheDocument()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Erneut versuchen' }))
    })
    expect(screen.getByTestId('task-schedule-item-a')).toBeInTheDocument()
  })

  it('opens and scrolls to the linked task', async () => {
    mockGetTasksPage.mockResolvedValue(
      page([task('a', { inner_id: 1 }), task('b', { inner_id: 2 })]),
    )
    await renderList({ focusTaskId: 'b' })
    expect(mockGetTask).not.toHaveBeenCalled()
    expect(screen.getByTestId('task-schedule-item-b')).toHaveAttribute(
      'data-open',
      'true',
    )
    expect(screen.getByTestId('task-schedule-item-a')).toHaveAttribute(
      'data-open',
      'false',
    )
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(1)
  })

  it('loads a linked task from a later page and shows it first', async () => {
    mockGetTasksPage.mockResolvedValue(page([task('a', { inner_id: 1 })], 80))
    mockGetTask.mockResolvedValue(task('z', { inner_id: 80 }))
    await renderList({ focusTaskId: 'z' })
    expect(mockGetTask).toHaveBeenCalledWith('z')
    const items = screen.getAllByTestId(/^task-schedule-item-[az]$/)
    expect(items.map((el) => el.dataset.testid)).toEqual([
      'task-schedule-item-z',
      'task-schedule-item-a',
    ])
    expect(screen.getByTestId('task-schedule-item-z')).toHaveAttribute(
      'data-open',
      'true',
    )
  })

  it('ignores a linked task of another project or one that fails to load', async () => {
    mockGetTasksPage.mockResolvedValue(page([task('a', { inner_id: 1 })]))
    mockGetTask.mockResolvedValueOnce({
      ...task('x'),
      project_id: 'other',
    })
    const view = await renderList({ focusTaskId: 'x' })
    expect(screen.queryByTestId('task-schedule-item-x')).not.toBeInTheDocument()
    view.unmount()
    mockGetTask.mockRejectedValueOnce(new Error('gone'))
    await renderList({ focusTaskId: 'y' })
    expect(screen.getByTestId('task-schedule-item-a')).toBeInTheDocument()
  })
})
