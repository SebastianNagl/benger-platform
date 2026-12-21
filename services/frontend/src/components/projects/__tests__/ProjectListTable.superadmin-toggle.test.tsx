/**
 * Tests for the superadmin-only "Show all private projects" toggle on the
 * projects-list filter bar. The toggle defaults OFF (narrow view that hides
 * other users' private projects); flipping it on threads
 * include_all_private=true through to projectStore.fetchProjects and persists
 * the choice per user in localStorage, so it survives leaving the page. The
 * active-filter indicator and the request always come from the same restored
 * value: no request goes out with the default before it is restored.
 *
 * @jest-environment jsdom
 */

import { useProjectStore } from '@/stores/projectStore'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useRouter } from 'next/navigation'
import { ProjectListTable } from '../ProjectListTable'

jest.mock('next/navigation', () => ({
  useRouter: jest.fn(() => ({ push: jest.fn() })),
  useParams: jest.fn(() => ({})),
  useSearchParams: jest.fn(() => new URLSearchParams()),
  usePathname: jest.fn(() => '/'),
  notFound: jest.fn(),
  redirect: jest.fn(),
}))

jest.mock('@/stores/projectStore', () => ({
  useProjectStore: jest.fn(),
}))

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    bulkDeleteProjects: jest.fn(),
    bulkExportProjects: jest.fn(),
    bulkExportFullProjects: jest.fn(),
    bulkArchiveProjects: jest.fn(),
    bulkUnarchiveProjects: jest.fn(),
    importProject: jest.fn(),
  },
}))

jest.mock('@/hooks/useDialogs', () => ({
  useConfirm: () => jest.fn(),
}))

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

// AuthContext is overridden per test via the `mockUser` ref below.
const mockUser = {
  current: { id: 'user-1', is_superadmin: false } as {
    id: string
    is_superadmin: boolean
  },
}
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    user: mockUser.current,
    isAuthenticated: true,
    isLoading: false,
    login: jest.fn(),
    logout: jest.fn(),
  }),
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => {
      if (key === 'projects.list.showAllPrivate')
        return 'Show all private projects'
      return key
    },
    locale: 'en',
  }),
}))

// Pass-through FilterToolbar mock so the toggle slot renders; it exposes the
// active-filter indicator and the reset button.
jest.mock('@/components/shared/FilterToolbar', () => {
  const FilterToolbar = ({
    children,
    hasActiveFilters,
    onClearFilters,
  }: any) => (
    <div data-testid="filter-toolbar">
      <span data-testid="filter-indicator">
        {hasActiveFilters ? 'active' : 'inactive'}
      </span>
      <button data-testid="filter-reset" onClick={onClearFilters}>
        reset
      </button>
      {children}
    </div>
  )
  // eslint-disable-next-line react/display-name
  FilterToolbar.Field = ({ label, children }: any) => (
    <div data-testid={`filter-field-${String(label)}`}>{children}</div>
  )
  return { FilterToolbar }
})

// Minimal ToggleSwitch surrogate exposing role="switch" + label, so we can
// assert visibility, default state, and clicks without HeadlessUI plumbing.
jest.mock('@/components/shared/ToggleSwitch', () => ({
  ToggleSwitch: ({
    enabled,
    onChange,
  }: {
    enabled: boolean
    onChange: (next: boolean) => void
  }) => (
    <button
      role="switch"
      aria-checked={enabled}
      onClick={() => onChange(!enabled)}
      data-testid="superadmin-private-toggle"
    >
      {enabled ? 'on' : 'off'}
    </button>
  ),
}))

const STORAGE_KEY = 'project-list-filters:user-1'

describe('ProjectListTable — superadmin private-projects toggle', () => {
  const mockFetchProjects = jest.fn()

  const baseStore = {
    projects: [],
    loading: false,
    fetchProjects: mockFetchProjects,
    setSearchQuery: jest.fn(),
    searchQuery: '',
    currentPage: 1,
    pageSize: 25,
    totalProjects: 0,
    totalPages: 0,
    setCurrentPage: jest.fn(),
    setPageSize: jest.fn(),
  }

  const storeFilters = (filters: Record<string, unknown>) =>
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(filters))

  beforeEach(() => {
    jest.clearAllMocks()
    window.localStorage.clear()
    ;(useRouter as jest.Mock).mockReturnValue({ push: jest.fn() })
    ;(useProjectStore as unknown as jest.Mock).mockReturnValue(baseStore)
  })

  it('hides the toggle for non-superadmin users', () => {
    mockUser.current = { id: 'user-1', is_superadmin: false }
    render(<ProjectListTable />)

    expect(
      screen.queryByTestId('superadmin-private-toggle'),
    ).not.toBeInTheDocument()
  })

  it('shows the toggle for superadmins, defaulting to OFF (narrow view)', () => {
    mockUser.current = { id: 'user-1', is_superadmin: true }
    render(<ProjectListTable />)

    const toggle = screen.getByTestId('superadmin-private-toggle')
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('inactive')
  })

  it('restores the toggle and fetches only with the restored scope', () => {
    mockUser.current = { id: 'user-1', is_superadmin: true }
    storeFilters({ includeAllPrivate: true })

    render(<ProjectListTable />)

    expect(screen.getByTestId('superadmin-private-toggle')).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('active')
    // One request, already with the restored scope: no default-scope request
    // that could land last and show a list the toggle does not describe.
    expect(mockFetchProjects).toHaveBeenCalledTimes(1)
    expect(mockFetchProjects).toHaveBeenCalledWith(
      undefined,
      undefined,
      false,
      true,
      false,
      '',
      true,
    )
  })

  it('restores the filters of the signed-in user only', () => {
    mockUser.current = { id: 'user-2', is_superadmin: true }
    storeFilters({ includeAllPrivate: true })

    render(<ProjectListTable />)

    expect(screen.getByTestId('superadmin-private-toggle')).toHaveAttribute(
      'aria-checked',
      'false',
    )
    expect(mockFetchProjects).toHaveBeenCalledWith(
      undefined,
      undefined,
      false,
      false,
      false,
      '',
      true,
    )
  })

  it('applies the stored scope to the archived list but not to the deleted list', () => {
    mockUser.current = { id: 'user-1', is_superadmin: true }
    storeFilters({ includeAllPrivate: true })

    const { unmount } = render(<ProjectListTable showArchivedOnly />)
    expect(mockFetchProjects).toHaveBeenLastCalledWith(
      undefined,
      undefined,
      true,
      true,
      false,
      '',
      true,
    )
    unmount()
    mockFetchProjects.mockClear()

    render(<ProjectListTable showDeletedOnly />)
    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('inactive')
    expect(mockFetchProjects).toHaveBeenLastCalledWith(
      undefined,
      undefined,
      false,
      false,
      true,
      '',
      true,
    )
  })

  it('ignores a stored toggle for a user who is no longer superadmin', () => {
    mockUser.current = { id: 'user-1', is_superadmin: false }
    storeFilters({ includeAllPrivate: true })

    render(<ProjectListTable />)

    // No visible toggle, so it neither widens the list nor lights the dot.
    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('inactive')
    expect(mockFetchProjects).toHaveBeenCalledWith(
      undefined,
      undefined,
      false,
      false,
      false,
      '',
      true,
    )
  })

  it('flipping the toggle calls fetchProjects(includeAllPrivate=true) and persists it per user', async () => {
    mockUser.current = { id: 'user-1', is_superadmin: true }
    const user = userEvent.setup()
    render(<ProjectListTable />)

    expect(mockFetchProjects).toHaveBeenCalledWith(
      undefined,
      undefined,
      false,
      false,
      false,
      '',
      true,
    )
    mockFetchProjects.mockClear()

    await user.click(screen.getByTestId('superadmin-private-toggle'))

    await waitFor(() => {
      expect(mockFetchProjects).toHaveBeenCalledWith(
        undefined,
        undefined,
        false,
        true,
        false,
        '',
        true,
      )
    })
    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('active')
    expect(JSON.parse(window.localStorage.getItem(STORAGE_KEY)!)).toMatchObject(
      { includeAllPrivate: true },
    )
  })

  it('reset returns to the defaults and forgets the stored filters', async () => {
    mockUser.current = { id: 'user-1', is_superadmin: true }
    storeFilters({ includeAllPrivate: true, sortField: 'title' })
    const user = userEvent.setup()
    render(<ProjectListTable />)
    mockFetchProjects.mockClear()

    await user.click(screen.getByTestId('filter-reset'))

    expect(screen.getByTestId('superadmin-private-toggle')).toHaveAttribute(
      'aria-checked',
      'false',
    )
    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('inactive')
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull()
    expect(mockFetchProjects).toHaveBeenCalledWith(
      undefined,
      undefined,
      false,
      false,
      false,
      '',
      true,
    )
  })

  it('reset on the deleted list keeps the private scope it does not show', async () => {
    mockUser.current = { id: 'user-1', is_superadmin: true }
    storeFilters({ includeAllPrivate: true, sortField: 'title' })
    const user = userEvent.setup()
    render(<ProjectListTable showDeletedOnly />)

    await user.click(screen.getByTestId('filter-reset'))

    expect(screen.getByTestId('filter-indicator')).toHaveTextContent('inactive')
    expect(JSON.parse(window.localStorage.getItem(STORAGE_KEY)!)).toEqual({
      search: '',
      sortField: 'created_at',
      sortOrder: 'desc',
      includeAllPrivate: true,
    })
  })
})
