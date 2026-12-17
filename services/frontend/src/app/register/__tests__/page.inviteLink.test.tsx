/**
 * @jest-environment jsdom
 *
 * Sign-up through an invite link (/register?invite_link=<token>): the page
 * says what the account will join, sends the token with the sign-up, and
 * sends someone whose address already has an account to sign in and join
 * with that account instead of creating a second one.
 */
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { hasSlot, useSlot } from '@/lib/extensions/slots'
import '@/test-utils/locationMock'
import '@testing-library/jest-dom'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useRouter } from 'next/navigation'

jest.mock('@/contexts/AuthContext')
jest.mock('@/contexts/I18nContext')
jest.mock('next/navigation', () => ({ useRouter: jest.fn() }))
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: jest.fn(),
  hasSlot: jest.fn(),
}))
jest.mock('@/components/layout', () => ({
  LanguageSwitcher: () => <div />,
  ThemeToggle: () => <div />,
}))
jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, ...props }: any) => (
    <button {...props}>{children}</button>
  ),
}))

const mockLookup = jest.fn()
jest.mock('@/lib/api/inviteLinks', () => {
  const actual = jest.requireActual('@/lib/api/inviteLinks')
  return {
    ...actual,
    inviteLinksAPI: { lookup: (...a: unknown[]) => mockLookup(...a) },
  }
})

import RegisterPage from '../page'

describe('RegisterPage - invite link sign-up', () => {
  const mockSignup = jest.fn()
  const t = jest.fn((key: string, params?: Record<string, unknown>) => {
    if (params?.current) return `Step ${params.current} of ${params.total}`
    return params ? `${key} ${JSON.stringify(params)}` : key
  })

  beforeEach(() => {
    jest.clearAllMocks()
    window.history.pushState(
      {},
      '',
      'http://localhost/register?invite_link=tok-9',
    )
    ;(useAuth as jest.Mock).mockReturnValue({
      user: null,
      signup: mockSignup,
      isLoading: false,
    })
    ;(useI18n as jest.Mock).mockReturnValue({ t, currentLanguage: 'de' })
    ;(useRouter as jest.Mock).mockReturnValue({
      push: jest.fn(),
      replace: jest.fn(),
    })
    ;(useSlot as jest.Mock).mockReturnValue(undefined)
    ;(hasSlot as jest.Mock).mockReturnValue(false)
  })

  async function submit(user: ReturnType<typeof userEvent.setup>) {
    await user.type(
      screen.getByTestId('auth-register-name-input'),
      'Neue Person',
    )
    await user.type(screen.getByTestId('auth-register-username-input'), 'neue')
    await user.type(
      screen.getByTestId('auth-register-email-input'),
      'neu@example.com',
    )
    await user.type(
      screen.getByTestId('auth-register-password-input'),
      'password12345',
    )
    await user.type(
      screen.getByTestId('auth-register-confirm-password-input'),
      'password12345',
    )
    for (let i = 0; i < 4; i++) {
      await user.click(screen.getByTestId('register-next-button'))
    }
    await user.click(screen.getByTestId('auth-register-submit-button'))
  }

  it('names what the account joins and sends the token with the sign-up', async () => {
    mockLookup.mockResolvedValue({
      organization_name: 'Uni Beispiel',
      group_name: null,
      role: 'ANNOTATOR',
      group_role: null,
      expires_at: '2099-01-01T00:00:00Z',
    })
    mockSignup.mockResolvedValue(undefined)
    const user = userEvent.setup()
    render(<RegisterPage />)

    expect(
      await screen.findByText(
        'register.inviteLinkNotice {"target":"Uni Beispiel"}',
      ),
    ).toBeInTheDocument()
    expect(mockLookup).toHaveBeenCalledWith('tok-9')
    expect(screen.getByTestId('auth-register-login-link')).toHaveAttribute(
      'href',
      '/login?next=%2Fjoin%2Ftok-9',
    )

    await submit(user)
    await waitFor(() => expect(mockSignup).toHaveBeenCalled())
    const [, , , , profileData, invitationToken] = mockSignup.mock.calls[0]
    expect(profileData.invite_link_token).toBe('tok-9')
    // Not an email invitation: the address still has to be confirmed.
    expect(invitationToken).toBeUndefined()
  })

  it('sends an existing account to sign in and come back to the link', async () => {
    mockLookup.mockResolvedValue({
      organization_name: 'Uni Beispiel',
      group_name: null,
      role: 'ANNOTATOR',
      group_role: null,
      expires_at: '2099-01-01T00:00:00Z',
    })
    mockSignup.mockRejectedValue(new Error('Email already registered'))
    const user = userEvent.setup()
    render(<RegisterPage />)
    await submit(user)

    expect(
      await screen.findByTestId('register-invite-link-email-taken'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('register-invite-link-login')).toHaveAttribute(
      'href',
      '/login?next=%2Fjoin%2Ftok-9',
    )
  })

  it('explains an expired link before anyone fills the form', async () => {
    mockLookup.mockRejectedValue(
      Object.assign(new Error('x'), {
        response: {
          status: 404,
          data: {
            detail: { code: 'invite_link_unavailable', reason: 'expired' },
          },
        },
      }),
    )
    render(<RegisterPage />)
    expect(
      await screen.findByText('joinLink.unavailable.expired.text'),
    ).toBeInTheDocument()
  })
})
