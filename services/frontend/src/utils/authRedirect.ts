import { AppRouterInstance } from 'next/dist/shared/lib/app-router-context.shared-runtime'

import { isStudentLockedHost } from '@/lib/utils/subdomain'

const SIGNUP_RETURN_KEY = 'benger.signupReturnPath'

// Public routes that don't require authentication
export const publicRoutes = [
  '/', // Landing page
  '/vertretbar', // Vertretbar landing (student-locked hosts; "/" rewrites here)
  '/login', // Login page
  '/register', // Registration page
  '/reset-password', // Password reset
  '/activate', // Account activation (Konto aktivieren) — the mailed link is
  // clicked without a session; the token in the URL is the credential.
  '/verify-email', // Email verification
  '/confirm-email-change', // Mailed email-change confirmation
  // (/confirm-email-change/<token>), opened on any device, often without a
  // session; the token in the URL is the credential.
  '/accept-invitation', // Organization invitation acceptance
  '/shares', // Exam-share join page — invitees land here before logging in (Issue #35)
  '/join', // Invite link / QR code landing page (/join/<token>): opened before
  // signing in or signing up; the token in the URL is the credential.
  '/lti/error', // LTI launch errors: most failures (invalid token, disabled
  // registration, unavailable state store) abort BEFORE a session is minted,
  // so the explanation page must render unauthenticated (issue #61).
  // LMS consent and account linking: they run before any session exists
  // (consent comes first) and are bound to the parked launch, not to a login.
  // `/lti/link` (the teacher's exam picker) and `/lti/activity` stay
  // authenticated; no entry here is a prefix of either.
  '/lti/consent',
  '/lti/link-account', // Existing-account step: prove ownership or go on separately
  '/lti/link-confirm', // Mailed confirmation link (/lti/link-confirm/<token>),
  // opened on any device, often without a session.
  '/about/imprint', // Imprint page
  '/about/data-protection', // Data protection page
  '/changelog', // Changelog page
  '/reports', // Published project reports: the list and /reports/[id] are
  // readable without a session (the API filters to public reports for
  // anonymous callers); prefix match also covers /reports/<id>.
]

/**
 * Centralized authentication redirect utilities
 * Helps prevent infinite redirect loops by providing consistent redirect logic
 */
export const authRedirect = {
  /**
   * Sanitize a return-to path so it can only point at an internal route
   * (guards against open-redirect). Returns null when the path is missing,
   * not root-relative, protocol-relative, contains a backslash or a control
   * character (browsers treat `/\host` like `//host` and strip tabs and
   * newlines before parsing), resolves to another origin, or is itself the
   * login page.
   */
  sanitizeNext: (path: string | null | undefined): string | null => {
    if (!path || typeof path !== 'string') return null
    if (!path.startsWith('/') || path.startsWith('//')) return null
    if (path.includes('\\')) return null
    if (/[\u0000-\u001f\u007f]/.test(path)) return null
    // Defence in depth: whatever the browser's URL parser makes of the
    // path, it must stay on this origin.
    const here = typeof window !== 'undefined' ? window.location : undefined
    if (here) {
      try {
        if (new URL(path, here.href).origin !== here.origin) return null
      } catch {
        return null
      }
    }
    if (path === '/login' || path.startsWith('/login?')) return null
    return path
  },

  /**
   * Where the login page's "create an account" link leads. From an invite
   * link's "sign in and join" (`next=/join/<token>`): the register page with
   * that link, so the new account still joins it. From a project share
   * link (`next=/shares/<token>`): the register page returning to that
   * share. Otherwise the plain register page.
   */
  registerHref: (nextUrl: string | null | undefined): string => {
    const path = authRedirect.signupReturnPath(nextUrl)
    if (!path) return '/register'
    const invite = /^\/join\/([^/?#]+)/.exec(path)
    if (invite) return `/register?invite_link=${invite[1]}`
    return `/register?next=${encodeURIComponent(path)}`
  },

  /**
   * The return path a sign-up carries through email confirmation: an invite
   * link (`/join/<token>`) or a project share (`/shares/<token>`). Null for
   * anything else.
   */
  signupReturnPath: (nextUrl: string | null | undefined): string | null => {
    const path = authRedirect.sanitizeNext(nextUrl)
    return path && /^\/(?:join|shares)\/[^/?#]+\/?$/.test(path) ? path : null
  },

  /** The login page, returning to a sign-up return path when there is one. */
  loginHref: (nextUrl: string | null | undefined): string => {
    const path = authRedirect.signupReturnPath(nextUrl)
    return path ? `/login?next=${encodeURIComponent(path)}` : '/login'
  },

  /**
   * Keep the sign-up return path in this browser until the address is
   * confirmed: the confirmation link in the email carries none. A value that
   * is not a sign-up return path clears it, so each new sign-up starts
   * fresh.
   */
  rememberSignupReturn: (nextUrl: string | null | undefined): void => {
    const path = authRedirect.signupReturnPath(nextUrl)
    try {
      if (path) window.localStorage.setItem(SIGNUP_RETURN_KEY, path)
      else window.localStorage.removeItem(SIGNUP_RETURN_KEY)
    } catch {
      // Storage unavailable: the person lands on the plain login page.
    }
  },

  /**
   * The remembered sign-up return path, if still valid. Reading it forgets
   * it, so it serves one confirmation only.
   */
  takeSignupReturn: (): string | null => {
    try {
      const stored = window.localStorage.getItem(SIGNUP_RETURN_KEY)
      window.localStorage.removeItem(SIGNUP_RETURN_KEY)
      return authRedirect.signupReturnPath(stored)
    } catch {
      return null
    }
  },

  /**
   * Redirect to login page (for unauthenticated users). When `returnTo` is a
   * safe internal path, preserve it as ?next= so the login flow can send the
   * user back to where they were headed after authenticating (Issue #35).
   */
  toLogin: (router: AppRouterInstance, returnTo?: string | null) => {
    const next = authRedirect.sanitizeNext(returnTo)
    router.replace(next ? `/login?next=${encodeURIComponent(next)}` : '/login')
  },

  /**
   * The home path for an authenticated user. On a student-locked host
   * (vertretbar.net) that's the student area — never the benger dashboard.
   */
  defaultAuthedPath: (): string =>
    isStudentLockedHost() ? '/student' : '/dashboard',

  /**
   * Redirect to the authenticated home (dashboard, or /student on a
   * student-locked host).
   */
  toDashboard: (router: AppRouterInstance) => {
    router.replace(authRedirect.defaultAuthedPath())
  },

  /**
   * Check if a route is protected (requires authentication)
   */
  isProtectedRoute: (pathname: string): boolean => {
    // Check if path matches or starts with any public route
    const isPublic = publicRoutes.some((route) => {
      if (route === '/') {
        return pathname === '/'
      }
      return pathname === route || pathname.startsWith(route)
    })
    return !isPublic && !pathname.startsWith('/about')
  },

  /**
   * Check if a route is public (no authentication required)
   */
  isPublicRoute: (pathname: string): boolean => {
    // Check if path matches or starts with any public route
    const matchesPublicRoute = publicRoutes.some((route) => {
      if (route === '/') {
        return pathname === '/'
      }
      return pathname === route || pathname.startsWith(route)
    })
    return matchesPublicRoute || pathname.startsWith('/about')
  },

  /**
   * Get the appropriate redirect for a user's auth state
   */
  getRedirectForAuthState: (
    isAuthenticated: boolean,
    currentPath: string,
    router: AppRouterInstance,
  ) => {
    const isPublic = authRedirect.isPublicRoute(currentPath)

    if (isAuthenticated && isPublic && currentPath === '/') {
      // Authenticated user on landing page should go to dashboard
      authRedirect.toDashboard(router)
    } else if (!isAuthenticated && !isPublic) {
      // Unauthenticated user on protected route should go to login
      authRedirect.toLogin(router)
    }
    // No redirect needed for other cases
  },
}
