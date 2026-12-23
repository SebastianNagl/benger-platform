/**
 * ProjectDataTab — the Titel column (core 2.125).
 * @jest-environment jsdom
 *
 * Every task row shows its title, or "Aufgabe {n}" muted when it has none.
 * Project editors (can_edit) change it in the cell: the save goes through
 * projectsAPI.updateTaskTitle and the stored title replaces the row's in
 * place. Others see it read-only. Real table, real column settings.
 */

import '@testing-library/jest-dom'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { ProjectDataTab } from '../ProjectDataTab'

const mockUpdateTaskInPlace = jest.fn()
const mockUpdateTaskTitle = jest.fn()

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
  Button: ({ children, onClick }: any) => (
    <button onClick={onClick}>{children}</button>
  ),
}))
jest.mock('@/components/shared/Input', () => ({
  Input: (props: any) => <input {...props} />,
}))

const task = (id: string, innerId: number, title: string | null) => ({
  id,
  inner_id: innerId,
  title,
  project_id: 'project-1',
  data: { sachverhalt: 'S' },
  is_labeled: false,
  total_annotations: 0,
  cancelled_annotations: 0,
  total_generations: 0,
  created_at: '2026-08-01T00:00:00Z',
  assignments: [],
})

describe('ProjectDataTab — Titel column', () => {
  beforeEach(() => {
    localStorage.clear()
    jest.clearAllMocks()
    mockTasks = [
      task('task-1', 1, 'Klausur Sachenrecht'),
      task('task-2', 2, null),
    ]
    mockCurrentProject = {
      id: 'project-1',
      title: 'Exam',
      can_edit: true,
      can_administer: true,
    }
  })

  it('shows a sortable Titel column with the title or the numbered label', () => {
    render(<ProjectDataTab projectId="project-1" />)

    const header = screen.getByText('annotationTab.columns.title')
    expect(header.closest('th')).toHaveAttribute('role', 'button')
    expect(screen.getByTestId('task-title-task-1')).toHaveTextContent(
      'Klausur Sachenrecht',
    )
    expect(screen.getByTestId('task-title-task-2')).toHaveTextContent(
      'tasks.detail.taskLabel',
    )
  })

  it('lets an editor rename a task in the cell', async () => {
    const user = userEvent.setup()
    mockUpdateTaskTitle.mockResolvedValue({
      id: 'task-2',
      project_id: 'project-1',
      inner_id: 2,
      title: 'Klausur Schuldrecht',
      updated_at: null,
    })
    render(<ProjectDataTab projectId="project-1" />)

    const cell = screen.getByTestId('task-title-task-2')
    await user.click(
      within(cell).getByRole('button', { name: 'tasks.detail.titleEdit' }),
    )
    await user.type(
      within(cell).getByRole('textbox'),
      ' Klausur Schuldrecht {Enter}',
    )

    await waitFor(() =>
      expect(mockUpdateTaskTitle).toHaveBeenCalledWith(
        'project-1',
        'task-2',
        'Klausur Schuldrecht',
      ),
    )
    expect(mockUpdateTaskInPlace).toHaveBeenCalledWith('task-2', {
      title: 'Klausur Schuldrecht',
    })
    expect(mockAddToast).toHaveBeenCalledWith(
      'tasks.detail.titleSaved',
      'success',
    )
  })

  it('reports a failed save and keeps the field open', async () => {
    const user = userEvent.setup()
    mockUpdateTaskTitle.mockRejectedValue(new Error('422'))
    render(<ProjectDataTab projectId="project-1" />)

    const cell = screen.getByTestId('task-title-task-1')
    await user.click(
      within(cell).getByRole('button', { name: 'tasks.detail.titleEdit' }),
    )
    await user.type(within(cell).getByRole('textbox'), '!{Enter}')

    await waitFor(() =>
      expect(mockAddToast).toHaveBeenCalledWith(
        'tasks.detail.titleSaveFailed',
        'error',
      ),
    )
    expect(mockUpdateTaskInPlace).not.toHaveBeenCalled()
    expect(within(cell).getByRole('textbox')).toHaveValue(
      'Klausur Sachenrecht!',
    )
  })

  it('is read-only for people who cannot edit the project', () => {
    mockCurrentProject = {
      id: 'project-1',
      title: 'Exam',
      can_edit: false,
      can_administer: false,
    }
    render(<ProjectDataTab projectId="project-1" />)

    const cell = screen.getByTestId('task-title-task-1')
    expect(cell).toHaveTextContent('Klausur Sachenrecht')
    expect(within(cell).queryByRole('button')).not.toBeInTheDocument()
  })
})
