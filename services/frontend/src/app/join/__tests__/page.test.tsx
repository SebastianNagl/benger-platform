/**
 * @jest-environment jsdom
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import JoinInviteLinkPage from '../[token]/page'

const mockPush = jest.fn()
jest.mock('next/navigation', () => ({
  useParams: () => ({ token: 'tok-123' }),
  useRouter: () => ({ push: mockPush, replace: jest.fn() }),
}))

let mockAuthUser: { email: string } | null = null
const mockRefreshAuth = jest.fn()
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    user: mockAuthUser,
    isLoading: false,
    refreshAuth: mockRefreshAuth,
  }),
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    locale: 'de',
  }),
}))

const mockLookup = jest.fn()
const mockJoin = jest.fn()
jest.mock('@/lib/api/inviteLinks', () => {
  const actual = jest.requireActual('@/lib/api/inviteLinks')
  return {
    ...actual,
    inviteLinksAPI: {
      lookup: (...a: unknown[]) => mockLookup(...a),
      join: (...a: unknown[]) => mockJoin(...a),
    },
  }
})

function apiError(status: number, detail: unknown) {
  return Object.assign(new Error('x'), {
    response: { status, data: { detail } },
  })
}

const groupLink = {
  organization_name: 'Uni Beispiel',
  group_name: 'Lehrstuhl A',
  role: 'ANNOTATOR',
  group_role: 'CONTRIBUTOR',
  expires_at: '2099-01-31T22:59:59Z',
}

describe('Join invite link page', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockAuthUser = null
  })

  it('shows what the link joins and offers sign-up or sign-in when signed out', async () => {
    mockLookup.mockResolvedValue(groupLink)
    render(<JoinInviteLinkPage />)
    expect(await screen.findByTestId('join-link-target')).toHaveTextContent(
      'joinLink.targetGroup {"group":"Lehrstuhl A","organization":"Uni Beispiel"}',
    )
    expect(mockLookup).toHaveBeenCalledWith('tok-123')
    expect(
      screen.getByText('admin.organizations.roleContributor'),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('join-link-register'))
    expect(mockPush).toHaveBeenCalledWith('/register?invite_link=tok-123')
    fireEvent.click(screen.getByTestId('join-link-login'))
    // The login page returns to ?next=, so the person comes back here.
    expect(mockPush).toHaveBeenCalledWith('/login?next=%2Fjoin%2Ftok-123')
  })

  it('shows the expiry date of a link that has one', async () => {
    mockLookup.mockResolvedValue(groupLink)
    render(<JoinInviteLinkPage />)
    const validity = await screen.findByTestId('join-link-validity')
    expect(validity).toHaveTextContent('2099')
    expect(screen.getByText('joinLink.validUntil')).toBeInTheDocument()
  })

  it('says a link without an expiry date has none', async () => {
    mockLookup.mockResolvedValue({ ...groupLink, expires_at: null })
    render(<JoinInviteLinkPage />)
    expect(await screen.findByTestId('join-link-validity')).toHaveTextContent(
      'joinLink.noExpiry',
    )
    expect(screen.getByText('joinLink.validity')).toBeInTheDocument()
    expect(screen.queryByText('joinLink.validUntil')).toBeNull()
    expect(screen.queryByText(/1970/)).toBeNull()
  })

  it('joins with the signed-in account', async () => {
    mockAuthUser = { email: 'a@example.com' }
    mockLookup.mockResolvedValue({
      ...groupLink,
      group_name: null,
      group_role: null,
    })
    mockJoin.mockResolvedValue({
      status: 'joined',
      organization_id: 'o',
      group_id: null,
    })
    render(<JoinInviteLinkPage />)
    fireEvent.click(await screen.findByTestId('join-link-join'))
    await waitFor(() => expect(mockJoin).toHaveBeenCalledWith('tok-123'))
    expect(await screen.findByTestId('join-link-done')).toHaveTextContent(
      'joinLink.joinedTitle {"target":"Uni Beispiel"}',
    )
    expect(mockRefreshAuth).toHaveBeenCalled()
  })

  it('tells an existing member that nothing changes', async () => {
    mockAuthUser = { email: 'a@example.com' }
    mockLookup.mockResolvedValue(groupLink)
    mockJoin.mockResolvedValue({
      status: 'already_member',
      organization_id: 'o',
      group_id: 'g',
    })
    render(<JoinInviteLinkPage />)
    fireEvent.click(await screen.findByTestId('join-link-join'))
    expect(await screen.findByTestId('join-link-done')).toHaveTextContent(
      'joinLink.alreadyMemberText',
    )
  })

  it.each(['expired', 'revoked', 'used_up', 'invalid'])(
    'explains a %s link',
    async (reason) => {
      mockLookup.mockRejectedValue(
        apiError(404, { code: 'invite_link_unavailable', reason }),
      )
      render(<JoinInviteLinkPage />)
      expect(
        await screen.findByTestId(`join-link-reason-${reason}`),
      ).toHaveTextContent(`joinLink.unavailable.${reason}.text`)
      expect(screen.queryByTestId('join-link-join')).toBeNull()
    },
  )

  it('switches to the explanation when the link ends before joining', async () => {
    mockAuthUser = { email: 'a@example.com' }
    mockLookup.mockResolvedValue(groupLink)
    mockJoin.mockRejectedValue(
      apiError(404, { code: 'invite_link_unavailable', reason: 'used_up' }),
    )
    render(<JoinInviteLinkPage />)
    fireEvent.click(await screen.findByTestId('join-link-join'))
    expect(
      await screen.findByTestId('join-link-reason-used_up'),
    ).toBeInTheDocument()
  })

  it('explains a removed membership', async () => {
    mockAuthUser = { email: 'a@example.com' }
    mockLookup.mockResolvedValue(groupLink)
    mockJoin.mockRejectedValue(apiError(403, { code: 'membership_removed' }))
    render(<JoinInviteLinkPage />)
    fireEvent.click(await screen.findByTestId('join-link-join'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'joinLink.membershipRemoved',
    )
  })

  it('sits in the frame of the login and register pages', async () => {
    mockLookup.mockResolvedValue(groupLink)
    render(<JoinInviteLinkPage />)
    await screen.findByTestId('join-link-page')
    expect(screen.getByTestId('auth-brand')).toBeInTheDocument()
    expect(screen.getByTestId('auth-ui-controls')).toBeInTheDocument()
    expect(screen.getByTestId('join-link-area')).toContainElement(
      screen.getByTestId('join-link-page'),
    )
  })

  it('shows the organization role a group link also grants', async () => {
    mockLookup.mockResolvedValue(groupLink)
    render(<JoinInviteLinkPage />)
    expect(await screen.findByTestId('join-link-group-role')).toHaveTextContent(
      'admin.organizations.roleContributor',
    )
    expect(screen.getByTestId('join-link-org-role')).toHaveTextContent(
      'admin.organizations.roleAnnotator',
    )
    expect(screen.getByText('joinLink.orgRole')).toBeInTheDocument()
  })

  it('shows only the organization role of an organization link', async () => {
    mockLookup.mockResolvedValue({
      ...groupLink,
      group_name: null,
      group_role: null,
    })
    render(<JoinInviteLinkPage />)
    expect(await screen.findByTestId('join-link-org-role')).toHaveTextContent(
      'admin.organizations.roleAnnotator',
    )
    expect(screen.queryByTestId('join-link-group-role')).toBeNull()
  })

  it('says how long to wait after too many attempts', async () => {
    mockAuthUser = { email: 'a@example.com' }
    mockLookup.mockResolvedValue(groupLink)
    mockJoin.mockRejectedValue(
      apiError(429, { code: 'rate_limited', retry_after: 2935 }),
    )
    render(<JoinInviteLinkPage />)
    fireEvent.click(await screen.findByTestId('join-link-join'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'auth.rateLimited {"minutes":49}',
    )
  })

  it('says "later" when the refusal names no wait', async () => {
    mockAuthUser = { email: 'a@example.com' }
    mockLookup.mockResolvedValue(groupLink)
    mockJoin.mockRejectedValue(apiError(429, { code: 'rate_limited' }))
    render(<JoinInviteLinkPage />)
    fireEvent.click(await screen.findByTestId('join-link-join'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'joinLink.rateLimited',
    )
  })

  it('says how long to wait when the lookup itself is limited', async () => {
    mockLookup.mockRejectedValue(
      apiError(429, { code: 'rate_limited', retry_after: 90 }),
    )
    render(<JoinInviteLinkPage />)
    expect(
      await screen.findByTestId('join-link-reason-error'),
    ).toHaveTextContent('auth.rateLimited {"minutes":2}')
  })

  it('reports a lookup that failed for another reason', async () => {
    mockLookup.mockRejectedValue(apiError(500, {}))
    render(<JoinInviteLinkPage />)
    expect(
      await screen.findByTestId('join-link-reason-error'),
    ).toHaveTextContent('joinLink.loadFailedText')
  })
})
