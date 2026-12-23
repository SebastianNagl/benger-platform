/**
 * ProjectDataTab — the Zeitplan column (flag task_schedules, core 2.129).
 * @jest-environment jsdom
 *
 * With the flag on, every task row shows, read-only, the window state and
 * the window and time limit that govern it, and whether they are the
 * task's own or the project's. Schedules are edited in one place, the
 * project settings: project editors get a link there to the task's
 * schedule; others get none. With the flag off the column is absent.
 * Real table, real column settings.
 */

import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'

import { ProjectDataTab } from '../ProjectDataTab'

const mockUpdateTaskInPlace = jest.fn()
const mockUpdateTaskTitle = jest.fn()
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
  Button: ({ children, onClick, disabled, href, ...rest }: any) =>
    href ? (
      <a href={href} onClick={onClick} data-testid={rest['data-testid']}>
        {children}
      </a>
    ) : (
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
      can_administer: true,
      window_start_at: null,
      window_end_at: null,
      annotation_time_limit_enabled: false,
    }
  })

  it('shows the state, times and source that govern each task', () => {
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByText('tasks.schedule.column')).toBeInTheDocument()
    expect(screen.getByTestId('task-schedule-task-1')).toHaveTextContent(
      'tasks.schedule.stateUpcoming',
    )
    expect(screen.getByTestId('task-schedule-task-1-source')).toHaveTextContent(
      'tasks.schedule.ownBadge',
    )
    expect(screen.getByTestId('task-schedule-task-1-times')).toHaveTextContent(
      'tasks.schedule.windowRange',
    )
    expect(screen.getByTestId('task-schedule-task-2')).toHaveTextContent(
      'tasks.schedule.stateNone',
    )
    expect(screen.getByTestId('task-schedule-task-2-source')).toHaveTextContent(
      'tasks.schedule.projectBadge',
    )
    expect(screen.getByTestId('task-schedule-task-2-times')).toHaveTextContent(
      'tasks.schedule.noWindow',
    )
  })

  it('links editors to the task in the project settings instead of editing here', () => {
    render(<ProjectDataTab projectId="project-1" />)

    const link = screen.getByTestId('task-schedule-task-2-edit')
    expect(link).toHaveAttribute(
      'href',
      '/projects/project-1#task-schedule-task-2',
    )
    // No schedule editing on the data page.
    fireEvent.click(screen.getByTestId('task-schedule-task-2'))
    expect(screen.queryByTestId('task-schedule-form')).toBeNull()
    expect(screen.queryByTestId('task-schedule-save')).toBeNull()
  })

  it('shows no settings link to people who cannot edit the project', () => {
    mockCurrentProject = {
      ...mockCurrentProject,
      can_edit: false,
      can_administer: false,
    }
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByTestId('task-schedule-task-1')).toBeInTheDocument()
    expect(screen.queryByTestId('task-schedule-task-1-edit')).toBeNull()
  })

  it('is absent while the flag is off', () => {
    mockFlagOn = false
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.queryByText('tasks.schedule.column')).toBeNull()
    expect(screen.queryByTestId('task-schedule-task-1')).toBeNull()
  })
})
