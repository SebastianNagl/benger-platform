/**
 * @jest-environment jsdom
 *
 * The "check your inbox" page after a sign-up through an invite link names
 * what the account joins once the address is confirmed.
 */

import { render, screen, waitFor } from '@testing-library/react'
import VerifyEmailPage from '../page'

let mockParams = new URLSearchParams()
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => mockParams,
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    locale: 'de',
  }),
}))

jest.mock('@/components/layout', () => ({
  LanguageSwitcher: () => null,
  ThemeToggle: () => null,
}))

const mockLookup = jest.fn()
jest.mock('@/lib/api/inviteLinks', () => {
  const actual = jest.requireActual('@/lib/api/inviteLinks')
  return {
    ...actual,
    inviteLinksAPI: { lookup: (...a: unknown[]) => mockLookup(...a) },
  }
})

describe('VerifyEmailPage after a sign-up through an invite link', () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it('says which group the account joins on confirmation', async () => {
    mockParams = new URLSearchParams(
      'messageKey=registrationSuccess&email=n%40x.de&invite_link=tok-1',
    )
    mockLookup.mockResolvedValue({
      organization_name: 'Uni',
      group_name: 'Lehrstuhl A',
      role: 'ANNOTATOR',
      group_role: 'CONTRIBUTOR',
      expires_at: '2099-01-01T00:00:00Z',
    })
    render(<VerifyEmailPage />)
    expect(
      await screen.findByTestId('verify-email-invite-link-pending'),
    ).toHaveTextContent(
      'emailVerification.inviteLinkPending {"target":"joinLink.targetGroup {\\"group\\":\\"Lehrstuhl A\\",\\"organization\\":\\"Uni\\"}"}',
    )
    expect(mockLookup).toHaveBeenCalledWith('tok-1')
  })

  it('leaves the notice out when the link has ended', async () => {
    mockParams = new URLSearchParams(
      'messageKey=registrationSuccess&invite_link=tok-2',
    )
    mockLookup.mockRejectedValue(new Error('gone'))
    render(<VerifyEmailPage />)
    await waitFor(() => expect(mockLookup).toHaveBeenCalled())
    expect(screen.queryByTestId('verify-email-invite-link-pending')).toBeNull()
    expect(screen.getByText('emailVerification.checkInbox')).toBeInTheDocument()
  })

  it('asks nothing without an invite link', () => {
    mockParams = new URLSearchParams('messageKey=registrationSuccess')
    render(<VerifyEmailPage />)
    expect(mockLookup).not.toHaveBeenCalled()
  })
})
