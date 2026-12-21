/**
 * A task page of a project that has not opened to the viewer yet (the
 * project read was refused with 403 `project_window_upcoming`, kept by the
 * store as `lockedProject`) says when the project opens instead of loading
 * forever, and does not report the refused task read as a failure.
 */

import { projectsAPI } from '@/lib/api/projects'
import { useProjectStore } from '@/stores/projectStore'
import { apiError } from '@/test-utils/examNotReady'
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'
import { useRouter } from 'next/navigation'
import TaskDetailPage from '../page'

jest.mock('next/navigation', () => ({ useRouter: jest.fn() }))
jest.mock('@/stores/projectStore', () => ({ useProjectStore: jest.fn() }))
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: { getTask: jest.fn() },
}))
jest.mock('@/components/auth/ProtectedRoute', () => ({
  ProtectedRoute: ({ children }: any) => <>{children}</>,
}))
const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)

// 10 January 2027, 09:00 in the test's own time zone.
const OPENS_AT = new Date(2027, 0, 10, 9, 0).toISOString()

beforeEach(() => {
  jest.clearAllMocks()
  ;(useRouter as jest.Mock).mockReturnValue({ push: jest.fn() })
  ;(projectsAPI.getTask as jest.Mock).mockRejectedValue(
    apiError(403, { code: 'project_window_upcoming' }),
  )
  ;(useProjectStore as unknown as jest.Mock).mockReturnValue({
    currentProject: null,
    // The API refused the project read.
    fetchProject: jest.fn().mockResolvedValue(null),
    lockedProject: { id: 'later-1', opensAt: OPENS_AT },
  })
})

it('shows when the project opens instead of a spinner', async () => {
  const params = Promise.resolve({ id: 'later-1', taskId: 'task-1' })
  render(<TaskDetailPage params={params} />)

  const card = await screen.findByTestId('project-locked')
  expect(card).toHaveTextContent('This project opens on 10 Jan 2027, 09:00.')
  expect(screen.queryByText('Loading task...')).toBeNull()
  // The card is the whole answer: no "could not load the task" toast.
  await new Promise((resolve) => setTimeout(resolve, 0))
  expect(mockAddToast).not.toHaveBeenCalled()
  expect(projectsAPI.getTask).not.toHaveBeenCalled()
})
