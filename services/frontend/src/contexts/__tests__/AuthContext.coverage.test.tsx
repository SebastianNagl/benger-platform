/**
 * @jest-environment jsdom
 *
 * Complement coverage for AuthContext. The large existing AuthContext.test.tsx
 * covers the happy paths and the public-route / failure basics; this file
 * targets the still-uncovered arms:
 *
 *   - initializeAuth getUserContexts() failure -> separate getUser/getOrgs
 *     fallback (lines 278-297).
 *   - the host is never changed, whatever the memberships are
 *     (lines 342-345).
 *   - login: returning-user last-org redirect before state update (576-584).
 *   - refreshOrganizations via refreshAuth.
 *   - signup with invitation but no organizations -> flash + /dashboard
 *     (721-724).
 *   - the session timer swallows a failed refresh.
 */
import '@/test-utils/locationMock'

// Test the real implementation.
jest.unmock('@/contexts/AuthContext')

import { ApiClient } from '@/lib/api'
import { sessionManager } from '@/lib/auth/sessionManager'
import { useNotificationStore } from '@/stores/notificationStore'
import { act, renderHook, waitFor } from '@testing-library/react'
import { useRouter } from 'next/navigation'
import React from 'react'
import { AuthProvider, useAuth } from '../AuthContext'

jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
}))

jest.mock('@/lib/api', () => {
  const originalModule = jest.requireActual('@/lib/api')
  // AuthContext builds its client via createApiClient(); route the factory
  // through the mocked ApiClient constructor so it yields the per-test
  // mockApiClient (set via ApiClient.mockImplementation in beforeEach).
  const MockApiClient = jest.fn()
  return {
    ...originalModule,
    __esModule: true,
    default: {
      setOrganizationContextProvider: jest.fn(),
      setAuthFailureHandler: jest.fn(),
      clearCache: jest.fn(),
    },
    ApiClient: MockApiClient,
    createApiClient: jest.fn(() => new (MockApiClient as any)()),
  }
})

jest.mock('@/lib/auth/devAuthHelper', () => ({
  devAuthHelper: {
    clearManualLogout: jest.fn(),
    markManualLogout: jest.fn(),
  },
}))

jest.mock('@/lib/auth/sessionManager', () => ({
  sessionManager: {
    isLoginInProgress: jest.fn(),
    trackUserSession: jest.fn(),
    getLastSessionUserId: jest.fn(),
    detectUserSwitch: jest.fn(),
    handleUserSwitch: jest.fn(),
    setLoginInProgress: jest.fn(),
    clearSession: jest.fn(),
    prepareForLogin: jest.fn(),
    clearAuthVerification: jest.fn(),
    getOrganizations: jest.fn(),
  },
}))

jest.mock('@/utils/authRedirect', () => ({
  authRedirect: {
    toLogin: jest.fn(),
    isPublicRoute: jest.fn(() => false),
  },
  publicRoutes: ['/', '/login', '/register'],
}))

jest.mock('@/lib/auth/sessionExpired', () => ({
  redirectToLoginAsExpired: jest.fn(),
}))

jest.mock('@/lib/utils/subdomain', () => ({
  getCookieDomain: jest.fn(() => ''),
}))

jest.mock('@/lib/utils/logger', () => ({
  logger: {
    debug: jest.fn(),
    info: jest.fn(),
    warn: jest.fn(),
    error: jest.fn(),
  },
}))

jest.mock('@/lib/utils/translate', () => ({
  translate: (key: string) => key,
}))

jest.mock('@/stores/notificationStore', () => ({
  useNotificationStore: {
    getState: jest.fn(() => ({
      flashRedirect: jest.fn((url: string) => url),
      flash: jest.fn(),
    })),
  },
}))

global.fetch = jest.fn()

const mockUser: any = {
  id: 1,
  username: 'testuser',
  email: 'test@example.com',
  name: 'Test User',
  is_superadmin: false,
  is_active: true,
}

const orgA: any = { id: 1, name: 'Org A', slug: 'org-a', is_active: true }

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <AuthProvider>{children}</AuthProvider>
)

describe('AuthContext - coverage complement', () => {
  const mockRouter = {
    push: jest.fn(),
    replace: jest.fn(),
    back: jest.fn(),
    forward: jest.fn(),
    refresh: jest.fn(),
    prefetch: jest.fn(),
  }

  let mockApiClient: any

  const newApiClient = () => ({
    setAuthFailureHandler: jest.fn(),
    setOrganizationContextProvider: jest.fn(),
    clearCache: jest.fn(),
    getUser: jest.fn().mockResolvedValue(mockUser),
    refreshSession: jest.fn().mockResolvedValue(true),
    sessionLifetimeSeconds: jest.fn().mockReturnValue(null),
    getUserContexts: jest
      .fn()
      .mockResolvedValue({ user: mockUser, organizations: [] }),
    getOrganizations: jest.fn().mockResolvedValue([]),
    getMandatoryProfileStatus: jest.fn().mockResolvedValue({
      mandatory_profile_completed: true,
      confirmation_due: false,
    }),
    login: jest.fn().mockResolvedValue({ user: mockUser }),
    logout: jest.fn().mockResolvedValue(undefined),
    signup: jest.fn().mockResolvedValue(mockUser),
  })

  beforeEach(() => {
    jest.useFakeTimers({ doNotFake: ['setImmediate'] })
    jest.clearAllMocks()
    process.env.NODE_ENV = 'test'
    ;(useRouter as jest.Mock).mockReturnValue(mockRouter)
    ;(sessionManager.isLoginInProgress as jest.Mock).mockReturnValue(false)
    ;(sessionManager.getLastSessionUserId as jest.Mock).mockReturnValue(null)
    ;(sessionManager.detectUserSwitch as jest.Mock).mockReturnValue(false)

    mockApiClient = newApiClient()
    ;(ApiClient as jest.Mock).mockImplementation(() => mockApiClient)
    ;(global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      json: jest.fn().mockResolvedValue({}),
    })

    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('auth_verified', 'true')
  })

  afterEach(() => {
    jest.clearAllTimers()
    jest.useRealTimers()
    localStorage.clear()
  })

  const waitForInit = async () => {
    await act(async () => {
      jest.advanceTimersByTime(150)
      jest.runOnlyPendingTimers()
      for (let i = 0; i < 8; i++) await Promise.resolve()
    })
  }

  it('falls back to separate getUser/getOrganizations when getUserContexts fails', async () => {
    mockApiClient.getUserContexts.mockRejectedValue(new Error('contexts down'))
    mockApiClient.getOrganizations.mockResolvedValue([orgA])

    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false)
    })
    expect(mockApiClient.getUser).toHaveBeenCalled()
    expect(mockApiClient.getOrganizations).toHaveBeenCalled()
    expect(result.current.user).toEqual(mockUser)
    expect(result.current.organizations).toEqual([orgA])
  })

  it('stays on the host it was opened on, whatever the memberships are', async () => {
    // Core 2.22: no subdomain redirect in either direction. The membership
    // list is exposed as is; access is decided per project by the API.
    window.location.href = 'http://other-org.benger.localhost/projects'
    mockApiClient.getUserContexts.mockResolvedValue({
      user: mockUser,
      organizations: [orgA],
    })

    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    expect(result.current.organizations).toEqual([orgA])
    expect(window.location.href).toBe(
      'http://other-org.benger.localhost/projects',
    )
  })

  it('login keeps the user on the current host', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockApiClient.getUserContexts.mockResolvedValue({
      user: mockUser,
      organizations: [orgA],
    })
    const before = window.location.href
    await act(async () => {
      await result.current.login('testuser', 'password123')
      for (let i = 0; i < 6; i++) await Promise.resolve()
    })

    expect(mockApiClient.login).toHaveBeenCalledWith('testuser', 'password123')
    expect(window.location.href).toBe(before)
    expect(result.current.organizations).toEqual([orgA])
  })

  it('refreshAuth re-fetches the user and organizations', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockApiClient.getUser.mockClear()
    mockApiClient.getUserContexts.mockClear()
    mockApiClient.getUserContexts.mockResolvedValue({
      user: mockUser,
      organizations: [orgA],
    })

    await act(async () => {
      await result.current.refreshAuth()
      for (let i = 0; i < 4; i++) await Promise.resolve()
    })

    expect(mockApiClient.getUser).toHaveBeenCalled()
    expect(mockApiClient.getUserContexts).toHaveBeenCalled()
  })

  it('refreshOrganizations keeps the group memberships from /auth/me/contexts', async () => {
    // /organizations has no `groups`; refreshing from it hid every
    // group-admin control until a full reload.
    const withGroups = {
      ...orgA,
      groups: [{ id: 'g1', name: 'LS', is_active: true, role: 'ORG_ADMIN' }],
    }
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockApiClient.getOrganizations.mockClear()
    mockApiClient.getUserContexts.mockResolvedValue({
      user: mockUser,
      organizations: [withGroups],
    })

    await act(async () => {
      await result.current.refreshOrganizations()
    })

    expect(result.current.organizations).toEqual([withGroups])
    expect(mockApiClient.getOrganizations).not.toHaveBeenCalled()
  })

  it('refreshOrganizations falls back to /organizations when contexts fail', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockApiClient.getUserContexts.mockRejectedValue(new Error('contexts down'))
    mockApiClient.getOrganizations.mockResolvedValue([orgA])

    await act(async () => {
      await result.current.refreshOrganizations()
    })

    expect(result.current.organizations).toEqual([orgA])
  })

  it('refreshAuth replaces the membership list', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockApiClient.getUserContexts.mockResolvedValue({
      user: mockUser,
      organizations: [orgA],
    })

    await act(async () => {
      await result.current.refreshAuth()
      for (let i = 0; i < 4; i++) await Promise.resolve()
    })

    await waitFor(() => {
      expect(result.current.organizations).toEqual([orgA])
    })
  })

  it('initializeAuth recovers from an unexpected error (outer catch clears state)', async () => {
    // clearCache() runs at the very top of initializeAuth's try; throwing here
    // routes through the outer catch (lines 419-426) and still resolves
    // isLoading=false.
    mockApiClient.clearCache.mockImplementation(() => {
      throw new Error('cache boom')
    })

    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false)
    })
    expect(result.current.user).toBeNull()
    expect(result.current.organizations).toEqual([])
  })

  it('refreshAuth clears state when the user fetch fails', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockApiClient.getUser.mockRejectedValue(new Error('expired'))

    await act(async () => {
      await result.current.refreshAuth()
      for (let i = 0; i < 4; i++) await Promise.resolve()
    })

    expect(result.current.user).toBeNull()
    expect(result.current.organizations).toEqual([])
  })

  it('signup with an invitation leaves navigation to the register page', async () => {
    const flash = jest.fn()
    ;(useNotificationStore.getState as jest.Mock).mockReturnValue({
      flashRedirect: jest.fn((url: string) => url),
      flash,
    })
    mockApiClient.signup.mockResolvedValue(mockUser)
    // After initializeAuth() inside signup, the org manager still reports none.

    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    mockRouter.push.mockClear()
    await act(async () => {
      await result.current.signup(
        'newuser',
        'new@example.com',
        'New User',
        'password123',
        undefined,
        'invite-token-123',
      )
      for (let i = 0; i < 8; i++) await Promise.resolve()
    })

    expect(mockApiClient.signup).toHaveBeenCalledWith(
      'newuser',
      'new@example.com',
      'New User',
      'password123',
      undefined,
      'invite-token-123',
    )
    // No session is opened, so no flash and no push from the context.
    expect(flash).not.toHaveBeenCalled()
    expect(mockRouter.push).not.toHaveBeenCalled()
  })

  it('the session timer swallows a failed refresh (returns without throwing)', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper })
    await waitForInit()
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    // Make the periodic refresh reject; the timer must not throw.
    mockApiClient.refreshSession.mockRejectedValue(new Error('network down'))

    await act(async () => {
      jest.advanceTimersByTime(25 * 60 * 1000)
      for (let i = 0; i < 4; i++) await Promise.resolve()
    })

    // Still authenticated; the rejected refresh was caught silently.
    expect(mockApiClient.refreshSession).toHaveBeenCalled()
    expect(result.current.user).toEqual(mockUser)
  })
})
