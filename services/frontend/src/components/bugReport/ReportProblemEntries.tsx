'use client'

/**
 * The entry points of "Report a problem", each rendered only while the
 * `bug_reports` flag is on for the viewer:
 *
 * - ReportProblemFooterLink: a link-styled button in the footer's small print.
 * - ReportProblemButton: a button for the error pages.
 *
 * All of them open the dialog BugReportHost renders.
 */

import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'
import { openBugReport, type BugReportSource } from '@/lib/bugReport/store'
import { useFeatureFlag } from '@/lib/featureFlags'
import { BUG_REPORTS } from '@/lib/featureFlags/platformFlags'

export function ReportProblemFooterLink() {
  const { t } = useI18n()
  const enabled = useFeatureFlag(BUG_REPORTS)
  if (!enabled) return null
  return (
    <button
      type="button"
      onClick={() => openBugReport('footer')}
      data-testid="footer-report-problem"
      className="text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-zinc-300"
    >
      {t('bugReport.entry')}
    </button>
  )
}

export function ReportProblemButton({
  source = 'error-page',
}: {
  source?: BugReportSource
}) {
  const { t } = useI18n()
  const enabled = useFeatureFlag(BUG_REPORTS)
  if (!enabled) return null
  return (
    <Button
      type="button"
      variant="outline"
      data-testid="error-report-problem"
      onClick={() => openBugReport(source)}
    >
      {t('bugReport.entry')}
    </Button>
  )
}
