/**
 * ProjectDataTab — the Zeitplan column (flag task_schedules, core 2.129).
 * @jest-environment jsdom
 *
 * With the flag on, every task row shows the window state that governs it
 * (its own window or the project's). Project editors open the task's
 * schedule from the badge; the saved schedule replaces the row's in place.
 * Others see the badge read-only. With the flag off the column is absent.
 * Real table, real column settings, real dialog.
 */

import '@testing-library/jest-dom'
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { ProjectDataTab } from '../ProjectDataTab'

const mockUpdateTaskInPlace = jest.fn()
const mockUpdateTaskTitle = jest.fn()
const mockUpdateTaskSchedule = jest.fn()
let mockFlagOn = true
jest.mock('@/lib/featureFlags', () => ({
  useFeatureFlag: () => mockFlagOn,
  useFeatureFlagStatus: () => (mockFlagOn ? 'on' : 'off'),
}))

// Data-fetching hook → stateful mock: tests swap `mockTasks` and rerender.
let mockTasks: any[] = []
jest.mock('../data/useProjectData', () => ({
  useProjectData: () => ({
    updatePreference: jest.fn(),
    tasks: mockTasks,
    filteredTasks: mockTasks,
    isLoading: false,
    searchQuery: '',
    setSearchQuery: jest.fn(),
    showSearch: false,
    setShowSearch: jest.fn(),
    debouncedSearch: '',
    sortBy: 'id',
    setSortBy: jest.fn(),
    sortOrder: 'desc',
    setSortOrder: jest.fn(),
    serverSortBy: 'id',
    filterStatus: 'all',
    setFilterStatus: jest.fn(),
    filterDateRange: { start: '', end: '' },
    setFilterDateRange: jest.fn(),
    setFilterAnnotator: jest.fn(),
    metadataFilters: {},
    setMetadataFilters: jest.fn(),
    currentPage: 1,
    setCurrentPage: jest.fn(),
    totalTasks: mockTasks.length,
    totalPages: 1,
    reloadCurrentPage: jest.fn(),
    updateTaskInPlace: mockUpdateTaskInPlace,
  }),
}))

jest.mock('@/contexts/ProgressContext', () => ({
  useProgress: () => ({
    startProgress: jest.fn(),
    updateProgress: jest.fn(),
    completeProgress: jest.fn(),
  }),
}))

let mockCurrentProject: Record<string, any> = {}
jest.mock('@/stores/projectStore', () => ({
  useProjectStore: () => ({
    currentProject: mockCurrentProject,
    loading: false,
  }),
}))

jest.mock('@/hooks/usePermissions', () => ({
  usePermissions: () => ({
    getEffectiveProjectRole: () => 'ADMIN',
    canAccessProjectData: () => true,
  }),
}))

const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({
    addToast: mockAddToast,
    removeToast: jest.fn(),
    toasts: [],
  }),
}))

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    getTasksPage: jest.fn(() =>
      Promise.resolve({
        items: [],
        total: 0,
        page: 1,
        page_size: 50,
        pages: 0,
      }),
    ),
    getTaskIds: jest.fn(() =>
      Promise.resolve({ ids: [], total: 0, truncated: false }),
    ),
    getMembers: jest.fn(() => Promise.resolve([])),
    updateTaskTitle: (...args: any[]) => mockUpdateTaskTitle(...args),
    updateTaskSchedule: (...args: any[]) => mockUpdateTaskSchedule(...args),
  },
}))

jest.mock('@/utils/taskTypeAdapter', () => ({
  labelStudioTaskToApi: jest.fn((task) => ({ id: task.id, data: task.data })),
}))

jest.mock('date-fns', () => ({
  formatDistanceToNow: jest.fn(() => '2 days ago'),
}))

// Heavy children → inert markers. The table itself stays REAL so the
// data-column headers render.
jest.mock('@/components/projects/AnnotatorBadges', () => ({
  AnnotatorBadges: () => <div data-testid="annotator-badges" />,
}))
jest.mock('@/components/projects/BulkActions', () => ({
  BulkActions: () => <div data-testid="bulk-actions" />,
}))
jest.mock('@/components/projects/ColumnSelector', () => ({
  ColumnSelector: () => <div data-testid="column-selector" />,
}))
jest.mock('@/components/projects/FilterDropdown', () => ({
  FilterDropdown: () => <div data-testid="filter-dropdown" />,
}))
jest.mock('@/components/projects/ImportDataModal', () => ({
  ImportDataModal: () => null,
}))
jest.mock('@/components/projects/TaskAssignmentModal', () => ({
  TaskAssignmentModal: () => null,
}))
jest.mock('@/components/tasks/TaskAnnotationComparisonModal', () => ({
  TaskAnnotationComparisonModal: () => null,
}))
jest.mock('@/components/tasks/TaskGenerationComparisonModal', () => ({
  TaskGenerationComparisonModal: () => null,
}))
jest.mock('../data/DataRecordModal', () => ({
  DataRecordModal: () => null,
}))
jest.mock('@/components/projects/TableCheckbox', () => ({
  TableCheckbox: (props: any) => (
    <input type="checkbox" readOnly checked={!!props.checked} />
  ),
}))
jest.mock('@/components/projects/UserAvatar', () => ({
  UserAvatar: ({ name }: any) => <div>{name}</div>,
}))
jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, ...rest }: any) => (
    <button
      onClick={onClick}
      disabled={disabled}
      data-testid={rest['data-testid']}
    >
      {children}
    </button>
  ),
}))
jest.mock('@/components/shared/Input', () => ({
  Input: (props: any) => <input {...props} />,
}))

const HOUR = 3600 * 1000
const iso = (offset: number) => new Date(Date.now() + offset).toISOString()

const task = (
  id: string,
  innerId: number,
  title: string | null,
  schedule: Record<string, any> = {},
) => ({
  id,
  inner_id: innerId,
  title,
  window_mode: null,
  window_start_at: null,
  window_end_at: null,
  time_limit_mode: null,
  time_limit_seconds: null,
  effective_window_start_at: null,
  effective_window_end_at: null,
  window_source: 'project',
  window_state: 'none',
  effective_time_limit_seconds: null,
  ...schedule,
  project_id: 'project-1',
  data: { sachverhalt: 'S' },
  is_labeled: false,
  total_annotations: 0,
  cancelled_annotations: 0,
  total_generations: 0,
  created_at: '2026-08-01T00:00:00Z',
  assignments: [],
})

describe('ProjectDataTab — Zeitplan column', () => {
  beforeEach(() => {
    localStorage.clear()
    jest.clearAllMocks()
    mockFlagOn = true
    mockTasks = [
      task('task-1', 1, 'Klausur 1', {
        window_mode: 'own',
        window_start_at: iso(HOUR),
        window_end_at: iso(3 * HOUR),
        effective_window_start_at: iso(HOUR),
        effective_window_end_at: iso(3 * HOUR),
        window_source: 'task',
        window_state: 'upcoming',
      }),
      task('task-2', 2, 'Klausur 2'),
    ]
    mockCurrentProject = {
      id: 'project-1',
      title: 'Klausurensammlung',
      can_edit: true,
      window_start_at: null,
      window_end_at: null,
      annotation_time_limit_enabled: false,
    }
  })

  it('shows the state that governs each task', () => {
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByText('tasks.schedule.column')).toBeInTheDocument()
    expect(screen.getByTestId('task-schedule-task-1')).toHaveTextContent(
      'tasks.schedule.stateUpcoming',
    )
    expect(screen.getByTestId('task-schedule-task-1-own')).toBeInTheDocument()
    expect(screen.getByTestId('task-schedule-task-2')).toHaveTextContent(
      'tasks.schedule.stateNone',
    )
    expect(screen.queryByTestId('task-schedule-task-2-own')).toBeNull()
  })

  it('lets an editor give a task its own time limit', async () => {
    const user = userEvent.setup()
    mockUpdateTaskSchedule.mockResolvedValue({
      id: 'task-2',
      time_limit_mode: 'own',
      time_limit_seconds: 5400,
      effective_time_limit_seconds: 5400,
    })
    render(<ProjectDataTab projectId="project-1" />)

    await user.click(screen.getByTestId('task-schedule-task-2'))
    const dialog = await screen.findByTestId('task-schedule-dialog')
    fireEvent.change(within(dialog).getByTestId('task-schedule-limit-mode'), {
      target: { value: 'own' },
    })
    fireEvent.change(within(dialog).getByTestId('task-schedule-minutes'), {
      target: { value: '90' },
    })
    await user.click(within(dialog).getByTestId('task-schedule-save'))

    await waitFor(() =>
      expect(mockUpdateTaskSchedule).toHaveBeenCalledWith(
        'project-1',
        'task-2',
        expect.objectContaining({
          window_mode: null,
          time_limit_mode: 'own',
          time_limit_seconds: 5400,
        }),
      ),
    )
    expect(mockUpdateTaskInPlace).toHaveBeenCalledWith(
      'task-2',
      expect.objectContaining({ effective_time_limit_seconds: 5400 }),
    )
    expect(mockAddToast).toHaveBeenCalledWith('tasks.schedule.saved', 'success')
  })

  it('reports a failed save', async () => {
    const user = userEvent.setup()
    mockUpdateTaskSchedule.mockRejectedValue(new Error('404'))
    render(<ProjectDataTab projectId="project-1" />)

    await user.click(screen.getByTestId('task-schedule-task-2'))
    const dialog = await screen.findByTestId('task-schedule-dialog')
    await user.click(within(dialog).getByTestId('task-schedule-save'))

    await waitFor(() =>
      expect(mockAddToast).toHaveBeenCalledWith(
        'tasks.schedule.saveFailed',
        'error',
      ),
    )
    expect(mockUpdateTaskInPlace).not.toHaveBeenCalled()
    expect(screen.getByTestId('task-schedule-dialog')).toBeInTheDocument()
  })

  it('is read-only for people who cannot edit the project', () => {
    mockCurrentProject = { ...mockCurrentProject, can_edit: false }
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByTestId('task-schedule-task-1').tagName).toBe('SPAN')
  })

  it('is absent while the flag is off', () => {
    mockFlagOn = false
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.queryByText('tasks.schedule.column')).toBeNull()
    expect(screen.queryByTestId('task-schedule-task-1')).toBeNull()
  })
})
