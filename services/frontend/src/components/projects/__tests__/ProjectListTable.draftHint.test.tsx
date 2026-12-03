/**
 * The unfinished-drafts hint of the project list: shown above the active list,
 * not in the archived or deleted views.
 *
 * @jest-environment jsdom
 */

import { useProjectStore } from '@/stores/projectStore'
import { render, screen } from '@testing-library/react'
import { ProjectListTable } from '../ProjectListTable'

jest.mock('next/navigation', () => ({
  useRouter: jest.fn(() => ({ push: jest.fn() })),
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
    user: { id: 'u1', is_superadmin: false },
    isAuthenticated: true,
    isLoading: false,
  }),
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)
jest.mock('@/components/projects/wizard/WizardDraftHint', () => ({
  WizardDraftHint: () => <div data-testid="wizard-draft-hint" />,
}))

beforeEach(() => {
  ;(useProjectStore as unknown as jest.Mock).mockReturnValue({
    projects: [],
    loading: false,
    fetchProjects: jest.fn(),
    setSearchQuery: jest.fn(),
    searchQuery: '',
    currentPage: 1,
    pageSize: 25,
    totalProjects: 0,
    totalPages: 1,
    setCurrentPage: jest.fn(),
    setPageSize: jest.fn(),
  })
})

it('shows the drafts hint above the active list', () => {
  render(<ProjectListTable />)
  expect(screen.getByTestId('wizard-draft-hint')).toBeInTheDocument()
})

it.each([
  ['archived', { showArchivedOnly: true }],
  ['deleted', { showDeletedOnly: true }],
])('hides the drafts hint in the %s view', (_view, props) => {
  render(<ProjectListTable {...props} />)
  expect(screen.queryByTestId('wizard-draft-hint')).not.toBeInTheDocument()
})
