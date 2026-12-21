/**
 * The note of a locked list entry: a project, exam or task that opens to
 * the viewer later. A warning Badge with a lock and the opening date and
 * time in the viewer's language and time zone ("Opens 22 Dec 2026, 09:00"),
 * with the full sentence as tooltip and for screen readers. Lists show the
 * entry itself greyed out and not linked (`LOCKED_ENTRY_CLASS`, plus
 * `aria-disabled` and no click handler or link).
 */

'use client'

import { Badge } from '@/components/shared/Badge'
import { useI18n } from '@/contexts/I18nContext'
import { formatOpeningTime } from '@/utils/projectWindow'
import { LockClosedIcon } from '@heroicons/react/24/outline'

interface LockedBadgeProps {
  /** When the entry opens (ISO 8601); null when not known. */
  opensAt?: string | null
  className?: string
  'data-testid'?: string
}

export function LockedBadge({
  opensAt,
  className,
  'data-testid': testId,
}: LockedBadgeProps) {
  const { t, locale } = useI18n()
  const date = opensAt ? formatOpeningTime(opensAt, locale) : null
  const label = date
    ? t('shared.locked.opensAt', { date })
    : t('shared.locked.notOpenYet')
  const sentence = date
    ? t('shared.locked.opensAtSentence', { date })
    : t('shared.locked.notOpenYetSentence')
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
      <LockClosedIcon className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
      {label}
    </Badge>
  )
}

/**
 * The class that greys a locked list entry out. The entry also carries
 * `aria-disabled` and has no click handler, link or tab stop.
 */
export const LOCKED_ENTRY_CLASS = 'opacity-60'
