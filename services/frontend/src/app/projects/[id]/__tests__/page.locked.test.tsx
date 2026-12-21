/**
 * Project detail page of a project that has not opened to the viewer yet:
 * the API refuses it (403 `project_window_upcoming`, kept by the store as
 * `lockedProject`), and the page says when it opens instead of "not found"
 * or the project itself.
 *
 * @jest-environment jsdom
 */

import { useAuth } from '@/contexts/AuthContext'
import { useModels } from '@/hooks/useModels'
import { apiClient } from '@/lib/api/client'
import { useUIStore } from '@/stores'
import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'
import { useRouter } from 'next/navigation'

jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
  useParams: jest.fn(() => ({ id: 'later-project' })),
  useSearchParams: jest.fn(() => new URLSearchParams()),
  usePathname: jest.fn(() => '/projects/later-project'),
}))
jest.mock('@/contexts/AuthContext')
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)
jest.mock('@/hooks/useModels')
jest.mock('@/stores')
jest.mock('@/stores/projectStore')
jest.mock('@/lib/api/client', () => ({
  apiClient: {
    get: jest.fn(),
    put: jest.fn(),
    post: jest.fn(),
    evaluations: { getProjectEvaluationConfig: jest.fn() },
  },
}))
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))

// 10 January 2027, 09:00 in the test's own time zone.
const OPENS_AT = new Date(2027, 0, 10, 9, 0).toISOString()

let ProjectDetailPage: any
beforeAll(async () => {
  ProjectDetailPage = (await import('../page')).default
})

beforeEach(() => {
  jest.clearAllMocks()
  ;(useRouter as jest.Mock).mockReturnValue({
    push: jest.fn(),
    replace: jest.fn(),
    back: jest.fn(),
    prefetch: jest.fn(),
  })
  ;(useAuth as jest.Mock).mockReturnValue({
    user: { id: 'student', is_superadmin: false },
    currentOrganization: null,
  })
  ;(useUIStore as jest.Mock).mockReturnValue({
    isSidebarHidden: false,
    isHydrated: true,
  })
  ;(useModels as jest.Mock).mockReturnValue({
    models: [],
    loading: false,
    error: null,
    refetch: jest.fn(),
    hasApiKeys: true,
    apiKeyStatus: {},
  })
  ;(apiClient.get as jest.Mock).mockResolvedValue({})
})

function storeWith(lockedProject: { id: string; opensAt: string | null }) {
  ;(useProjectStore as jest.Mock).mockReturnValue({
    currentProject: null,
    loading: false,
    // The API refused the read.
    fetchProject: jest.fn().mockResolvedValue(null),
    updateProject: jest.fn(),
    deleteProject: jest.fn(),
    lockedProject,
  })
}

it('shows when the project opens instead of the project', async () => {
  storeWith({ id: 'later-project', opensAt: OPENS_AT })
  render(
    <ProjectDetailPage params={Promise.resolve({ id: 'later-project' })} />,
  )

  const card = await screen.findByTestId('project-locked')
  expect(card).toHaveTextContent('Not open yet')
  expect(card).toHaveTextContent('This project opens on 10 Jan 2027, 09:00.')
  expect(screen.queryByText('Project not found')).toBeNull()
})

it('says "not found" when the refusal was not about the opening', async () => {
  storeWith({ id: 'another-project', opensAt: OPENS_AT })
  render(
    <ProjectDetailPage params={Promise.resolve({ id: 'later-project' })} />,
  )

  expect(await screen.findByText('Project not found')).toBeInTheDocument()
  expect(screen.queryByTestId('project-locked')).toBeNull()
})
