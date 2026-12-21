/**
 * Locked rows of the project list: a project, exam or deck that has not
 * opened to the viewer yet is listed greyed out with its opening time, has
 * no checkbox, does not open on click, and an info box explains it. The list
 * asks the API for these rows (include_locked).
 *
 * @jest-environment jsdom
 */

import { useProjectStore } from '@/stores/projectStore'
import { formatOpeningTime } from '@/utils/projectWindow'
import { fireEvent, render, screen } from '@testing-library/react'
import { ProjectListTable } from '../ProjectListTable'

const mockPush = jest.fn()
jest.mock('next/navigation', () => ({
  useRouter: jest.fn(() => ({ push: mockPush })),
  useParams: jest.fn(() => ({})),
  useSearchParams: jest.fn(() => new URLSearchParams()),
  usePathname: jest.fn(() => '/projects'),
  notFound: jest.fn(),
  redirect: jest.fn(),
}))
jest.mock('@/stores/projectStore', () => ({ useProjectStore: jest.fn() }))
jest.mock('@/lib/api/projects', () => ({ projectsAPI: {} }))
jest.mock('@/hooks/useDialogs', () => ({ useConfirm: () => jest.fn() }))
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn(), removeToast: jest.fn() }),
}))
jest.mock('@/contexts/ProgressContext', () => ({
  useProgress: () => ({
    startProgress: jest.fn(),
    updateProgress: jest.fn(),
    completeProgress: jest.fn(),
  }),
}))
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    // Creates projects, so the list has its selection column.
    user: { id: 'u1', is_superadmin: true },
    isAuthenticated: true,
    isLoading: false,
  }),
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)
jest.mock('@/components/projects/wizard/WizardDraftHint', () => ({
  WizardDraftHint: () => null,
}))

const OPENS_AT = '2027-01-10T09:00:00Z'

const openProject = {
  id: 'open-1',
  title: 'Open exam',
  description: 'Case facts',
  kind: 'exam',
  task_count: 3,
  annotation_count: 2,
  created_at: '2026-12-01T10:00:00Z',
  created_by: 'u2',
  can_edit: true,
  access_tier: 'full',
}
const lockedProject = {
  id: 'locked-1',
  title: 'Exam that opens later',
  kind: 'exam',
  created_at: '2026-12-02T10:00:00Z',
  created_by: '',
  can_edit: false,
  task_count: 0,
  annotation_count: 0,
  locked: true,
  opens_at: OPENS_AT,
}

const fetchProjects = jest.fn()

function mockStore(projects: unknown[]) {
  ;(useProjectStore as unknown as jest.Mock).mockReturnValue({
    projects,
    loading: false,
    fetchProjects,
    setSearchQuery: jest.fn(),
    searchQuery: '',
    currentPage: 1,
    pageSize: 25,
    totalProjects: projects.length,
    totalPages: 1,
    setCurrentPage: jest.fn(),
    setPageSize: jest.fn(),
  })
}

beforeEach(() => {
  mockPush.mockClear()
  fetchProjects.mockClear()
})

it('lists a locked project greyed out with its opening time', () => {
  mockStore([openProject, lockedProject])
  render(<ProjectListTable />)

  const row = screen.getByTestId('projects-table-row-locked-1')
  expect(row).toHaveClass('opacity-60')
  expect(row).toHaveAttribute('aria-disabled', 'true')
  expect(screen.getByTestId('project-locked-badge-locked-1')).toHaveTextContent(
    `Opens ${formatOpeningTime(OPENS_AT, 'en')}`,
  )
  expect(screen.getByTestId('projects-locked-hint')).toHaveTextContent(
    'Greyed-out entries are not open yet.',
  )

  // The open row is unchanged.
  const open = screen.getByTestId('projects-table-row-open-1')
  expect(open).not.toHaveClass('opacity-60')
  expect(open).not.toHaveAttribute('aria-disabled')
  expect(screen.queryByTestId('project-locked-badge-open-1')).toBeNull()
})

it('does not open a locked project on click, an open one does', () => {
  mockStore([openProject, lockedProject])
  render(<ProjectListTable />)

  fireEvent.click(screen.getByText('Exam that opens later'))
  expect(mockPush).not.toHaveBeenCalled()

  fireEvent.click(screen.getByText('Open exam'))
  expect(mockPush).toHaveBeenCalledWith('/projects/open-1')
})

it('has no checkbox on a locked row and select-all leaves it out', () => {
  mockStore([openProject, lockedProject])
  render(<ProjectListTable />)

  expect(screen.queryByTestId('projects-table-checkbox-locked-1')).toBeNull()
  expect(
    screen.getByTestId('projects-table-checkbox-open-1'),
  ).toBeInTheDocument()

  fireEvent.click(screen.getByTestId('projects-table-header-checkbox'))
  // Every selectable row is selected, so the header box is checked.
  expect(
    screen
      .getByTestId('projects-table-header-checkbox')
      .querySelector('input') ??
      screen.getByTestId('projects-table-header-checkbox'),
  ).toBeChecked()
})

it('shows no counts for a locked row', () => {
  mockStore([lockedProject])
  render(<ProjectListTable />)
  const cells = screen
    .getByTestId('projects-table-row-locked-1')
    .querySelectorAll('td')
  const text = Array.from(cells)
    .map((cell) => cell.textContent)
    .join('|')
  expect(text).not.toMatch(/\|0\|/)
  expect(text).not.toContain('%')
})

it('shows no info box without locked rows', () => {
  mockStore([openProject])
  render(<ProjectListTable />)
  expect(screen.queryByTestId('projects-locked-hint')).toBeNull()
})

it('asks the API for the locked rows', () => {
  mockStore([])
  render(<ProjectListTable />)
  expect(fetchProjects).toHaveBeenCalled()
  const args = fetchProjects.mock.calls[0]
  expect(args[6]).toBe(true)
})
