/**
 * MetricStep — wizard step 1 (metric selection).
 *
 * Extracted from EvaluationBuilder.tsx `renderWizardStep()` (`case 'metric'`).
 */

'use client'

import { BatchOnlyBadge } from '@/components/evaluation/BatchOnlyBadge'
import { ItemGroup } from '@/components/shared/ItemGroup'
import { useI18n } from '@/contexts/I18nContext'
import {
  getGroupedMetrics,
  getMetricDefinitions,
  isMetricImmediateEligible,
  metricDescription,
  metricDisplayName,
  metricGroupDescription,
  metricGroupLabel,
} from '@/lib/api/evaluation-types'
import { useFeatureFlagMap } from '@/lib/featureFlags'
import { useEffect, useRef } from 'react'

export interface MetricStepProps {
  /** Currently selected metric id (from `newEvaluation.metric`). */
  selectedMetric: string
  /** Selects a metric (wizard's `handleMetricSelect`). */
  onSelectMetric: (metric: string) => void
  /** The project grades on submit: methods that never run then are marked
   * "batch only". */
  immediateEvaluation?: boolean
}

export function MetricStep({
  selectedMetric,
  onSelectMetric,
  immediateEvaluation = false,
}: MetricStepProps) {
  const { t } = useI18n()
  // A metric of a feature flag the viewer has off is not offered.
  const flags = useFeatureFlagMap()
  // On opening, show the chosen metric even when its group sits further down.
  const selectedRef = useRef<HTMLButtonElement | null>(null)
  useEffect(() => {
    selectedRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [])

  return (
    <div className="space-y-4">
      <h4 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
        {t('evaluationBuilder.steps.metric.title')}
      </h4>
      <p className="text-xs text-zinc-500">
        {t('evaluationBuilder.steps.metric.description')}
      </p>
      {/* The dialog body scrolls, so the groups get the full width: two
          columns from lg up. */}
      <div className="grid grid-cols-1 items-start gap-3 lg:grid-cols-2">
        {getGroupedMetrics(flags).map((group) => (
          <ItemGroup key={group.name} className="p-3">
            <h5 className="mb-2 text-xs font-medium text-zinc-700 dark:text-zinc-300">
              {metricGroupLabel(group, t)}
            </h5>
            <p className="mb-2 text-xs text-zinc-500">
              {metricGroupDescription(group, t)}
            </p>
            <div className="space-y-1">
              {group.metrics.map((metric) => {
                const def = getMetricDefinitions()[metric]
                if (!def) return null
                const isSelected = selectedMetric === metric

                return (
                  <button
                    key={metric}
                    ref={isSelected ? selectedRef : undefined}
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => onSelectMetric(metric)}
                    data-testid={`metric-button-${metric}`}
                    className={`flex w-full items-center justify-between rounded px-2 py-1.5 text-left transition-colors ${
                      isSelected
                        ? 'bg-emerald-100 text-emerald-900 dark:bg-emerald-900/40 dark:text-emerald-100'
                        : 'hover:bg-zinc-100 dark:hover:bg-zinc-800'
                    }`}
                  >
                    <span className="flex items-center gap-2">
                      <span
                        className="text-sm"
                        title={metricDescription(def, t)}
                      >
                        {metricDisplayName(def, t)}
                      </span>
                      {immediateEvaluation &&
                        !isMetricImmediateEligible(metric) && (
                          <BatchOnlyBadge metric={metric} />
                        )}
                    </span>
                    {isSelected && (
                      <svg
                        className="h-4 w-4 text-emerald-600 dark:text-emerald-400"
                        fill="currentColor"
                        viewBox="0 0 20 20"
                      >
                        <path
                          fillRule="evenodd"
                          d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z"
                          clipRule="evenodd"
                        />
                      </svg>
                    )}
                  </button>
                )
              })}
            </div>
          </ItemGroup>
        ))}
      </div>
    </div>
  )
}
