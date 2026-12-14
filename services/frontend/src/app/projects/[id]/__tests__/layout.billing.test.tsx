/**
 * @jest-environment jsdom
 *
 * The project layout scopes every model picker under a project to the
 * "billed to" options, which only staff may read: the endpoint answers 403
 * to a participant or attempted viewer. The layout asks for them only once
 * the page has loaded the project and it grants full access.
 */

import { resetBillingOptionsCache } from '@/hooks/useBillingOrganization'
import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import { render, screen, waitFor } from '@testing-library/react'

jest.mock('next/navigation', () => ({
  useParams: () => ({ id: 'p1' }),
}))

const mockGetBillingOptions = jest.fn()
jest.mock('@/lib/api', () => ({
  api: {
    getBillingOptions: (...args: unknown[]) => mockGetBillingOptions(...args),
  },
}))

jest.mock('@/components/projects/DeletedProjectBanner', () => ({
  DeletedProjectBanner: () => null,
}))

jest.mock('@/stores/projectStore')

import ProjectScopedLayout from '../layout'

function holdProject(project: Record<string, unknown> | null) {
  const state = { currentProject: project }
  ;(useProjectStore as unknown as jest.Mock).mockImplementation(
    (selector?: (s: typeof state) => unknown) =>
      selector ? selector(state) : state,
  )
}

const renderLayout = () =>
  render(
    <ProjectScopedLayout>
      <div data-testid="page" />
    </ProjectScopedLayout>,
  )

// Lets the effects run and any request start.
const settle = () => new Promise((r) => setTimeout(r, 0))

beforeEach(() => {
  resetBillingOptionsCache()
  mockGetBillingOptions.mockReset()
  mockGetBillingOptions.mockResolvedValue({
    options: [],
    default_organization_id: null,
  })
})

it('asks for the billing options once the project grants full access', async () => {
  holdProject({ id: 'p1', access_tier: 'full' })
  renderLayout()
  expect(screen.getByTestId('page')).toBeInTheDocument()
  await waitFor(() => expect(mockGetBillingOptions).toHaveBeenCalledWith('p1'))
})

it('a project response without a tier counts as full access', async () => {
  holdProject({ id: 'p1' })
  renderLayout()
  await waitFor(() => expect(mockGetBillingOptions).toHaveBeenCalledWith('p1'))
})

it.each(['participant', 'attempted'])(
  'sends nothing to a %s viewer',
  async (tier) => {
    holdProject({ id: 'p1', access_tier: tier })
    renderLayout()
    await settle()
    expect(screen.getByTestId('page')).toBeInTheDocument()
    expect(mockGetBillingOptions).not.toHaveBeenCalled()
  },
)

it('waits while the store holds no project or another one', async () => {
  holdProject(null)
  const { unmount } = renderLayout()
  await settle()
  expect(mockGetBillingOptions).not.toHaveBeenCalled()
  unmount()

  // The project opened before: its tier says nothing about this one.
  holdProject({ id: 'other', access_tier: 'full' })
  renderLayout()
  await settle()
  expect(mockGetBillingOptions).not.toHaveBeenCalled()
})
