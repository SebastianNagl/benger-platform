'use client'

import { VertretbarMarkIcon } from '@/components/brand/VertretbarMark'
import { LanguageSwitcher, ThemeToggle } from '@/components/layout'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Input } from '@/components/shared/Input'
import { useI18n } from '@/contexts/I18nContext'
import { rateLimitMessage } from '@/lib/api/errors'
import { inviteLinksAPI, inviteLinkTargetName } from '@/lib/api/inviteLinks'
import { sharesAPI } from '@/lib/api/shares'
import { getHostBrandName, isStudentLockedHost } from '@/lib/utils/subdomain'
import { authRedirect } from '@/utils/authRedirect'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'

const subscribeNoop = () => () => {}

export default function VerifyEmailPage() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const token = searchParams?.get('token')
  const messageKey = searchParams?.get('messageKey')
  // The login (or signup) that sent the user here passes the address it
  // used, so the resend form below starts filled in.
  const emailParam = searchParams?.get('email') ?? ''
  // A sign-up through an invite link: it joins on the confirmation.
  const inviteLinkToken = searchParams?.get('invite_link') ?? null
  // Where the sign-up should return after confirmation (a share or invite).
  const returnPath = authRedirect.signupReturnPath(searchParams?.get('next'))
  const loginPath = authRedirect.loginHref(returnPath)
  const { t, locale } = useI18n()

  // Host-aware wordmark (Vertretbar on vertretbar.net). Resolved after mount
  // so SSR stays neutral; the brief default is the BenGER name on benger hosts.
  const brandName = useSyncExternalStore(
    subscribeNoop,
    getHostBrandName,
    () => 'BenGER',
  )
  const isVtr = useSyncExternalStore(
    subscribeNoop,
    isStudentLockedHost,
    () => false,
  )

  const [status, setStatus] = useState<
    'loading' | 'success' | 'error' | 'info'
  >('loading')
  const [message, setMessage] = useState('')
  const [email, setEmail] = useState('')
  const [confirmedLoginPath, setConfirmedLoginPath] = useState('/login')
  const [resendEmail, setResendEmail] = useState(emailParam)
  const [resendStatus, setResendStatus] = useState<
    'idle' | 'sending' | 'sent' | 'error'
  >('idle')
  const [resendMessage, setResendMessage] = useState('')
  const [inviteTarget, setInviteTarget] = useState<{
    organization_name: string
    group_name: string | null
  } | null>(null)
  // A sign-up through a project share: the project it returns to.
  const shareToken = /^\/shares\/([^/?#]+)\/?$/.exec(returnPath ?? '')?.[1]
  const [shareTitle, setShareTitle] = useState<string | null>(null)

  useEffect(() => {
    if (messageKey === 'registrationSuccess') {
      authRedirect.rememberSignupReturn(returnPath)
    }
  }, [messageKey, returnPath])

  useEffect(() => {
    if (!inviteLinkToken || !messageKey) return
    let cancelled = false
    inviteLinksAPI
      .lookup(inviteLinkToken)
      .then((link) => {
        if (!cancelled) setInviteTarget(link)
      })
      // An ended link: the sign-up stands, the notice is left out.
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [inviteLinkToken, messageKey])

  useEffect(() => {
    if (!shareToken || !messageKey) return
    let cancelled = false
    sharesAPI
      .publicPreview(shareToken)
      .then((preview) => {
        if (!cancelled) setShareTitle(preview.title)
      })
      // An ended or unknown link: the sign-up stands, the notice is left out.
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [shareToken, messageKey])

  // The token this page has already sent for confirmation. The effect below
  // re-runs when `t` or `router` change identity (for instance when an
  // overlay registers its copy); a second confirmation would find the
  // sign-up return path already taken and send the person to plain login.
  const verifiedToken = useRef<string | null>(null)

  useEffect(() => {
    if (!token || verifiedToken.current === token) return
    verifiedToken.current = token

    const verifyEmail = async () => {
      try {
        const response = await fetch('/api/auth/verify-email', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({ token }),
        })

        const data = await response.json()

        if (response.ok) {
          setStatus('success')
          setMessage(t('emailVerification.verifiedDescription'))
          setEmail(data.email || '')
          // Redirect to login after 3 seconds
          const target = authRedirect.loginHref(authRedirect.takeSignupReturn())
          setConfirmedLoginPath(target)
          setTimeout(() => {
            router.push(target)
          }, 3000)
        } else {
          setStatus('error')
          setMessage(data.detail || t('emailVerification.invalidDescription'))
        }
      } catch (error) {
        console.error('Error verifying email:', error)
        setStatus('error')
        setMessage(t('emailVerification.invalidDescription'))
      }
    }

    void verifyEmail()
  }, [token, t, router])

  useEffect(() => {
    if (token) return
    if (messageKey) {
      // This is a redirect after registration with a message key
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: the message follows the URL
      setStatus('info')
      // Translate the message key (e.g., 'registrationSuccess' -> 'emailVerification.registrationSuccess')
      setMessage(t(`emailVerification.${messageKey}`))
    } else {
      setStatus('error')
      setMessage(t('emailVerification.noToken'))
    }
  }, [token, messageKey, t])

  // Always available outside the success state: after a login refused for
  // an unverified address, after signup, and for an invalid or expired link.
  // The API answers the same way whether or not the address has an account.
  const handleResendVerification = async (e: React.FormEvent) => {
    e.preventDefault()
    const address = resendEmail.trim()
    if (!address) return

    setResendStatus('sending')
    setResendMessage('')
    try {
      const response = await fetch('/api/auth/resend-verification', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          email: address,
          language: locale,
        }),
      })

      if (response.ok) {
        setResendStatus('sent')
        setResendMessage(t('emailVerification.resent'))
        return
      }
      const limited = rateLimitMessage(
        response.status,
        t,
        await response.json().catch(() => null),
      )
      setResendStatus('error')
      setResendMessage(limited ?? t('emailVerification.resendFailed'))
    } catch (error) {
      console.error('Error resending verification:', error)
      setResendStatus('error')
      setResendMessage(t('emailVerification.resendFailed'))
    }
  }

  const resendForm = (
    <form
      onSubmit={handleResendVerification}
      className="mt-6 space-y-3 text-left"
      data-testid="verify-email-resend-form"
    >
      <p className="text-sm text-zinc-600 dark:text-zinc-400">
        {t('emailVerification.resendPrompt')}
      </p>
      <label
        htmlFor="resend-email"
        className="block text-sm font-medium text-zinc-900 dark:text-white"
      >
        {t('emailVerification.emailInputLabel')}
      </label>
      <Input
        id="resend-email"
        name="email"
        type="email"
        autoComplete="email"
        required
        value={resendEmail}
        onChange={(e) => setResendEmail(e.target.value)}
        data-testid="verify-email-resend-input"
      />
      <Button
        type="submit"
        variant="filled"
        className="w-full"
        disabled={resendStatus === 'sending' || !resendEmail.trim()}
        data-testid="verify-email-resend-button"
      >
        {resendStatus === 'sending'
          ? t('emailVerification.resending')
          : t('emailVerification.resend')}
      </Button>
      {resendMessage && (
        <p
          role="status"
          className={`text-sm ${
            resendStatus === 'error'
              ? 'text-red-700 dark:text-red-400'
              : 'text-emerald-700 dark:text-emerald-400'
          }`}
          data-testid="verify-email-resend-message"
        >
          {resendMessage}
        </p>
      )}
    </form>
  )

  return (
    <div className="min-h-screen bg-white dark:bg-zinc-900">
      {/* Minimal Header */}
      <header className="relative z-10">
        <nav
          className="mx-auto flex max-w-7xl items-center justify-between p-6 lg:px-8"
          aria-label={t('layout.minimal.globalNav')}
        >
          <div className="flex lg:flex-1">
            <Link href="/" className="-m-1.5 p-1.5">
              <span className="sr-only">{brandName}</span>
              <div className="flex items-center gap-2 text-xl font-bold text-zinc-900 dark:text-white">
                {isVtr ? (
                  <VertretbarMarkIcon className="h-7 w-7 text-emerald-500" />
                ) : (
                  <span className="text-2xl">🤘</span>
                )}
                <span>{brandName}</span>
              </div>
            </Link>
          </div>

          {/* Controls */}
          <div className="flex items-center gap-2">
            <LanguageSwitcher />
            <ThemeToggle />
          </div>
        </nav>
      </header>

      {/* Main Content */}
      <main className="flex min-h-[calc(100vh-80px)] items-center justify-center px-6 py-12 lg:px-8">
        <div className="w-full max-w-md space-y-8">
          {status === 'loading' && (
            <div className="text-center">
              <div className="mx-auto flex h-12 w-12 items-center justify-center">
                <div className="h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
              </div>
              <h2 className="mt-4 text-2xl font-bold text-zinc-900 dark:text-white">
                {t('emailVerification.verifying')}
              </h2>
              <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
                {t('emailVerification.checkInboxDescription')}
              </p>
            </div>
          )}

          {status === 'success' && (
            <div className="text-center">
              <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-100 dark:bg-emerald-900/20">
                <svg
                  className="h-6 w-6 text-emerald-600 dark:text-emerald-400"
                  fill="none"
                  viewBox="0 0 24 24"
                  strokeWidth="1.5"
                  stroke="currentColor"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M4.5 12.75l6 6 9-13.5"
                  />
                </svg>
              </div>
              <h2 className="mt-4 text-2xl font-bold text-zinc-900 dark:text-white">
                {t('emailVerification.verified')}
              </h2>
              <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
                {message}
              </p>
              {email && (
                <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-500">
                  {t('emailVerification.emailLabel')} {email}
                </p>
              )}
              <p className="mt-4 text-sm text-zinc-600 dark:text-zinc-400">
                {t('login.redirecting')}
              </p>
              <div className="mt-6">
                <Link
                  href={confirmedLoginPath}
                  className="inline-flex items-center justify-center gap-2 text-sm font-medium text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
                >
                  ← {t('passwordReset.backToLogin')}
                </Link>
              </div>
            </div>
          )}

          {status === 'info' && (
            <div className="text-center">
              <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-zinc-100 dark:bg-zinc-800">
                <svg
                  className="h-6 w-6 text-zinc-500 dark:text-zinc-400"
                  fill="none"
                  viewBox="0 0 24 24"
                  strokeWidth="1.5"
                  stroke="currentColor"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M21.75 6.75v10.5a2.25 2.25 0 01-2.25 2.25h-15a2.25 2.25 0 01-2.25-2.25V6.75m19.5 0A2.25 2.25 0 0019.5 4.5h-15a2.25 2.25 0 00-2.25 2.25m19.5 0v.243a2.25 2.25 0 01-1.07 1.916l-7.5 4.615a2.25 2.25 0 01-2.36 0L3.32 8.91a2.25 2.25 0 01-1.07-1.916V6.75"
                  />
                </svg>
              </div>
              <h2 className="mt-4 text-2xl font-bold text-zinc-900 dark:text-white">
                {t('emailVerification.checkInbox')}
              </h2>
              <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
                {message}
              </p>
              {inviteTarget && (
                <div
                  className="mt-4 text-left"
                  data-testid="verify-email-invite-link-pending"
                >
                  <Alert variant="info">
                    <p className="text-sm text-zinc-700 dark:text-zinc-300">
                      {t('emailVerification.inviteLinkPending', {
                        target: inviteLinkTargetName(inviteTarget, t),
                      })}
                    </p>
                  </Alert>
                </div>
              )}
              {shareTitle && (
                <div
                  className="mt-4 text-left"
                  data-testid="verify-email-share-pending"
                >
                  <Alert variant="info">
                    <p className="text-sm text-zinc-700 dark:text-zinc-300">
                      {t('emailVerification.shareLinkPending', {
                        title: shareTitle,
                      })}
                    </p>
                  </Alert>
                </div>
              )}
              {resendForm}
              <div className="mt-6">
                <Link
                  href={loginPath}
                  className="inline-flex items-center justify-center gap-2 text-sm font-medium text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
                >
                  ← {t('passwordReset.backToLogin')}
                </Link>
              </div>
            </div>
          )}

          {status === 'error' && (
            <div className="text-center">
              <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-red-100 dark:bg-red-900/20">
                <svg
                  className="h-6 w-6 text-red-600 dark:text-red-400"
                  fill="none"
                  viewBox="0 0 24 24"
                  strokeWidth="1.5"
                  stroke="currentColor"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M6 18L18 6M6 6l12 12"
                  />
                </svg>
              </div>
              <h2 className="mt-4 text-2xl font-bold text-zinc-900 dark:text-white">
                {t('emailVerification.invalid')}
              </h2>
              <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
                {message}
              </p>

              {resendForm}

              <div className="mt-6 space-y-4">
                <div>
                  <Link
                    href="/login"
                    className="inline-flex items-center justify-center gap-2 text-sm font-medium text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
                  >
                    ← {t('passwordReset.backToLogin')}
                  </Link>
                </div>
              </div>
            </div>
          )}
        </div>
      </main>
    </div>
  )
}
