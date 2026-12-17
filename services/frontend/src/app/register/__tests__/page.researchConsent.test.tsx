/**
 * @jest-environment jsdom
 *
 * The research-consent checkbox comes from an overlay that loads after the
 * page, and its component is loaded on demand. The registration form waits
 * for both, so the checkbox is there with the first fields and no error is
 * shown before the person has clicked "next".
 */
import { RESEARCH_CONSENT_SLOT } from '@/components/auth/SignupProfileFields'
import { useAuth } from '@/contexts/AuthContext'
import { registerSlot } from '@/lib/extensions/slots'
import '@/test-utils/locationMock'
import '@testing-library/jest-dom'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useRouter } from 'next/navigation'
import { lazy } from 'react'

jest.mock('@/contexts/AuthContext')
jest.mock('next/navigation', () => ({ useRouter: jest.fn() }))
jest.mock('@/components/layout', () => ({
  LanguageSwitcher: () => <div />,
  ThemeToggle: () => <div />,
}))
jest.mock('@/lib/featureFlags', () => ({
  useFeatureFlagsReady: () => true,
}))
jest.mock('@/lib/api/signup', () => ({
  signupAPI: {
    checkAvailability: jest
      .fn()
      .mockResolvedValue({ username_taken: false, email_taken: false }),
  },
}))

// The overlay loader: settles when the test says the overlay has loaded.
let mockSettled = false
const mockSettledListeners = new Set<() => void>()
jest.mock('@/lib/extensions', () => {
  const { useSyncExternalStore } = jest.requireActual('react')
  return {
    useExtensionsSettled: () =>
      useSyncExternalStore(
        (fn: () => void) => {
          mockSettledListeners.add(fn)
          return () => mockSettledListeners.delete(fn)
        },
        () => mockSettled,
        () => mockSettled,
      ),
  }
})

import RegisterPage from '../page'

function ConsentCheckbox({
  value,
  onChange,
}: {
  value: boolean
  onChange: (v: boolean) => void
}) {
  return (
    <input
      type="checkbox"
      checked={value}
      onChange={(e) => onChange(e.target.checked)}
      data-testid="research-consent-checkbox"
    />
  )
}

describe('RegisterPage - research consent from the first frame', () => {
  let loadCheckbox: () => void

  beforeEach(() => {
    mockSettled = false
    ;(useAuth as jest.Mock).mockReturnValue({
      user: null,
      signup: jest.fn(),
      isLoading: false,
    })
    ;(useRouter as jest.Mock).mockReturnValue({
      push: jest.fn(),
      replace: jest.fn(),
    })
  })

  function overlayLoads() {
    // What the overlay's registerAll does: a lazily loaded component.
    const chunk = new Promise<{ default: typeof ConsentCheckbox }>(
      (resolve) => {
        loadCheckbox = () => resolve({ default: ConsentCheckbox })
      },
    )
    act(() => {
      registerSlot(
        RESEARCH_CONSENT_SLOT,
        lazy(() => chunk),
      )
      mockSettled = true
      mockSettledListeners.forEach((fn) => fn())
    })
  }

  it('shows the checkbox with the first fields and no error before "next"', async () => {
    const user = userEvent.setup()
    render(<RegisterPage />)

    // The overlay has not loaded: no form yet, so nothing to click past.
    expect(screen.getByTestId('register-form-loading')).toBeInTheDocument()
    expect(screen.queryByTestId('auth-register-name-input')).toBeNull()
    expect(screen.getByTestId('register-next-button')).toBeDisabled()

    // Loaded, but the checkbox's code is still on its way: still waiting.
    overlayLoads()
    expect(screen.getByTestId('register-form-loading')).toBeInTheDocument()
    expect(screen.queryByTestId('auth-register-name-input')).toBeNull()
    // "next" stays off while only the spinner shows: no early errors.
    expect(screen.getByTestId('register-next-button')).toBeDisabled()
    await user.click(screen.getByTestId('register-next-button'))
    expect(screen.queryByTestId('auth-register-error-message')).toBeNull()
    expect(screen.queryByText('register.researchConsent.required')).toBeNull()
    expect(screen.getByTestId('register-form-loading')).toBeInTheDocument()

    await act(async () => loadCheckbox())
    expect(
      await screen.findByTestId('research-consent-checkbox'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('register-next-button')).toBeEnabled()
    expect(
      await screen.findByTestId('research-consent-checkbox'),
    ).not.toBeChecked()
    expect(screen.getByTestId('auth-register-name-input')).toBeInTheDocument()
    expect(screen.queryByTestId('auth-register-error-message')).toBeNull()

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

    // "next" without the tick asks for it; with it the form goes on.
    await user.click(screen.getByTestId('register-next-button'))
    expect(
      await screen.findByTestId('auth-register-error-message'),
    ).toHaveTextContent('register.researchConsent.required')
    await user.click(screen.getByTestId('research-consent-checkbox'))
    await user.click(screen.getByTestId('register-next-button'))
    expect(await screen.findByTestId('register-step-2')).toBeInTheDocument()
  })
})
