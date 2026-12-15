'use client'

import { InboxStackIcon } from '@heroicons/react/24/outline'
import Link from 'next/link'

import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useFeatureFlag } from '@/lib/featureFlags'
import { BUG_REPORTS } from '@/lib/featureFlags/platformFlags'

interface Props {
  /** Called when the link is followed so the host can close its dropdown. */
  onNavigate?: () => void
}

/**
 * "Problem reports" row of the account dropdown (AuthButton): the
 * superadmins' way to /admin/bug-reports while the `bug_reports` flag is on.
 * Reporting itself lives in the footer and on the error pages.
 */
export function BugReportsMenuEntry(props: Props) {
  const { user } = useAuth()
  if (!user?.is_superadmin) return null
  return <FlaggedEntry {...props} />
}

function FlaggedEntry({ onNavigate }: Props) {
  const { t } = useI18n()
  const enabled = useFeatureFlag(BUG_REPORTS)
  if (!enabled) return null
  return (
    <Link
      href="/admin/bug-reports"
      onClick={onNavigate}
      data-testid="auth-menu-bug-reports"
      className="flex items-center px-4 py-2 text-sm text-zinc-700 hover:bg-zinc-100 dark:text-zinc-300 dark:hover:bg-zinc-700"
    >
      <InboxStackIcon className="mr-3 h-4 w-4 shrink-0" />
      {t('bugReport.admin.menu')}
    </Link>
  )
}

export default BugReportsMenuEntry
