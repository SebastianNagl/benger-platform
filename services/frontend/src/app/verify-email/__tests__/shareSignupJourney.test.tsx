/**
 * @jest-environment jsdom
 *
 * A person without an account opens a project share link, signs up, confirms
 * the address and signs in: they land back on the share. The pages run one
 * after another in this browser as in the app (register with `next`, the
 * check-your-inbox page, the confirmation link, the login page), with the
 * real translation provider. An overlay registering its copy while the
 * confirmation is in flight gives `t` a new identity, as on a deployed
 * extended build; the confirmation must still happen once and keep the
 * return path.
 */
import { I18nProvider } from '@/contexts/I18nContext'
import { registerTranslations } from '@/lib/i18n/catalog'
import '@/test-utils/locationMock'
import '@testing-library/jest-dom'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'

const SHARE = '/shares/tok-7'
const SHARE_NEXT = encodeURIComponent(SHARE)

// The real provider (the test setup mocks it globally): `t` gets a new
// identity when copy is registered, as in the app.
jest.mock('@/contexts/I18nContext', () =>
  jest.requireActual('@/contexts/I18nContext'),
)

const mockPush = jest.fn()
const mockReplace = jest.fn()
const mockRouter = { push: mockPush, replace: mockReplace }
let mockSearch = new URLSearchParams()
jest.mock('next/navigation', () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => mockSearch,
}))

const mockAuth: {
  user: { id: string } | null
  isLoading: boolean
  signup: jest.Mock
  login: jest.Mock
} = {
  user: null,
  isLoading: false,
  signup: jest.fn(),
  login: jest.fn(),
}
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => mockAuth,
}))

jest.mock('@/lib/featureFlags', () => ({
  useFeatureFlagsReady: () => true,
}))
jest.mock('@/components/layout', () => ({
  LanguageSwitcher: () => null,
  ThemeToggle: () => null,
}))

jest.mock('@/lib/api/signup', () => ({
  signupAPI: {
    checkAvailability: jest
      .fn()
      .mockResolvedValue({ username_taken: false, email_taken: false }),
  },
}))

const mockPreview = jest.fn()
jest.mock('@/lib/api/shares', () => ({
  sharesAPI: { publicPreview: (...a: unknown[]) => mockPreview(...a) },
}))

import LoginPage from '@/app/login/page'
import RegisterPage from '@/app/register/page'
import VerifyTokenPage from '../[token]/page'
import VerifyEmailPage from '../page'

function open(url: string, page: ReactElement) {
  cleanup()
  window.history.pushState({}, '', `http://localhost${url}`)
  mockSearch = new URL(url, 'http://localhost').searchParams
  return render(<I18nProvider>{page}</I18nProvider>)
}

describe('sign-up through a project share link', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    window.localStorage.clear()
    mockAuth.user = null
    mockPreview.mockResolvedValue({ title: 'Klausur P', kind: 'exam' })
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  it('lands back on the share after confirming the address and signing in', async () => {
    const user = userEvent.setup()

    // 1. The share's "create an account" opens the register page with the
    //    share as return path; signing up passes it on.
    open(`/register?next=${SHARE_NEXT}`, <RegisterPage />)
    expect(screen.getByTestId('auth-register-login-link')).toHaveAttribute(
      'href',
      `/login?next=${SHARE_NEXT}`,
    )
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
    for (let step = 1; step < 5; step++) {
      await user.click(await screen.findByTestId('register-next-button'))
    }
    await user.click(await screen.findByTestId('auth-register-submit-button'))
    await waitFor(() => expect(mockAuth.signup).toHaveBeenCalledTimes(1))
    expect(mockAuth.signup.mock.calls[0][6]).toBe(SHARE)

    // 2. Check-your-inbox (the URL AuthContext.signup pushes for a share
    //    sign-up): it names the project and keeps the share in this browser.
    open(
      `/verify-email?messageKey=registrationSuccess&email=nora%40example.com&next=${SHARE_NEXT}`,
      <VerifyEmailPage />,
    )
    expect(
      await screen.findByTestId('verify-email-share-pending'),
    ).toHaveTextContent('Klausur P')
    expect(mockPreview).toHaveBeenCalledWith('tok-7')

    // 3. The confirmation link from the mail, opened in the same browser.
    //    An overlay registers its copy while the request is in flight.
    let answer: (value: unknown) => void = () => {}
    global.fetch = jest.fn(
      () =>
        new Promise((resolve) => {
          answer = resolve
        }),
    ) as jest.Mock
    open(
      '/verify-email/mail-token',
      <VerifyTokenPage params={Promise.resolve({ token: 'mail-token' })} />,
    )
    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(1))
    act(() => {
      registerTranslations('journey-overlay', {
        de: { journeyOverlay: { x: 'x' } },
        en: { journeyOverlay: { x: 'x' } },
        fr: { journeyOverlay: { x: 'x' } },
      })
    })
    await act(async () => {
      answer({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          user_type: 'self_registered',
          profile_completed: true,
          redirect_url: '/login',
          invite_link_joins: [],
        }),
      })
    })
    const back = await screen.findByRole('button', {
      name: 'Zurück zur Anmeldung',
    })
    expect(global.fetch).toHaveBeenCalledTimes(1)
    await user.click(back)
    expect(mockPush).toHaveBeenLastCalledWith(`/login?next=${SHARE_NEXT}`)
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith(`/login?next=${SHARE_NEXT}`)
    expect(global.fetch).toHaveBeenCalledTimes(1)

    // 4. Signing in on that login page returns to the share.
    mockAuth.login.mockImplementation(async () => {
      mockAuth.user = { id: 'u-nora' }
    })
    const login = open(`/login?next=${SHARE_NEXT}`, <LoginPage />)
    await user.type(screen.getByTestId('auth-login-email-input'), 'nora')
    await user.type(
      screen.getByTestId('auth-login-password-input'),
      'password12345',
    )
    await user.click(screen.getByTestId('auth-login-submit-button'))
    await waitFor(() => expect(mockAuth.login).toHaveBeenCalled())
    login.rerender(
      <I18nProvider>
        <LoginPage />
      </I18nProvider>,
    )
    await waitFor(() => expect(mockReplace).toHaveBeenLastCalledWith(SHARE))
  })

  it('leaves the project notice out when the share has ended', async () => {
    mockPreview.mockRejectedValue(new Error('gone'))
    open(
      `/verify-email?messageKey=registrationSuccess&email=nora%40example.com&next=${SHARE_NEXT}`,
      <VerifyEmailPage />,
    )
    await waitFor(() => expect(mockPreview).toHaveBeenCalledWith('tok-7'))
    expect(
      screen.queryByTestId('verify-email-share-pending'),
    ).not.toBeInTheDocument()
  })

  it('confirms once on the older link form (?token=) and keeps the share', async () => {
    window.localStorage.setItem('benger.signupReturnPath', SHARE)
    let answer: (value: unknown) => void = () => {}
    global.fetch = jest.fn(
      () =>
        new Promise((resolve) => {
          answer = resolve
        }),
    ) as jest.Mock
    open('/verify-email?token=mail-token', <VerifyEmailPage />)
    await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(1))
    act(() => {
      registerTranslations('journey-overlay-2', {
        de: { journeyOverlay2: { x: 'x' } },
        en: { journeyOverlay2: { x: 'x' } },
        fr: { journeyOverlay2: { x: 'x' } },
      })
    })
    await act(async () => {
      answer({ ok: true, status: 200, json: async () => ({ email: 'n@x.de' }) })
    })
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(1), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith(`/login?next=${SHARE_NEXT}`)
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })
})
