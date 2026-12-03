/**
 * Hint on the projects page for the caller's unfinished wizard drafts
 * (CORE 2.55). Drafts are private and never listed there, so a user who left
 * the wizard would otherwise not find them: one line with the count and the
 * titles, linking to the resume of a single draft (`?draft=<id>`, the same
 * route WizardDraftList's Continue opens) or to the list on /projects/create
 * when there are several. A draft close to its deletion names the date.
 * Shown only where a draft policy is registered and active, like that list
 * (the community edition calls no draft route). Renders nothing while
 * loading, on an error, or when there is no draft.
 */

'use client'

import { useI18n } from '@/contexts/I18nContext'
import {
  wizardDraftsAPI,
  type WizardDraftSummary,
} from '@/lib/api/wizardDrafts'
import { getWizardDraftPolicies } from '@/lib/extensions/wizardDraft'
import { useActiveExtensions } from '@/lib/featureFlags'
import { intlTag } from '@/lib/i18n/locales'
import { DocumentTextIcon } from '@heroicons/react/24/outline'
import Link from 'next/link'
import { useEffect, useState } from 'react'

/** Drafts deleted within this many days name their deletion date. */
export const EXPIRY_WARNING_DAYS = 7
/** Titles named before the rest is summed up as "and N more". */
export const MAX_TITLES = 3

const DAY_MS = 24 * 60 * 60 * 1000

export function WizardDraftHint() {
  const { t, locale } = useI18n()
  const [drafts, setDrafts] = useState<WizardDraftSummary[]>([])
  // When the drafts were loaded: what "close to expiry" is measured from.
  const [loadedAt, setLoadedAt] = useState(0)
  // Re-evaluated when the viewer's active overlays change (they load async).
  useActiveExtensions()
  const policyRegistered = getWizardDraftPolicies().length > 0

  useEffect(() => {
    if (!policyRegistered) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- drop drafts loaded while a policy was active
      setDrafts([])
      return
    }
    let active = true
    wizardDraftsAPI
      .list()
      .then((items) => {
        if (!active) return
        setLoadedAt(Date.now())
        setDrafts(items)
      })
      .catch(() => {
        if (active) setDrafts([])
      })
    return () => {
      active = false
    }
  }, [policyRegistered])

  if (drafts.length === 0) return null

  const expiresAt = (draft: WizardDraftSummary) =>
    draft.expires_at ? Date.parse(draft.expires_at) : NaN
  const nearExpiry = (draft: WizardDraftSummary) => {
    const expires = expiresAt(draft)
    return (
      !Number.isNaN(expires) &&
      expires - loadedAt <= EXPIRY_WARNING_DAYS * DAY_MS
    )
  }
  const label = (draft: WizardDraftSummary) => {
    if (!nearExpiry(draft)) return draft.title
    const date = new Date(expiresAt(draft)).toLocaleDateString(
      intlTag(locale),
      { day: 'numeric', month: 'long' },
    )
    return `${draft.title} (${t('projects.creation.wizard.draft.expiresOn', { date })})`
  }

  // Drafts about to be deleted first (soonest first), then the rest in the
  // API's order (most recently changed first), so a cut never hides them.
  const urgent = drafts
    .filter(nearExpiry)
    .sort((a, b) => expiresAt(a) - expiresAt(b))
  const ordered = [...urgent, ...drafts.filter((d) => !nearExpiry(d))]
  const named = ordered.slice(0, MAX_TITLES).map(label).join(', ')
  const rest = drafts.length - MAX_TITLES

  const single = drafts.length === 1
  const href = single
    ? `/projects/create?draft=${encodeURIComponent(drafts[0].project_id)}`
    : '/projects/create'

  return (
    <div
      className="mb-6 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-2.5 text-sm text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200"
      role="status"
      data-testid="wizard-draft-hint"
    >
      <DocumentTextIcon
        className="mt-0.5 h-4 w-4 shrink-0"
        aria-hidden="true"
      />
      <p className="min-w-0 break-words">
        {single
          ? t('projects.creation.wizard.draft.hintOne')
          : t('projects.creation.wizard.draft.hintMany', {
              count: drafts.length,
            })}
        {': '}
        <span className="font-medium">{named}</span>
        {rest > 0 &&
          ` ${t('projects.creation.wizard.draft.hintMore', { count: rest })}`}
        <span aria-hidden="true">{' · '}</span>
        <Link
          href={href}
          className="font-semibold whitespace-nowrap underline underline-offset-2 hover:text-amber-700 dark:hover:text-amber-100"
          data-testid="wizard-draft-hint-continue"
        >
          {t('projects.creation.wizard.draft.continue')}
        </Link>
      </p>
    </div>
  )
}
