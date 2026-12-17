/**
 * @jest-environment jsdom
 *
 * The first page of the registration form reports a taken address or
 * username at once (not after the four optional pages), and the form waits
 * for the viewer's overlays so the research-consent checkbox is there from
 * its first frame.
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

let mockFlagsReady = true
jest.mock('@/lib/featureFlags', () => ({
  useFeatureFlagsReady: () => mockFlagsReady,
}))

const mockCheck = jest.fn()
jest.mock('@/lib/api/signup', () => ({
  signupAPI: { checkAvailability: (...a: unknown[]) => mockCheck(...a) },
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

describe('RegisterPage - account check on the first page', () => {
  const mockSignup = jest.fn()
  const t = jest.fn((key: string, params?: Record<string, unknown>) => {
    if (params?.current) return `Step ${params.current} of ${params.total}`
    return params ? `${key} ${JSON.stringify(params)}` : key
  })

  beforeEach(() => {
    jest.clearAllMocks()
    mockFlagsReady = true
    window.history.pushState({}, '', 'http://localhost/register')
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

  async function fillFirstPage(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByTestId('auth-register-name-input'), 'Nora')
    await user.type(screen.getByTestId('auth-register-username-input'), 'nora')
    await user.type(
      screen.getByTestId('auth-register-email-input'),
      'nora@example.com',
    )
    await user.type(
      screen.getByTestId('auth-register-password-input'),
      'password12345',
    )
    await user.type(
      screen.getByTestId('auth-register-confirm-password-input'),
      'password12345',
    )
  }

  it('reports a taken address on the first page', async () => {
    mockCheck.mockResolvedValue({ username_taken: false, email_taken: true })
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(
      await screen.findByTestId('auth-register-error-message'),
    ).toHaveTextContent('register.emailTaken')
    expect(mockCheck).toHaveBeenCalledWith({
      username: 'nora',
      email: 'nora@example.com',
    })
    expect(screen.getByTestId('register-step-1')).toBeInTheDocument()
    expect(mockSignup).not.toHaveBeenCalled()
  })

  it('points to signing in and joining for a taken address from an invite link', async () => {
    window.history.pushState(
      {},
      '',
      'http://localhost/register?invite_link=tok-9',
    )
    mockLookup.mockResolvedValue({
      organization_name: 'Uni',
      group_name: null,
      role: 'ANNOTATOR',
      group_role: null,
      expires_at: '2099-01-01T00:00:00Z',
    })
    mockCheck.mockResolvedValue({ username_taken: false, email_taken: true })
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(
      await screen.findByTestId('register-invite-link-login'),
    ).toHaveAttribute('href', '/login?next=%2Fjoin%2Ftok-9')
  })

  it('keeps a project share on both sign-in links for a taken address', async () => {
    window.history.pushState(
      {},
      '',
      'http://localhost/register?next=%2Fshares%2Fshare-7',
    )
    mockCheck.mockResolvedValue({ username_taken: false, email_taken: true })
    const user = userEvent.setup()
    render(<RegisterPage />)
    expect(screen.getByTestId('auth-register-login-link')).toHaveAttribute(
      'href',
      '/login?next=%2Fshares%2Fshare-7',
    )
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(
      await screen.findByTestId('register-email-taken-login-link'),
    ).toHaveAttribute('href', '/login?next=%2Fshares%2Fshare-7')
  })

  it('reports a taken username on the first page', async () => {
    mockCheck.mockResolvedValue({ username_taken: true, email_taken: false })
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(
      await screen.findByTestId('auth-register-error-message'),
    ).toHaveTextContent('register.usernameTaken')
    expect(screen.getByTestId('register-step-1')).toBeInTheDocument()
  })

  it('goes on when the account is free', async () => {
    mockCheck.mockResolvedValue({ username_taken: false, email_taken: false })
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(await screen.findByTestId('register-step-2')).toBeInTheDocument()
    expect(screen.queryByTestId('auth-register-error-message')).toBeNull()
  })

  it('goes on when the check itself fails (the sign-up checks again)', async () => {
    mockCheck.mockRejectedValue(new Error('offline'))
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(await screen.findByTestId('register-step-2')).toBeInTheDocument()
  })

  it('stops on the first page with the wait when sign-ups are rate limited', async () => {
    mockCheck.mockRejectedValue({
      response: {
        status: 429,
        data: { detail: { code: 'rate_limited', retry_after: 2935 } },
      },
    })
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))

    expect(
      await screen.findByTestId('auth-register-error-message'),
    ).toHaveTextContent('auth.rateLimited')
    expect(screen.getByTestId('register-step-1')).toBeInTheDocument()
    expect(screen.queryByTestId('register-step-2')).toBeNull()
  })

  it.each([
    ['/register?next=%2Fshares%2Fshare-7', '/shares/share-7'],
    ['/register?next=%2Fdashboard', '/dashboard'],
  ])('hands the return path of %s to the sign-up', async (url, returnTo) => {
    window.history.pushState({}, '', `http://localhost${url}`)
    mockCheck.mockResolvedValue({ username_taken: false, email_taken: false })
    mockSignup.mockResolvedValue(undefined)
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))
    await screen.findByTestId('register-step-2')
    await user.click(screen.getByTestId('register-step-indicator-5'))
    await user.click(screen.getByTestId('auth-register-submit-button'))

    await waitFor(() => expect(mockSignup).toHaveBeenCalled())
    expect(mockSignup.mock.calls[0][6]).toBe(returnTo)
  })

  it('asks nothing while the first page is incomplete', async () => {
    const user = userEvent.setup()
    render(<RegisterPage />)
    await user.click(screen.getByTestId('register-next-button'))
    expect(
      await screen.findByTestId('auth-register-error-message'),
    ).toHaveTextContent('register.usernameRequired')
    expect(mockCheck).not.toHaveBeenCalled()
  })

  it('translates a username refused at sign-up', async () => {
    mockCheck.mockResolvedValue({ username_taken: false, email_taken: false })
    mockSignup.mockRejectedValue(new Error('Username already registered'))
    const user = userEvent.setup()
    render(<RegisterPage />)
    await fillFirstPage(user)
    await user.click(screen.getByTestId('register-next-button'))
    await screen.findByTestId('register-step-2')
    await user.click(screen.getByTestId('register-step-indicator-5'))
    await user.click(screen.getByTestId('auth-register-submit-button'))

    await waitFor(() =>
      expect(
        screen.getByTestId('auth-register-error-message'),
      ).toHaveTextContent('register.usernameTaken'),
    )
  })

  it('waits for the overlays before showing the form', () => {
    mockFlagsReady = false
    render(<RegisterPage />)
    expect(screen.getByTestId('register-form-loading')).toBeInTheDocument()
    expect(screen.queryByTestId('register-step-1')).toBeNull()
    expect(screen.getByTestId('register-next-button')).toBeDisabled()
  })
})
