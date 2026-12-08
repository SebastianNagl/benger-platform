'use client'

import { Badge } from '@/components/shared/Badge'
import { useI18n } from '@/contexts/I18nContext'

/**
 * Marks an evaluation method that a grading on submit never runs
 * (`isMetricImmediateEligible` false: the semantic and factuality metrics
 * and an overlay's teacher-run-only methods). Shown wherever methods are
 * picked or listed while immediate evaluation is on, so the setup says what
 * the worker does.
 */
export function BatchOnlyBadge({ metric }: { metric: string }) {
  const { t } = useI18n()
  return (
    <Badge
      variant="warning"
      title={t('projects.creation.wizard.step7.batchOnlyHint')}
      data-testid={`metric-batch-only-${metric}`}
    >
      {t('projects.creation.wizard.step7.batchOnly')}
    </Badge>
  )
}
