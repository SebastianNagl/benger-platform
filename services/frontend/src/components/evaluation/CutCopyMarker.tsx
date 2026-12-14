'use client'

/**
 * Says that an answer or reference shown is a cut copy: rows graded before
 * the worker kept texts whole store only the first 1,000 characters, and
 * when the full text cannot be read back the copy is what the page shows
 * (the score was computed on the full text). With `onOpen` it offers the
 * full answer (the model's generation).
 */

import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'

interface CutCopyMarkerProps {
  /** Opens the full answer; without it the marker only says it is cut. */
  onOpen?: () => void
  'data-testid'?: string
}

export function CutCopyMarker({
  onOpen,
  'data-testid': testId,
}: CutCopyMarkerProps) {
  const { t } = useI18n()
  return (
    <span
      className="inline-flex flex-wrap items-center gap-2"
      data-testid={testId}
    >
      <Badge variant="warning" title={t('evaluation.cutCopy.hint')}>
        {t('evaluation.cutCopy.label')}
      </Badge>
      {onOpen && (
        <Button
          variant="text"
          onClick={onOpen}
          data-testid={testId ? `${testId}-open` : undefined}
        >
          {t('evaluation.cutCopy.open')}
        </Button>
      )}
    </span>
  )
}
