/**
 * @jest-environment jsdom
 *
 * A sign-up from a project share (or invite link) returns there: the
 * check-your-inbox page keeps the return path in this browser, and the page
 * the confirmation email opens sends the person to the login page with it.
 * A path that is not a share or invite link is dropped.
 */

import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import VerifyTokenPage from '../[token]/page'
import VerifyEmailPage from '../page'

const mockPush = jest.fn()
const mockI18n = { t: (key: string) => key, locale: 'de' }
const mockRouter = { push: mockPush, replace: jest.fn() }
let mockParams = new URLSearchParams()
jest.mock('next/navigation', () => ({
  useRouter: () => mockRouter,
  useSearchParams: () => mockParams,
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => mockI18n,
}))

jest.mock('@/components/layout', () => ({
  LanguageSwitcher: () => null,
  ThemeToggle: () => null,
}))

function confirmationSucceeds() {
  global.fetch = jest.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: async () => ({
      success: true,
      message: 'Email verified successfully',
      user_type: 'self_registered',
      profile_completed: true,
      redirect_url: '/login',
      invite_link_joins: [],
    }),
  }) as jest.Mock
}

async function signUpThenConfirm(query: string) {
  mockParams = new URLSearchParams(query)
  const inbox = render(<VerifyEmailPage />)
  await screen.findByText('emailVerification.checkInbox')
  const backToLogin = screen.getByText(/passwordReset\.backToLogin/)
  const inboxLoginHref = backToLogin.closest('a')?.getAttribute('href')
  inbox.unmount()

  confirmationSucceeds()
  render(<VerifyTokenPage params={Promise.resolve({ token: 'mail-token' })} />)
  await screen.findByText('emailVerification.redirectingToLogin')
  return inboxLoginHref
}

describe('return path of a sign-up through email confirmation', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    window.localStorage.clear()
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  it('lands back on the share after confirming (button and automatic redirect)', async () => {
    const inboxLoginHref = await signUpThenConfirm(
      'messageKey=registrationSuccess&email=n%40x.de&next=%2Fshares%2Fshare-7',
    )
    expect(inboxLoginHref).toBe('/login?next=%2Fshares%2Fshare-7')

    await userEvent.click(
      screen.getByRole('button', { name: 'passwordReset.backToLogin' }),
    )
    expect(mockPush).toHaveBeenCalledWith('/login?next=%2Fshares%2Fshare-7')
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith('/login?next=%2Fshares%2Fshare-7')
  })

  it('drops a return path that is not a share or invite link', async () => {
    const inboxLoginHref = await signUpThenConfirm(
      'messageKey=registrationSuccess&email=n%40x.de&next=%2Fdashboard',
    )
    expect(inboxLoginHref).toBe('/login')

    await userEvent.click(
      screen.getByRole('button', { name: 'passwordReset.backToLogin' }),
    )
    expect(mockPush).toHaveBeenCalledWith('/login')
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith('/login')
  })

  it('forgets an earlier return path on a new sign-up without one', async () => {
    window.localStorage.setItem('benger.signupReturnPath', '/shares/old')
    await signUpThenConfirm('messageKey=registrationSuccess&email=n%40x.de')

    await userEvent.click(
      screen.getByRole('button', { name: 'passwordReset.backToLogin' }),
    )
    expect(mockPush).toHaveBeenCalledWith('/login')
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith('/login')
  })

  it('uses a saved return path for one confirmation only', async () => {
    await signUpThenConfirm(
      'messageKey=registrationSuccess&email=n%40x.de&next=%2Fshares%2Fshare-7',
    )
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(1), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith('/login?next=%2Fshares%2Fshare-7')
    cleanup()
    mockPush.mockClear()

    confirmationSucceeds()
    render(
      <VerifyTokenPage params={Promise.resolve({ token: 'other-token' })} />,
    )
    await screen.findByText('emailVerification.redirectingToLogin')
    await userEvent.click(
      screen.getByRole('button', { name: 'passwordReset.backToLogin' }),
    )
    expect(mockPush).toHaveBeenCalledWith('/login')
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(2), {
      timeout: 4000,
    })
    expect(mockPush).toHaveBeenLastCalledWith('/login')
  })
})
