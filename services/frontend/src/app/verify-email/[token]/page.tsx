'use client'

/**
 * The page of the confirmation link in the verification mail. It confirms
 * the address and says what follows: for a sign-up through an invite link,
 * which organization or group the account has now joined.
 */

import { AuthPageFrame } from '@/components/layout/AuthPageFrame'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/shared/Card'
import { useI18n } from '@/contexts/I18nContext'
import { inviteLinkTargetName } from '@/lib/api/inviteLinks'
import { authRedirect } from '@/utils/authRedirect'
import { CheckCircle, Loader2, XCircle } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { useEffect, useRef, useState } from 'react'

interface VerifyTokenPageProps {
  params: Promise<{
    token: string
  }>
}

export default function VerifyTokenPage({ params }: VerifyTokenPageProps) {
  const [isVerifying, setIsVerifying] = useState(true)
  const [isSuccess, setIsSuccess] = useState(false)
  const [message, setMessage] = useState('')
  const [token, setToken] = useState<string | null>(null)
  // What the confirmation joined through invite links (enhanced endpoint).
  const [joins, setJoins] = useState<
    { organization_name: string; group_name: string | null }[]
  >([])
  const [loginPath, setLoginPath] = useState('/login')
  const router = useRouter()
  const { t } = useI18n()
  // The token this page has already sent for confirmation. The effect
  // below re-runs whenever `t` or `router` change identity (for instance
  // when an overlay registers its copy after the first render); a second
  // run would confirm again and find the sign-up return path already taken,
  // sending the person to the plain login page.
  const verifiedToken = useRef<string | null>(null)

  useEffect(() => {
    const getToken = async () => {
      const resolvedParams = await params
      setToken(resolvedParams.token)
    }
    getToken()
  }, [params])

  useEffect(() => {
    if (!token || verifiedToken.current === token) return
    verifiedToken.current = token

    const verifyEmail = async () => {
      try {
        // Try enhanced verification endpoint first
        let response = await fetch(`/api/auth/verify-email-enhanced/${token}`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
        })

        let useEnhanced = true
        let data = await response.json()

        // Fall back to standard endpoint if enhanced is not available
        if (response.status === 403 || response.status === 404) {
          useEnhanced = false
          response = await fetch('/api/auth/verify-email', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({ token }),
          })
          data = await response.json()
        }

        if (response.ok && data.success) {
          const target = authRedirect.loginHref(authRedirect.takeSignupReturn())
          setLoginPath(target)
          setIsSuccess(true)
          if (useEnhanced && Array.isArray(data.invite_link_joins)) {
            setJoins(data.invite_link_joins)
          }

          // Handle different user types
          if (useEnhanced && data.redirect_url) {
            // Enhanced response with redirect URL
            setTimeout(() => {
              router.push(
                data.redirect_url === '/login' ? target : data.redirect_url,
              )
            }, 3000)
          } else if (
            useEnhanced &&
            data.user_type === 'invited' &&
            !data.profile_completed
          ) {
            // Invited user needs profile completion
            setTimeout(() => {
              router.push('/complete-profile')
            }, 3000)
          } else {
            // Standard redirect to login
            setTimeout(() => {
              router.push(target)
            }, 3000)
          }
        } else {
          setIsSuccess(false)
          setMessage(
            data.detail ||
              data.message ||
              t('emailVerification.invalidDescription'),
          )
        }
      } catch (error) {
        setIsSuccess(false)
        setMessage(t('emailVerification.invalidDescription'))
      } finally {
        setIsVerifying(false)
      }
    }

    verifyEmail()
  }, [token, router, t])

  if (isVerifying) {
    return (
      <AuthPageFrame showBackLink={false} contentTestId="verify-token-area">
        <Card>
          <CardHeader className="text-center">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-100 dark:bg-emerald-900/20">
              <Loader2 className="h-6 w-6 animate-spin text-emerald-600 dark:text-emerald-400" />
            </div>
            <CardTitle className="text-2xl font-bold text-zinc-900 dark:text-white">
              {t('emailVerification.verifying')}
            </CardTitle>
            <CardDescription className="text-zinc-600 dark:text-zinc-400">
              {t('emailVerification.checkInboxDescription')}
            </CardDescription>
          </CardHeader>
        </Card>
      </AuthPageFrame>
    )
  }

  return (
    <AuthPageFrame showBackLink={false} contentTestId="verify-token-area">
      <Card>
        <CardHeader className="text-center">
          <div
            className={`mx-auto flex h-12 w-12 items-center justify-center rounded-full ${
              isSuccess
                ? 'bg-emerald-100 dark:bg-emerald-900/20'
                : 'bg-red-100 dark:bg-red-900/20'
            }`}
          >
            {isSuccess ? (
              <CheckCircle className="h-6 w-6 text-emerald-600 dark:text-emerald-400" />
            ) : (
              <XCircle className="h-6 w-6 text-red-600 dark:text-red-400" />
            )}
          </div>
          <CardTitle className="text-2xl font-bold text-zinc-900 dark:text-white">
            {isSuccess
              ? t('emailVerification.verified')
              : t('emailVerification.invalid')}
          </CardTitle>
          <CardDescription className="text-zinc-600 dark:text-zinc-400">
            {isSuccess
              ? t('emailVerification.verifiedDescription')
              : t('emailVerification.invalidDescription')}
          </CardDescription>
        </CardHeader>

        <CardContent className="space-y-4">
          {/* Success reads from the localized title and description above;
                the API's own success text is English, so it is not shown
                again. A failure shows the API's reason. */}
          {!isSuccess && (
            <Alert variant="error">
              <p className="text-sm text-red-700 dark:text-red-400">
                {message}
              </p>
            </Alert>
          )}

          {isSuccess && joins.length > 0 && (
            <div data-testid="verify-token-invite-link-joins">
              <Alert variant="success">
                {joins.map((join, index) => (
                  <p
                    key={index}
                    className="text-sm text-emerald-800 dark:text-emerald-200"
                  >
                    {t('emailVerification.inviteLinkJoined', {
                      target: inviteLinkTargetName(join, t),
                    })}
                  </p>
                ))}
              </Alert>
            </div>
          )}

          {isSuccess ? (
            <div className="text-center text-sm text-zinc-600 dark:text-zinc-400">
              <p>{t('emailVerification.redirectingToLogin')}</p>
              <p className="mt-2">{t('emailVerification.canNowLogIn')}</p>
            </div>
          ) : (
            <div className="text-center text-sm text-zinc-600 dark:text-zinc-400">
              <p>{t('emailVerification.expiredDescription')}</p>
            </div>
          )}
        </CardContent>

        <div className="p-6 pt-0">
          {isSuccess ? (
            <Button
              variant="filled"
              onClick={() => router.push(loginPath)}
              className="w-full"
            >
              {t('passwordReset.backToLogin')}
            </Button>
          ) : (
            <div className="space-y-3">
              <Button
                variant="filled"
                onClick={() =>
                  router.push('/verify-email?messageKey=requestNewLink')
                }
                className="w-full"
              >
                {t('emailVerification.resend')}
              </Button>
              <Button
                onClick={() => router.push('/login')}
                variant="outline"
                className="w-full"
              >
                {t('passwordReset.backToLogin')}
              </Button>
            </div>
          )}
        </div>
      </Card>
    </AuthPageFrame>
  )
}
