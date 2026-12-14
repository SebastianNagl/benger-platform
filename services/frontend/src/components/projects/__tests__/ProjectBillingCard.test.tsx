/**
 * @jest-environment jsdom
 *
 * ProjectBillingCard — the "Abrechnung" sidebar card on the project detail
 * page. Wording matrix over the linked org's api-key settings:
 *   - org linked + require_private_keys=false → org pays (names the org)
 *   - org linked + require_private_keys=true  → personal API key
 *   - settings request fails anyway            → depends-on-access (quiet)
 *   - viewer not in the org (share-link participant) → depends-on-access,
 *     no request (the settings would only answer 403)
 *   - no org linked                            → personal API key, no request
 * plus the `project-billing-extended` slot hosting the extended line.
 */
import '@testing-library/jest-dom'
import { render, screen, waitFor } from '@testing-library/react'

import { registerSlot } from '@/lib/extensions/slots'
import { ProjectBillingCard } from '../ProjectBillingCard'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, any>) =>
      vars && typeof vars === 'object'
        ? `${key}:${Object.values(vars).join(',')}`
        : key,
    locale: 'de',
  }),
}))

// The viewer: a member of org-1 unless a test says otherwise.
let mockAuth: { user: any; organizations: any[] }
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => mockAuth,
}))

const mockGetSettings = jest.fn()
jest.mock('@/lib/api/organizations', () => ({
  organizationsAPI: {
    getOrgApiKeySettings: (...a: any[]) => mockGetSettings(...a),
  },
}))

const orgProject = {
  id: 'p1',
  organizations: [{ id: 'org-1', name: 'Uni Testhausen' }],
}

beforeEach(() => {
  jest.clearAllMocks()
  registerSlot('project-billing-extended', null as any)
  mockAuth = {
    user: { id: 'u1', is_superadmin: false },
    organizations: [{ id: 'org-1', name: 'Uni Testhausen' }],
  }
})

describe('ProjectBillingCard', () => {
  it('says the org pays (naming it) when the org allows shared keys', async () => {
    mockGetSettings.mockResolvedValue({ require_private_keys: false })
    render(<ProjectBillingCard project={orgProject} />)
    expect(screen.getByText('project.billing.title')).toBeInTheDocument()
    expect(
      await screen.findByText('project.billing.orgPays:Uni Testhausen'),
    ).toBeInTheDocument()
    expect(mockGetSettings).toHaveBeenCalledWith('org-1')
  })

  it('says personal keys when the org requires private keys', async () => {
    mockGetSettings.mockResolvedValue({ require_private_keys: true })
    render(<ProjectBillingCard project={orgProject} />)
    expect(
      await screen.findByText('project.billing.personalKey'),
    ).toBeInTheDocument()
  })

  it("asks for the group's effective setting on a group-scoped project", async () => {
    mockGetSettings.mockResolvedValue({
      require_private_keys: false,
      group_require_private_keys: false,
      org_require_private_keys: true,
    })
    render(
      <ProjectBillingCard
        project={{
          id: 'p2',
          organizations: [
            { id: 'org-1', name: 'Uni Testhausen', group_id: 'g-ls' },
          ],
        }}
      />,
    )
    expect(
      await screen.findByText('project.billing.orgPays:Uni Testhausen'),
    ).toBeInTheDocument()
    expect(mockGetSettings).toHaveBeenCalledWith('org-1', 'g-ls')
  })

  it('falls back to depends-on-access when the settings request fails', async () => {
    mockGetSettings.mockRejectedValue(new Error('403'))
    render(<ProjectBillingCard project={orgProject} />)
    expect(
      await screen.findByText('project.billing.dependsOnAccess'),
    ).toBeInTheDocument()
  })

  it('asks nothing of a viewer outside the org (share-link participant)', async () => {
    mockAuth = {
      user: { id: 'student', is_superadmin: false },
      organizations: [{ id: 'org-other', name: 'Elsewhere' }],
    }
    render(<ProjectBillingCard project={orgProject} />)
    expect(
      await screen.findByText('project.billing.dependsOnAccess'),
    ).toBeInTheDocument()
    expect(mockGetSettings).not.toHaveBeenCalled()
  })

  it('a superadmin outside the org still gets the org answer', async () => {
    mockAuth = {
      user: { id: 'root', is_superadmin: true },
      organizations: [],
    }
    mockGetSettings.mockResolvedValue({ require_private_keys: false })
    render(<ProjectBillingCard project={orgProject} />)
    expect(
      await screen.findByText('project.billing.orgPays:Uni Testhausen'),
    ).toBeInTheDocument()
    expect(mockGetSettings).toHaveBeenCalledWith('org-1')
  })

  it('shows no line and sends nothing before the user is known', async () => {
    mockAuth = { user: null, organizations: [] }
    render(<ProjectBillingCard project={orgProject} />)
    expect(screen.getByTestId('project-billing-line')).toBeEmptyDOMElement()
    expect(mockGetSettings).not.toHaveBeenCalled()
  })

  it('says personal keys without any request when no org is linked', async () => {
    render(<ProjectBillingCard project={{ id: 'p2' }} />)
    expect(
      await screen.findByText('project.billing.personalKey'),
    ).toBeInTheDocument()
    expect(mockGetSettings).not.toHaveBeenCalled()
  })

  it('hands its line to the project-billing-extended slot instead of showing it', async () => {
    mockGetSettings.mockResolvedValue({ require_private_keys: true })
    const Extra = ({ project, fallback }: any) => (
      <div data-testid="billing-extra">
        {project.id}|{fallback}
      </div>
    )
    registerSlot('project-billing-extended', Extra)
    render(<ProjectBillingCard project={orgProject} />)
    await waitFor(() =>
      expect(screen.getByTestId('billing-extra')).toHaveTextContent(
        'p1|project.billing.personalKey',
      ),
    )
    // One line only: the slot decides, so the two can never contradict.
    expect(screen.getAllByText(/project\.billing\.personalKey/)).toHaveLength(1)
  })
})
