/**
 * ProjectDataTab — dynamic data-column sync (regression).
 * @jest-environment jsdom
 *
 * The column-sync effect used to compare only the PRESENCE of data_/meta_
 * columns, so a task gaining a new `data` key while the tab was mounted
 * (edit-data modal, page change to rows with different keys) never produced
 * its column until a full remount. It now compares the SET of dynamic column
 * ids. This suite runs the REAL useColumnSettings hook and the REAL
 * nested-column extraction against a stateful useProjectData mock, so the
 * whole tasks → dataColumns → updateColumns → header pipeline is exercised.
 */

import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import { ProjectDataTab } from '../ProjectDataTab'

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
  }),
}))

jest.mock('@/contexts/ProgressContext', () => ({
  useProgress: () => ({
    startProgress: jest.fn(),
    updateProgress: jest.fn(),
    completeProgress: jest.fn(),
  }),
}))

jest.mock('@/stores/projectStore', () => ({
  useProjectStore: () => ({
    currentProject: { id: 'project-1', title: 'Exam', num_tasks: 1 },
    loading: false,
  }),
}))

jest.mock('@/hooks/usePermissions', () => ({
  usePermissions: () => ({
    getEffectiveProjectRole: () => 'ADMIN',
    canAccessProjectData: () => true,
  }),
}))

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn(), removeToast: jest.fn(), toasts: [] }),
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

const examTask = (data: Record<string, string>) => ({
  id: 'task-1',
  data,
  is_labeled: false,
  total_annotations: 0,
  total_generations: 0,
  created_at: '2026-08-01T00:00:00Z',
  assignments: [],
})

describe('ProjectDataTab — dynamic data columns', () => {
  beforeEach(() => {
    localStorage.clear()
    mockTasks = []
  })

  it('derives a column per task.data key on mount', () => {
    mockTasks = [
      examTask({ sachverhalt: 'Der A ...', musterloesung: 'A. Anspruch ...' }),
    ]
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByText('Sachverhalt')).toBeInTheDocument()
    expect(screen.getByText('Musterloesung')).toBeInTheDocument()
    expect(screen.queryByText('Korrekturhinweise')).not.toBeInTheDocument()
  })

  it('adds a column when a task gains a NEW data key while mounted', () => {
    mockTasks = [examTask({ sachverhalt: 'Der A ...' })]
    const { rerender } = render(<ProjectDataTab projectId="project-1" />)
    expect(screen.queryByText('Korrekturhinweise')).not.toBeInTheDocument()

    // Same page, task edited in place (or a page swap to rows with more
    // keys): the sync effect must pick up the changed id SET, not just the
    // presence of data columns.
    mockTasks = [
      examTask({
        sachverhalt: 'Der A ...',
        korrekturhinweise: 'Streng bewerten.',
      }),
    ]
    rerender(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByText('Korrekturhinweise')).toBeInTheDocument()
    // The pre-existing column survives the update.
    expect(screen.getByText('Sachverhalt')).toBeInTheDocument()
  })
})

describe('ProjectDataTab — grading sheets column', () => {
  beforeEach(() => {
    localStorage.clear()
    mockTasks = []
  })

  const sheet = (overrides: Record<string, any>) => ({
    id: 'sheet-a',
    title: 'Bogen',
    status: 'active',
    review_state: null,
    source: 'llm',
    generator_model_id: 'model-a',
    generator_model_name: 'Service - Model A',
    total_points: 100,
    ...overrides,
  })

  it('has no column while no task carries a sheet', () => {
    mockTasks = [{ ...examTask({ sachverhalt: 'S' }), rubrics: [] }]
    render(<ProjectDataTab projectId="project-1" />)

    expect(
      screen.queryByText('annotationTab.columns.rubrics'),
    ).not.toBeInTheDocument()
  })

  it('lists every sheet with role, model and check state, linking to the task', () => {
    mockTasks = [
      {
        ...examTask({ sachverhalt: 'S', bewertungsbogen: 'BOGEN A' }),
        project_id: 'project-1',
        rubrics: [
          sheet({ review_state: 'confirmed' }),
          sheet({
            id: 'sheet-b',
            status: 'candidate',
            generator_model_id: 'custom-1234',
            generator_model_name: null,
          }),
        ],
      },
    ]
    render(<ProjectDataTab projectId="project-1" />)

    expect(
      screen.getByText('annotationTab.columns.rubrics'),
    ).toBeInTheDocument()
    const active = screen.getByTestId('task-rubric-sheet-a')
    expect(active).toHaveAttribute('href', '/projects/project-1/tasks/task-1')
    expect(active).toHaveTextContent('rubricPanel.active')
    expect(active).toHaveTextContent('Service - Model A')
    expect(active).toHaveTextContent('annotationTab.rubrics.checked')
    // A model without a catalog name falls back to its id.
    const candidate = screen.getByTestId('task-rubric-sheet-b')
    expect(candidate).toHaveTextContent('rubricPanel.candidate')
    expect(candidate).toHaveTextContent('custom-1234')
    expect(candidate).toHaveTextContent('annotationTab.rubrics.unchecked')
  })

  it('labels the second active sheet apart from the active one', () => {
    mockTasks = [
      {
        ...examTask({ sachverhalt: 'S' }),
        project_id: 'project-1',
        rubrics: [
          sheet({}),
          sheet({ id: 'sheet-two', status: 'second_active' }),
        ],
      },
    ]
    render(<ProjectDataTab projectId="project-1" />)

    expect(screen.getByTestId('task-rubric-sheet-a')).toHaveTextContent(
      'rubricPanel.active',
    )
    const second = screen.getByTestId('task-rubric-sheet-two')
    expect(second).toHaveTextContent('rubricPanel.secondActive')
    expect(second).not.toHaveTextContent('rubricPanel.candidate')
  })

  it('adds the column when a page with sheets arrives', () => {
    mockTasks = [examTask({ sachverhalt: 'S' })]
    const { rerender } = render(<ProjectDataTab projectId="project-1" />)
    expect(
      screen.queryByText('annotationTab.columns.rubrics'),
    ).not.toBeInTheDocument()

    mockTasks = [{ ...examTask({ sachverhalt: 'S' }), rubrics: [sheet({})] }]
    rerender(<ProjectDataTab projectId="project-1" />)

    expect(
      screen.getByText('annotationTab.columns.rubrics'),
    ).toBeInTheDocument()
  })
})
