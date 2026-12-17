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
})
