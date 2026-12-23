/**
 * The mark of a submission handed in after the task's access window had
 * closed (`submitted_late`, core 2.135): a warning Badge with a clock and
 * the hand-in date and time in the viewer's language and time zone
 * ("Verspätet abgegeben 23.12.2026, 10:05"), with the full sentence as
 * tooltip and for screen readers. Lecturer surfaces that show a single
 * submission put it next to the submission.
 */

'use client'

import { Badge } from '@/components/shared/Badge'
import { useI18n } from '@/contexts/I18nContext'
import { formatOpeningTime } from '@/utils/projectWindow'
import { ClockIcon } from '@heroicons/react/24/outline'

interface LateSubmissionBadgeProps {
  /** When it was handed in (ISO 8601, the submission's created_at). */
  submittedAt?: string | null
  className?: string
  'data-testid'?: string
}

export function LateSubmissionBadge({
  submittedAt,
  className,
  'data-testid': testId,
}: LateSubmissionBadgeProps) {
  const { t, locale } = useI18n()
  const date = submittedAt ? formatOpeningTime(submittedAt, locale) : null
  const label = date
    ? t('shared.lateSubmission.labelAt', { date })
    : t('shared.lateSubmission.label')
  const sentence = date
    ? t('shared.lateSubmission.sentenceAt', { date })
    : t('shared.lateSubmission.sentence')
  return (
    <Badge
      variant="warning"
      className={
        className ? `whitespace-nowrap ${className}` : 'whitespace-nowrap'
      }
      title={sentence}
      aria-label={sentence}
      data-testid={testId}
    >
      <ClockIcon className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
      {label}
    </Badge>
  )
}
