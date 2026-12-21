/**
 * My Tasks page — a task that has not opened yet (row `locked` from the API)
 * is listed greyed out with its opening time, does not open on click and
 * carries no result or row actions.
 *
 * @jest-environment jsdom
 */
import { useAuth } from '@/contexts/AuthContext'
import { registerSlot } from '@/lib/extensions/slots'
import { useProjectStore } from '@/stores/projectStore'
import { formatOpeningTime } from '@/utils/projectWindow'
import '@testing-library/jest-dom'
import { apiError } from '@/test-utils/examNotReady'
import { fireEvent, render, screen } from '@testing-library/react'
import MyTasksPage from '../page'

const mockGetMyTasks = jest.fn()
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    getMyTasks: (...args: unknown[]) => mockGetMyTasks(...args),
  },
}))

const mockPush = jest.fn()
jest.mock('next/navigation', () => ({
  useRouter: jest.fn(() => ({ push: mockPush, replace: jest.fn() })),
  useParams: jest.fn(() => ({ id: 'proj-1' })),
  useSearchParams: jest.fn(() => new URLSearchParams()),
  usePathname: jest.fn(() => '/'),
}))
jest.mock('@/contexts/AuthContext', () => ({ useAuth: jest.fn() }))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)
jest.mock('@/stores/projectStore', () => ({ useProjectStore: jest.fn() }))
const mockToast = { addToast: jest.fn() }
jest.mock('@/components/shared/Toast', () => ({ useToast: () => mockToast }))

const OPENS_AT = '2027-01-10T09:00:00Z'
const base = {
  is_labeled: false,
  has_evaluation: false,
  has_feedback: false,
  grade_summary: null,
  assignment: null,
}

describe('MyTasksPage — locked tasks', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    ;(useAuth as jest.Mock).mockReturnValue({ user: { id: 'u1' } })
    ;(useProjectStore as jest.Mock).mockReturnValue({
      currentProject: { id: 'proj-1', title: 'P' },
      fetchProject: jest.fn(),
      loading: false,
    })
    mockGetMyTasks.mockResolvedValue({
      tasks: [
        { ...base, id: 'open', inner_id: 1, locked: false, opens_at: null },
        { ...base, id: 'later', inner_id: 2, locked: true, opens_at: OPENS_AT },
      ],
      total: 2,
      page: 1,
      page_size: 20,
      pages: 1,
    })
  })
  afterEach(() => {
    registerSlot('MyTaskRowActions', null as any)
  })

  it('shows the locked task greyed out with when it opens', async () => {
    registerSlot('MyTaskRowActions', () => <span>actions</span>)
    render(<MyTasksPage />)

    const badge = await screen.findByTestId('my-task-locked-later')
    expect(badge).toHaveTextContent(
      `Opens ${formatOpeningTime(OPENS_AT, 'en')}`,
    )
    const [open, later] = screen.getAllByTestId('my-task-item')
    expect(later).toHaveClass('opacity-60')
    expect(later).toHaveAttribute('aria-disabled', 'true')
    expect(open).not.toHaveClass('opacity-60')
    expect(screen.queryByTestId('my-task-locked-open')).toBeNull()

    // Row actions only on the open task.
    expect(screen.getByTestId('my-task-row-actions-open')).toBeInTheDocument()
    expect(screen.queryByTestId('my-task-row-actions-later')).toBeNull()
  })

  it('does not open a locked task, an open one does', async () => {
    render(<MyTasksPage />)
    await screen.findByTestId('my-task-locked-later')
    const [open, later] = screen.getAllByTestId('my-task-item')

    fireEvent.click(later)
    expect(mockPush).not.toHaveBeenCalled()

    fireEvent.click(open)
    expect(mockPush).toHaveBeenCalledWith('/projects/proj-1/label')
  })

  it('shows when the project opens, without a load-failure toast', async () => {
    // The API refused the project read: it has not opened to the viewer.
    ;(useProjectStore as jest.Mock).mockReturnValue({
      currentProject: null,
      fetchProject: jest.fn().mockResolvedValue(null),
      lockedProject: { id: 'proj-1', opensAt: OPENS_AT },
    })
    mockGetMyTasks.mockRejectedValue(
      apiError(403, { code: 'project_window_upcoming' }),
    )
    render(<MyTasksPage />)

    expect(await screen.findByTestId('project-locked')).toHaveTextContent(
      formatOpeningTime(OPENS_AT, 'en'),
    )
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(mockToast.addToast).not.toHaveBeenCalled()
    expect(mockGetMyTasks).not.toHaveBeenCalled()
  })
})
