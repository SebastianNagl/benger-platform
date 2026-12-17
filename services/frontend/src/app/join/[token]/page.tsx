'use client'

/**
 * Landing page of an invite link (and its QR code): shows which
 * organization or group the link joins and with which role. A signed-in
 * person joins with one click and keeps every membership they already have;
 * a new person creates an account (they join once their address is
 * confirmed), someone with an account signs in and comes back here.
 *
 * A public, standalone route (authRedirect.publicRoutes,
 * ConditionalLayout.standalonePages), so a logged-out visitor lands here
 * instead of on the login page with the link lost. It uses the frame of the
 * login and register pages it leads to (wordmark, language and theme).
 */

import { AuthPageFrame } from '@/components/layout/AuthPageFrame'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { rateLimitMessage } from '@/lib/api/errors'
import {
  inviteLinksAPI,
  inviteLinkUnavailableReason,
  type InviteLinkPublic,
  type InviteLinkUnavailableReason,
} from '@/lib/api/inviteLinks'
import type { OrganizationRole } from '@/lib/api/types'
import { intlTag } from '@/lib/i18n/locales'
import {
  ArrowPathIcon,
  CheckCircleIcon,
  ExclamationTriangleIcon,
  UserPlusIcon,
} from '@heroicons/react/24/outline'
import { useParams, useRouter } from 'next/navigation'
import { useEffect, useRef, useState } from 'react'

const ROLE_LABEL_KEYS: Record<OrganizationRole, string> = {
  ANNOTATOR: 'admin.organizations.roleAnnotator',
  CONTRIBUTOR: 'admin.organizations.roleContributor',
  ORG_ADMIN: 'admin.organizations.roleAdmin',
}

export default function JoinInviteLinkPage() {
  const params = useParams<{ token: string }>()
  const token = params?.token ?? ''
  const router = useRouter()
  const { user, isLoading: authLoading, refreshAuth } = useAuth()
  const { t, locale } = useI18n()

  const [link, setLink] = useState<InviteLinkPublic | null>(null)
  const [loading, setLoading] = useState(true)
  const [unavailable, setUnavailable] =
    useState<InviteLinkUnavailableReason | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  // The lookup was refused by the rate limit: how long to wait, as text.
  const [loadLimited, setLoadLimited] = useState<string | null>(null)
  const [joining, setJoining] = useState(false)
  const [joinError, setJoinError] = useState<string | null>(null)
  const [result, setResult] = useState<'joined' | 'already_member' | null>(null)

  // The lookup runs once per token; it reads `t` only on a refusal.
  const tRef = useRef(t)
  useEffect(() => {
    tRef.current = t
  }, [t])

  useEffect(() => {
    if (!token) return
    let cancelled = false
    setLoading(true)
    inviteLinksAPI
      .lookup(token)
      .then((data) => {
        if (!cancelled) setLink(data)
      })
      .catch((error) => {
        if (cancelled) return
        const reason = inviteLinkUnavailableReason(error)
        if (reason) {
          setUnavailable(reason)
        } else {
          setLoadLimited(rateLimitMessage(error, tRef.current))
          setLoadFailed(true)
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [token])

  const here = `/join/${encodeURIComponent(token)}`
  const roleLabel = (role: OrganizationRole) => t(ROLE_LABEL_KEYS[role])
  const target = link
    ? link.group_name
      ? t('joinLink.targetGroup', {
          group: link.group_name,
          organization: link.organization_name,
        })
      : link.organization_name
    : ''

  const handleJoin = async () => {
    setJoining(true)
    setJoinError(null)
    try {
      const res = await inviteLinksAPI.join(token)
      setResult(res.status)
      await refreshAuth()
    } catch (error: any) {
      const reason = inviteLinkUnavailableReason(error)
      if (reason) {
        setUnavailable(reason)
      } else if (error?.response?.data?.detail?.code === 'membership_removed') {
        setJoinError(t('joinLink.membershipRemoved'))
      } else if (error?.response?.status === 429) {
        // How long to wait comes with the refusal (Retry-After); without it
        // the text says "later", never "a moment".
        setJoinError(rateLimitMessage(error, t) ?? t('joinLink.rateLimited'))
      } else {
        setJoinError(t('joinLink.joinFailed'))
      }
    } finally {
      setJoining(false)
    }
  }

  const frame = (children: React.ReactNode) => (
    <AuthPageFrame width="lg" contentTestId="join-link-area">
      {children}
    </AuthPageFrame>
  )

  if (loading || authLoading) {
    return frame(
      <div className="text-center" data-testid="join-link-loading">
        <ArrowPathIcon className="mx-auto mb-4 h-8 w-8 animate-spin text-zinc-400" />
        <p className="text-zinc-600 dark:text-zinc-400">
          {t('joinLink.loading')}
        </p>
      </div>,
    )
  }

  if (unavailable || loadFailed || !link) {
    const reason = unavailable ?? 'invalid'
    return frame(
      <Card className="p-8 text-center" data-testid="join-link-unavailable">
        <ExclamationTriangleIcon className="mx-auto mb-4 h-12 w-12 text-amber-500" />
        <h1 className="mb-2 text-xl font-semibold text-zinc-900 dark:text-white">
          {loadFailed
            ? t('joinLink.loadFailedTitle')
            : t(`joinLink.unavailable.${reason}.title`)}
        </h1>
        <p
          className="mb-6 text-zinc-600 dark:text-zinc-400"
          data-testid={`join-link-reason-${loadFailed ? 'error' : reason}`}
        >
          {loadFailed
            ? (loadLimited ?? t('joinLink.loadFailedText'))
            : t(`joinLink.unavailable.${reason}.text`)}
        </p>
        <Button onClick={() => router.push('/')} variant="outline">
          {t('joinLink.home')}
        </Button>
      </Card>,
    )
  }

  if (result) {
    return frame(
      <Card className="p-8 text-center" data-testid="join-link-done">
        <CheckCircleIcon className="mx-auto mb-4 h-12 w-12 text-emerald-500" />
        <h1 className="mb-2 text-xl font-semibold text-zinc-900 dark:text-white">
          {result === 'joined'
            ? t('joinLink.joinedTitle', { target })
            : t('joinLink.alreadyMemberTitle', { target })}
        </h1>
        <p className="mb-6 text-zinc-600 dark:text-zinc-400">
          {result === 'joined'
            ? t('joinLink.joinedText')
            : t('joinLink.alreadyMemberText')}
        </p>
        <Button onClick={() => router.push('/dashboard')} variant="filled">
          {t('joinLink.toDashboard')}
        </Button>
      </Card>,
    )
  }

  const isGroupLink = !!link.group_name
  const expires = link.expires_at
    ? new Date(link.expires_at).toLocaleDateString(intlTag(locale), {
        year: 'numeric',
        month: 'long',
        day: 'numeric',
      })
    : null

  return frame(
    <Card className="p-6 sm:p-8" data-testid="join-link-page">
      <div className="mb-6 text-center">
        <UserPlusIcon className="mx-auto mb-3 h-10 w-10 text-emerald-500" />
        <p className="text-sm text-zinc-600 dark:text-zinc-400">
          {t('joinLink.invitedTo')}
        </p>
        <h1
          className="mt-1 text-2xl font-semibold text-zinc-900 dark:text-white"
          data-testid="join-link-target"
        >
          {target}
        </h1>
      </div>

      <dl className="mb-6 space-y-2 text-sm">
        {isGroupLink && link.group_role ? (
          <>
            <div className="flex justify-between gap-4">
              <dt className="text-zinc-600 dark:text-zinc-400">
                {t('joinLink.groupRole')}
              </dt>
              <dd
                className="text-zinc-900 dark:text-white"
                data-testid="join-link-group-role"
              >
                {roleLabel(link.group_role)}
              </dd>
            </div>
            {/* A group link also makes a newcomer a member of the
                organization, with this role. */}
            <div className="flex justify-between gap-4">
              <dt className="text-zinc-600 dark:text-zinc-400">
                {t('joinLink.orgRole')}
              </dt>
              <dd
                className="text-zinc-900 dark:text-white"
                data-testid="join-link-org-role"
              >
                {roleLabel(link.role)}
              </dd>
            </div>
          </>
        ) : (
          <div className="flex justify-between gap-4">
            <dt className="text-zinc-600 dark:text-zinc-400">
              {t('joinLink.role')}
            </dt>
            <dd
              className="text-zinc-900 dark:text-white"
              data-testid="join-link-org-role"
            >
              {roleLabel(link.role)}
            </dd>
          </div>
        )}
        <div className="flex justify-between gap-4">
          <dt className="text-zinc-600 dark:text-zinc-400">
            {expires ? t('joinLink.validUntil') : t('joinLink.validity')}
          </dt>
          <dd
            className="text-zinc-900 dark:text-white"
            data-testid="join-link-validity"
          >
            {expires ?? t('joinLink.noExpiry')}
          </dd>
        </div>
      </dl>

      {joinError && (
        <div className="mb-4" role="alert">
          <Alert variant="error">
            <p className="text-sm text-red-800 dark:text-red-200">
              {joinError}
            </p>
          </Alert>
        </div>
      )}

      {user ? (
        <div className="space-y-3">
          <p className="text-sm text-zinc-600 dark:text-zinc-400">
            {t('joinLink.signedInAs', { email: user.email ?? '' })}
          </p>
          <Button
            onClick={() => void handleJoin()}
            disabled={joining}
            variant="filled"
            className="w-full"
            data-testid="join-link-join"
          >
            {joining ? t('joinLink.joining') : t('joinLink.join')}
          </Button>
        </div>
      ) : (
        <div className="space-y-3">
          <Button
            onClick={() =>
              router.push(`/register?invite_link=${encodeURIComponent(token)}`)
            }
            variant="filled"
            className="w-full"
            data-testid="join-link-register"
          >
            {t('joinLink.createAccount')}
          </Button>
          <p className="text-center text-sm text-zinc-600 dark:text-zinc-400">
            {t('joinLink.haveAccount')}
          </p>
          <Button
            onClick={() =>
              router.push(`/login?next=${encodeURIComponent(here)}`)
            }
            variant="outline"
            className="w-full"
            data-testid="join-link-login"
          >
            {t('joinLink.login')}
          </Button>
        </div>
      )}
    </Card>,
  )
}
