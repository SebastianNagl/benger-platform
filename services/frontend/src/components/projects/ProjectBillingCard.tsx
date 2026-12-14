'use client'

import { useEffect, useState } from 'react'

import { Card } from '@/components/shared/Card'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { organizationsAPI } from '@/lib/api/organizations'
import { useSlot } from '@/lib/extensions/slots'

interface Props {
  // Loosely typed so the card works with the page's ProjectResponse shape
  // without importing it: only id + linked orgs (with the group the project
  // is scoped to there) are read.
  project: {
    id: string
    organizations?: { id: string; name: string; group_id?: string | null }[]
  }
}

type BillingMessage =
  | { kind: 'orgPays'; orgName: string }
  | { kind: 'personalKey' }
  | { kind: 'dependsOnAccess' }

/**
 * "Abrechnung" sidebar card on the project detail page: says whose API key
 * pays for AI evaluations in this project. For a project scoped to a group,
 * the group's effective "who pays" setting decides. Community-edition-safe — it only
 * reads the generic org api-key settings endpoint; the extended edition
 * replaces it with the authoritative line via the `project-billing-extended`
 * slot, which gets the generic line as `fallback`.
 *
 * Fail-closed: the org settings answer members of the org (and superadmins)
 * only, so for anyone else (a participant who joined by share link) the card
 * says the answer depends on the viewer's access without asking; when the
 * request fails all the same, it quietly says the same.
 */
export function ProjectBillingCard({ project }: Props) {
  const { t } = useI18n()
  const { user, organizations } = useAuth()
  const Extra = useSlot('project-billing-extended')
  const [fetched, setFetched] = useState<BillingMessage | null>(null)

  const org = project?.organizations?.[0] ?? null
  const orgId = org?.id ?? null
  const orgName = org?.name ?? ''
  const groupId = org?.group_id ?? null
  // The settings endpoint's own rule: active members of the org and
  // superadmins. The organizations come with the user, so a signed-in user
  // without the org is known not to be a member. This mirrors
  // `_require_org_member` in services/api/routers/org_api_keys.py (with its
  // superadmin bypass), which stays the source of truth: keep the two in sync.
  const mayReadSettings =
    !!orgId &&
    !!user &&
    (user.is_superadmin ||
      (organizations ?? []).some((o) => String(o.id) === String(orgId)))
  // No org attached, or a viewer the settings would refuse: the answer is
  // static, so derive it instead of setting state from the effect (the
  // async org lookup below is the only setter).
  let message: BillingMessage | null = { kind: 'personalKey' }
  if (orgId) {
    if (mayReadSettings) message = fetched
    else message = user ? { kind: 'dependsOnAccess' } : null
  }

  useEffect(() => {
    if (!orgId || !mayReadSettings) return
    let cancelled = false
    const settingsRequest = groupId
      ? organizationsAPI.getOrgApiKeySettings(orgId, groupId)
      : organizationsAPI.getOrgApiKeySettings(orgId)
    settingsRequest
      .then((settings) => {
        if (cancelled) return
        if (settings.require_private_keys === false) {
          setFetched({ kind: 'orgPays', orgName })
        } else {
          setFetched({ kind: 'personalKey' })
        }
      })
      .catch(() => {
        // Non-members can't read org settings — don't guess, don't toast.
        if (!cancelled) setFetched({ kind: 'dependsOnAccess' })
      })
    return () => {
      cancelled = true
    }
  }, [orgId, orgName, groupId, mayReadSettings])

  let line: string | null = null
  if (message?.kind === 'orgPays') {
    line = t('project.billing.orgPays', { org: message.orgName })
  } else if (message?.kind === 'personalKey') {
    line = t('project.billing.personalKey')
  } else if (message?.kind === 'dependsOnAccess') {
    line = t('project.billing.dependsOnAccess')
  }

  return (
    <Card className="p-6" data-testid="project-billing-card">
      <h3 className="mb-6 text-lg font-semibold text-zinc-900 dark:text-white">
        {t('project.billing.title')}
      </h3>
      {/* The line arrives after the card (org settings, the extended
          payer): two lines of room are kept from the start, so the cards
          below do not move when it shows or when the extended line takes
          over from the generic one. */}
      <div className="min-h-10" data-testid="project-billing-line">
        {/* The extended slot knows who really pays (its authoritative line
            replaces the generic one, which it shows as long as it has no
            answer); two lines could contradict each other. */}
        {Extra ? (
          // eslint-disable-next-line react-hooks/static-components -- slot component resolved by useSlot
          <Extra project={project} fallback={line} />
        ) : (
          line && (
            <p className="text-sm text-zinc-500 dark:text-zinc-400">{line}</p>
          )
        )}
      </div>
    </Card>
  )
}
