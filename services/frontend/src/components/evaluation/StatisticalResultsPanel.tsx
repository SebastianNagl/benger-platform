/**
 * Statistical Results Panel Component
 *
 * Displays comprehensive statistical analysis results:
 * - Metric statistics with CI bars
 * - Pairwise comparisons with significance indicators
 * - Effect size badges
 * - Correlation matrix heatmap
 *
 * For an analysis run (the Analyses result type) it shows the run's
 * Inference block (families with adjusted p-values, equivalence tests,
 * MDEs, joint tests), its Fit block (warnings, per-fit summaries) and, for
 * a run that read codes, the Agreement and validity block (the codes with
 * their validations). For metrics, the Agreement and validity block holds
 * the agreement between LLM judges.
 */

'use client'

import { Badge } from '@/components/shared/Badge'
import { Card } from '@/components/shared/Card'
import { LoadingSpinner } from '@/components/shared/LoadingSpinner'
import { useI18n } from '@/contexts/I18nContext'
import type { AnalysisEstimate, AnalysisRun } from '@/lib/api/analysis'
import { sheetNames, type SheetRef } from '@/lib/evaluation/gradingSheets'
import { useFeatureFlag } from '@/lib/featureFlags'
import { VARIANT_EXPERIMENTS } from '@/lib/featureFlags/platformFlags'
import { EMPTY_VALUE, formatDecimal } from '@/lib/i18n/locales'
import {
  CheckCircleIcon,
  InformationCircleIcon,
  XCircleIcon,
} from '@heroicons/react/24/outline'
import {
  JudgeAgreementBlock,
  RunAgreementBlock,
  type JudgeAgreementEntry,
} from './statistics/AgreementValidity'
import {
  AnalysisFitBlock,
  AnalysisInferenceBlock,
} from './statistics/AnalysisStatistics'

interface MetricStatistics {
  mean: number
  median?: number
  std: number
  se?: number // Standard Error = std / sqrt(n)
  min?: number
  max?: number
  ci_lower: number
  ci_upper: number
  n: number
}

interface PairwiseComparison {
  model_a: string
  model_b: string
  metric: string
  ttest_p?: number
  ttest_significant?: boolean
  bootstrap_p?: number
  bootstrap_significant?: boolean
  cohens_d?: number
  cohens_d_interpretation?: string
  cliffs_delta?: number
  cliffs_delta_interpretation?: string
  significant: boolean
}

interface ModelStatistics {
  model_id: string
  model_name?: string
  metrics: Record<string, MetricStatistics>
  sample_count: number
}

interface FieldStatistics {
  field_name: string
  metrics: Record<string, MetricStatistics>
  sample_count: number
}

interface RawScore {
  task_id?: string
  model_id: string
  field_name?: string
  metric: string
  value: number
}

interface CorrelationPairEntry {
  config_a: string
  metric_a: string
  config_b: string
  metric_b: string
  r: number | null
  n: number
  sheets_a: SheetRef[]
  sheets_b: SheetRef[]
  /** Null when a side records no grading sheet. */
  cross_sheet: boolean | null
}

interface StatisticsData {
  aggregation: string
  metrics: Record<string, MetricStatistics>
  /** Per-model statistics (for 'model' aggregation) */
  by_model?: Record<string, ModelStatistics>
  /** Per-field statistics (for 'field' aggregation) */
  by_field?: Record<string, FieldStatistics>
  /** Raw scores (for 'sample' aggregation - box plots) */
  raw_scores?: RawScore[]
  pairwise_comparisons?: PairwiseComparison[]
  correlations?: Record<string, Record<string, number | null>>
  /** `[a][b]`: a method pair behind the matrix cell compares different grading sheets */
  correlation_cross_sheet?: Record<string, Record<string, boolean>>
  /** One correlation per pair of methods, with the grading sheet of each side */
  correlation_pairs?: CorrelationPairEntry[] | null
  /** Bonferroni correction information */
  bonferroni_correction?: {
    applied: boolean
    num_comparisons: number
    original_alpha: number
    corrected_alpha: number
  }
  /** Agreement between LLM judges per `model|config|metric` */
  judge_agreement_by_model_metric?: Record<string, JudgeAgreementEntry> | null
  /** Warnings about data quality or limitations */
  warnings?: string[]
  /** Multi-aggregation results (when multiple levels selected) */
  _multiAggregation?: Record<string, StatisticsData | null>
}

/** Statistical methods that can be selected for display */
type StatisticalMethod =
  | 'ci'
  | 'se'
  | 'std'
  | 'ttest'
  | 'bootstrap'
  | 'cohens_d'
  | 'cliffs_delta'
  | 'correlation'

interface StatisticalResultsPanelProps {
  data: StatisticsData | null
  loading?: boolean
  error?: string | null
  /** Show Bonferroni correction information if available */
  showBonferroniInfo?: boolean
  /** Selected statistical methods to display. If empty, shows all. */
  selectedStatistics?: StatisticalMethod[]
  className?: string
  /** An analysis run and the estimates to show (replaces the metric view). */
  analysis?: {
    run: AnalysisRun
    estimates: readonly AnalysisEstimate[]
  } | null
}

const formatValue = (value: number, locale: string): string => {
  if (value >= 0 && value <= 1) {
    return `${formatDecimal(value * 100, locale, 1)}%`
  }
  return formatDecimal(value, locale, 4)
}

const formatPValue = (p: number, locale: string): string => {
  if (p < 0.001) return `<${formatDecimal(0.001, locale, 3)}`
  if (p < 0.01) return formatDecimal(p, locale, 3)
  return formatDecimal(p, locale, 2)
}

const getSignificanceStars = (p?: number): string => {
  if (!p) return ''
  if (p < 0.001) return '***'
  if (p < 0.01) return '**'
  if (p < 0.05) return '*'
  return ''
}

const getEffectSizeColor = (interpretation?: string): string => {
  switch (interpretation) {
    case 'large':
      return 'bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-300'
    case 'medium':
      return 'bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
    case 'small':
      return 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'
    default:
      return 'bg-zinc-100 text-zinc-800 dark:bg-zinc-700 dark:text-zinc-300'
  }
}

const getCorrelationColor = (value: number | null): string => {
  if (value === null) return 'bg-zinc-100 dark:bg-zinc-800'
  const abs = Math.abs(value)
  if (abs > 0.7) return value > 0 ? 'bg-emerald-500' : 'bg-red-500'
  if (abs > 0.4) return value > 0 ? 'bg-emerald-300' : 'bg-red-300'
  if (abs > 0.2) return value > 0 ? 'bg-emerald-100' : 'bg-red-100'
  return 'bg-zinc-100 dark:bg-zinc-700'
}

export function StatisticalResultsPanel({
  data,
  loading = false,
  error = null,
  showBonferroniInfo = true,
  selectedStatistics = [],
  className = '',
  analysis = null,
}: StatisticalResultsPanelProps) {
  const { t, locale } = useI18n()
  // The Agreement and validity block belongs to variant_experiments.
  const variantExperiments = useFeatureFlag(VARIANT_EXPERIMENTS)

  // Helper to check if a statistic should be shown
  // If no statistics selected, show all (default behavior)
  const showStat = (stat: StatisticalMethod): boolean => {
    if (selectedStatistics.length === 0) return true
    return selectedStatistics.includes(stat)
  }

  // Check if any significance tests are selected
  const showSignificanceTests = showStat('ttest') || showStat('bootstrap')
  // Check if any effect size metrics are selected
  const showEffectSizes = showStat('cohens_d') || showStat('cliffs_delta')
  if (loading) {
    return (
      <Card className={`p-6 ${className}`}>
        <div className="flex items-center justify-center py-8">
          <LoadingSpinner />
          <span className="ml-2 text-zinc-500">
            {t('evaluation.statisticalResults.computingStatistics')}
          </span>
        </div>
      </Card>
    )
  }

  if (error) {
    return (
      <Card className={`p-6 ${className}`}>
        <div className="py-8 text-center">
          <XCircleIcon className="mx-auto h-12 w-12 text-red-500" />
          <p className="mt-2 text-red-600 dark:text-red-400">{error}</p>
        </div>
      </Card>
    )
  }

  if (analysis) {
    return (
      <div
        className={`space-y-6 ${className}`}
        data-testid="analysis-statistics"
      >
        <AnalysisInferenceBlock estimates={analysis.estimates} />
        <AnalysisFitBlock run={analysis.run} />
        <RunAgreementBlock run={analysis.run} />
      </div>
    )
  }

  if (!data) {
    return (
      <Card className={`p-6 ${className}`}>
        <div className="py-8 text-center text-zinc-500 dark:text-zinc-400">
          <InformationCircleIcon className="mx-auto mb-2 h-12 w-12" />
          <p>{t('evaluation.statisticalResults.selectMetricsPrompt')}</p>
        </div>
      </Card>
    )
  }

  const metricNames = Object.keys(data.metrics)
  // Pairs of methods with a grading sheet on a side: the matrix pools the
  // same-sheet methods of one metric, these name the sheet of each and keep
  // the cross-sheet pairs the matrix leaves out.
  const sheetPairs = (data.correlation_pairs ?? []).filter(
    (pair) => pair.sheets_a.length > 0 || pair.sheets_b.length > 0,
  )
  const hasCrossSheetCell = Object.values(
    data.correlation_cross_sheet ?? {},
  ).some((row) => Object.values(row).some(Boolean))
  const hasModelBreakdown =
    data.by_model && Object.keys(data.by_model).length > 0
  const hasFieldBreakdown =
    data.by_field && Object.keys(data.by_field).length > 0

  return (
    <div className={`space-y-6 ${className}`}>
      {/* Warnings */}
      {data.warnings && data.warnings.length > 0 && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-4 dark:border-amber-800 dark:bg-amber-900/20">
          <div className="flex items-start gap-3">
            <InformationCircleIcon className="h-5 w-5 shrink-0 text-amber-600 dark:text-amber-400" />
            <div className="space-y-1">
              {data.warnings.map((warning, idx) => (
                <p
                  key={idx}
                  className="text-sm text-amber-700 dark:text-amber-300"
                >
                  {warning}
                </p>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Aggregation Level Indicator */}
      <div className="flex items-center gap-2 text-sm text-zinc-500 dark:text-zinc-400">
        <span>{t('evaluation.statisticalResults.aggregation')}:</span>
        <Badge className="bg-emerald-100 text-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-300">
          {data.aggregation}
        </Badge>
      </div>

      {/* Per-Model Statistics (for 'model' aggregation) */}
      {hasModelBreakdown && (
        <Card className="p-6">
          <h3 className="mb-4 text-lg font-semibold dark:text-white">
            {t('evaluation.statisticalResults.perModelStatistics')}
          </h3>
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-zinc-200 dark:divide-zinc-700">
              <thead>
                <tr>
                  <th className="px-4 py-2 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                    {t('evaluation.statisticalResults.model')}
                  </th>
                  {metricNames.map((metric) => (
                    <th
                      key={metric}
                      className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                    >
                      {metric}
                    </th>
                  ))}
                  <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                    {t('evaluation.statisticalResults.n')}
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-200 dark:divide-zinc-700">
                {Object.entries(data.by_model!).map(([modelId, modelStats]) => (
                  <tr
                    key={modelId}
                    className="hover:bg-zinc-50 dark:hover:bg-zinc-800"
                  >
                    <td className="px-4 py-3 text-sm font-medium text-zinc-900 dark:text-zinc-100">
                      {modelStats.model_name || modelId}
                    </td>
                    {metricNames.map((metric) => {
                      const stats = modelStats.metrics[metric]
                      return (
                        <td
                          key={metric}
                          className="px-4 py-3 text-right font-mono text-sm text-zinc-700 dark:text-zinc-300"
                        >
                          {stats ? (
                            <div
                              title={
                                showStat('ci')
                                  ? `CI: [${formatValue(stats.ci_lower, locale)}, ${formatValue(stats.ci_upper, locale)}]`
                                  : undefined
                              }
                            >
                              <span>{formatValue(stats.mean, locale)}</span>
                              {showStat('se') && stats.se !== undefined && (
                                <span className="ml-1 text-xs text-zinc-400">
                                  ±{formatDecimal(stats.se, locale, 3)}
                                </span>
                              )}
                            </div>
                          ) : (
                            '—'
                          )}
                        </td>
                      )
                    })}
                    <td className="px-4 py-3 text-right text-sm text-zinc-600 dark:text-zinc-400">
                      {modelStats.sample_count}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* Per-Field Statistics (for 'field' aggregation) */}
      {hasFieldBreakdown && (
        <Card className="p-6">
          <h3 className="mb-4 text-lg font-semibold dark:text-white">
            {t('evaluation.statisticalResults.perFieldStatistics')}
          </h3>
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-zinc-200 dark:divide-zinc-700">
              <thead>
                <tr>
                  <th className="px-4 py-2 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                    {t('evaluation.statisticalResults.field')}
                  </th>
                  {metricNames.map((metric) => (
                    <th
                      key={metric}
                      className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                    >
                      {metric}
                    </th>
                  ))}
                  <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                    {t('evaluation.statisticalResults.n')}
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-200 dark:divide-zinc-700">
                {Object.entries(data.by_field!).map(
                  ([fieldName, fieldStats]) => (
                    <tr
                      key={fieldName}
                      className="hover:bg-zinc-50 dark:hover:bg-zinc-800"
                    >
                      <td
                        className="max-w-xs truncate px-4 py-3 text-sm font-medium text-zinc-900 dark:text-zinc-100"
                        title={fieldName}
                      >
                        {fieldName}
                      </td>
                      {metricNames.map((metric) => {
                        const stats = fieldStats.metrics[metric]
                        return (
                          <td
                            key={metric}
                            className="px-4 py-3 text-right font-mono text-sm text-zinc-700 dark:text-zinc-300"
                          >
                            {stats ? (
                              <div
                                title={
                                  showStat('ci')
                                    ? `CI: [${formatValue(stats.ci_lower, locale)}, ${formatValue(stats.ci_upper, locale)}]`
                                    : undefined
                                }
                              >
                                <span>{formatValue(stats.mean, locale)}</span>
                                {showStat('se') && stats.se !== undefined && (
                                  <span className="ml-1 text-xs text-zinc-400">
                                    ±{formatDecimal(stats.se, locale, 3)}
                                  </span>
                                )}
                              </div>
                            ) : (
                              '—'
                            )}
                          </td>
                        )
                      })}
                      <td className="px-4 py-3 text-right text-sm text-zinc-600 dark:text-zinc-400">
                        {fieldStats.sample_count}
                      </td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* Overall Metric Statistics */}
      <Card className="p-6">
        <h3 className="mb-4 text-lg font-semibold dark:text-white">
          {hasModelBreakdown || hasFieldBreakdown
            ? t('evaluation.statisticalResults.overallStatistics')
            : t('evaluation.statisticalResults.metricStatistics')}
        </h3>
        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-zinc-200 dark:divide-zinc-700">
            <thead>
              <tr>
                <th className="px-4 py-2 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                  {t('evaluation.statisticalResults.metric')}
                </th>
                <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                  {t('evaluation.statisticalResults.mean')}
                </th>
                {showStat('ci') && (
                  <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                    {t('evaluation.statisticalResults.ci95')}
                  </th>
                )}
                <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                  {t('evaluation.statisticalResults.std')}
                </th>
                {showStat('se') && (
                  <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                    {t('evaluation.statisticalResults.se')}
                  </th>
                )}
                <th className="px-4 py-2 text-right text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                  {t('evaluation.statisticalResults.n')}
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-200 dark:divide-zinc-700">
              {metricNames.map((metric) => {
                const stats = data.metrics[metric]
                return (
                  <tr
                    key={metric}
                    className="hover:bg-zinc-50 dark:hover:bg-zinc-800"
                  >
                    <td className="px-4 py-3 text-sm font-medium text-zinc-900 dark:text-zinc-100">
                      {metric}
                    </td>
                    <td className="px-4 py-3 text-right font-mono text-sm text-zinc-700 dark:text-zinc-300">
                      {formatValue(stats.mean, locale)}
                    </td>
                    {showStat('ci') && (
                      <td className="px-4 py-3 text-right font-mono text-sm text-zinc-600 dark:text-zinc-400">
                        [{formatValue(stats.ci_lower, locale)},{' '}
                        {formatValue(stats.ci_upper, locale)}]
                      </td>
                    )}
                    <td className="px-4 py-3 text-right font-mono text-sm text-zinc-600 dark:text-zinc-400">
                      {formatDecimal(stats.std, locale, 4)}
                    </td>
                    {showStat('se') && (
                      <td className="px-4 py-3 text-right font-mono text-sm text-zinc-600 dark:text-zinc-400">
                        {stats.se !== undefined
                          ? formatDecimal(stats.se, locale, 4)
                          : '—'}
                      </td>
                    )}
                    <td className="px-4 py-3 text-right text-sm text-zinc-600 dark:text-zinc-400">
                      {stats.n}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Pairwise Comparisons - only show if significance tests or effect sizes are selected */}
      {showSignificanceTests &&
        data.pairwise_comparisons &&
        data.pairwise_comparisons.length > 0 && (
          <Card className="p-6">
            <div className="mb-4 flex items-start justify-between">
              <h3 className="text-lg font-semibold dark:text-white">
                {t('evaluation.statisticalResults.pairwiseComparisons')}
              </h3>

              {/* Bonferroni Correction Indicator */}
              {showBonferroniInfo && data.bonferroni_correction && (
                <div
                  className={`flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs ${
                    data.bonferroni_correction.applied
                      ? 'border border-zinc-200 bg-zinc-50 text-zinc-700 dark:border-zinc-700 dark:bg-zinc-800/50 dark:text-zinc-300'
                      : 'border border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-300'
                  }`}
                >
                  <InformationCircleIcon className="h-4 w-4" />
                  <div>
                    {data.bonferroni_correction.applied ? (
                      <>
                        <span className="font-medium">
                          {t(
                            'evaluation.statisticalResults.bonferroniCorrected',
                          )}
                        </span>
                        <span className="ml-1 text-zinc-500 dark:text-zinc-400">
                          (
                          {t('evaluation.statisticalResults.comparisonsAlpha', {
                            count: data.bonferroni_correction.num_comparisons,
                            alpha: formatDecimal(
                              data.bonferroni_correction.corrected_alpha,
                              locale,
                              4,
                            ),
                          })}
                          )
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="font-medium">
                          {t(
                            'evaluation.statisticalResults.multipleComparisons',
                          )}
                        </span>
                        <span className="ml-1 text-zinc-500 dark:text-zinc-400">
                          (
                          {t(
                            'evaluation.statisticalResults.testsUncorrectedAlpha',
                            {
                              count: data.bonferroni_correction.num_comparisons,
                              alpha: data.bonferroni_correction.original_alpha,
                            },
                          )}
                          )
                        </span>
                      </>
                    )}
                  </div>
                </div>
              )}

              {/* Auto-detect multiple comparisons warning if no bonferroni_correction data */}
              {showBonferroniInfo &&
                !data.bonferroni_correction &&
                data.pairwise_comparisons.length > 1 && (
                  <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-1.5 text-xs text-amber-700 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-300">
                    <InformationCircleIcon className="h-4 w-4" />
                    <span>
                      {t('evaluation.statisticalResults.considerBonferroni', {
                        count: data.pairwise_comparisons.length,
                      })}
                    </span>
                  </div>
                )}
            </div>

            <div className="mb-3 text-xs text-zinc-500">
              * p&lt;0.05, ** p&lt;0.01, *** p&lt;0.001
            </div>
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-zinc-200 dark:divide-zinc-700">
                <thead>
                  <tr>
                    <th className="px-3 py-2 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                      {t('evaluation.statisticalResults.modelA')}
                    </th>
                    <th className="px-3 py-2 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                      {t('evaluation.statisticalResults.modelB')}
                    </th>
                    <th className="px-3 py-2 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                      {t('evaluation.statisticalResults.metric')}
                    </th>
                    <th className="px-3 py-2 text-center text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                      {t('evaluation.statisticalResults.pValue')}
                    </th>
                    {showEffectSizes && (
                      <th className="px-3 py-2 text-center text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                        {t('evaluation.statisticalResults.effectSize')}
                      </th>
                    )}
                    <th className="px-3 py-2 text-center text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                      {t('evaluation.statisticalResults.significant')}
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-200 dark:divide-zinc-700">
                  {data.pairwise_comparisons.map((comp, idx) => (
                    <tr
                      key={idx}
                      className="hover:bg-zinc-50 dark:hover:bg-zinc-800"
                    >
                      <td className="px-3 py-2 text-sm text-zinc-900 dark:text-zinc-100">
                        {comp.model_a}
                      </td>
                      <td className="px-3 py-2 text-sm text-zinc-900 dark:text-zinc-100">
                        {comp.model_b}
                      </td>
                      <td className="px-3 py-2 text-sm text-zinc-700 dark:text-zinc-300">
                        {comp.metric}
                      </td>
                      <td className="px-3 py-2 text-center font-mono text-sm">
                        {comp.ttest_p !== undefined && (
                          <span className="text-zinc-700 dark:text-zinc-300">
                            {formatPValue(comp.ttest_p, locale)}
                            <sup className="ml-0.5 font-bold text-emerald-600">
                              {getSignificanceStars(comp.ttest_p)}
                            </sup>
                          </span>
                        )}
                      </td>
                      {showEffectSizes && (
                        <td className="px-3 py-2 text-center">
                          {comp.cohens_d !== undefined && (
                            <Badge
                              className={`text-xs ${getEffectSizeColor(comp.cohens_d_interpretation)}`}
                            >
                              d={formatDecimal(comp.cohens_d, locale, 2)} (
                              {comp.cohens_d_interpretation})
                            </Badge>
                          )}
                        </td>
                      )}
                      <td className="px-3 py-2 text-center">
                        {comp.significant ? (
                          <CheckCircleIcon className="mx-auto h-5 w-5 text-emerald-500" />
                        ) : (
                          <XCircleIcon className="mx-auto h-5 w-5 text-zinc-400" />
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        )}

      {/* Correlation Matrix - only show if correlation is selected */}
      {showStat('correlation') &&
        data.correlations &&
        Object.keys(data.correlations).length > 0 && (
          <Card className="p-6">
            <h3 className="mb-4 text-lg font-semibold dark:text-white">
              {t('evaluation.statisticalResults.correlationMatrix')}
            </h3>
            <div className="overflow-x-auto">
              <table className="min-w-full">
                <thead>
                  <tr>
                    <th className="px-2 py-2 text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"></th>
                    {metricNames.map((metric) => (
                      <th
                        key={metric}
                        className="px-2 py-2 text-center text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                        style={{
                          writingMode: 'vertical-rl',
                          transform: 'rotate(180deg)',
                        }}
                      >
                        {metric}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {metricNames.map((metricA) => (
                    <tr key={metricA}>
                      <td className="px-2 py-2 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                        {metricA}
                      </td>
                      {metricNames.map((metricB) => {
                        const value =
                          data.correlations?.[metricA]?.[metricB] ?? null
                        const crossSheet =
                          data.correlation_cross_sheet?.[metricA]?.[metricB] ===
                          true
                        return (
                          <td
                            key={metricB}
                            className={`px-2 py-2 text-center font-mono text-xs ${getCorrelationColor(value)}`}
                            title={
                              value !== null
                                ? `r = ${formatDecimal(value, locale, 3)}${
                                    crossSheet
                                      ? `. ${t('evaluation.statisticalResults.crossSheetCell')}`
                                      : ''
                                  }`
                                : crossSheet
                                  ? t(
                                      'evaluation.statisticalResults.crossSheetEmptyCell',
                                    )
                                  : EMPTY_VALUE
                            }
                            data-cross-sheet={crossSheet ? 'true' : undefined}
                          >
                            {value !== null
                              ? formatDecimal(value, locale, 2)
                              : '-'}
                            {crossSheet ? '*' : ''}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="mt-3 flex items-center gap-4 text-xs text-zinc-500">
              <div className="flex items-center gap-1">
                <div className="h-3 w-3 rounded bg-emerald-500" />
                <span>{t('evaluation.statisticalResults.strongPositive')}</span>
              </div>
              <div className="flex items-center gap-1">
                <div className="h-3 w-3 rounded bg-red-500" />
                <span>{t('evaluation.statisticalResults.strongNegative')}</span>
              </div>
              <div className="flex items-center gap-1">
                <div className="h-3 w-3 rounded bg-zinc-200 dark:bg-zinc-700" />
                <span>{t('evaluation.statisticalResults.weakNone')}</span>
              </div>
            </div>
            {hasCrossSheetCell && (
              <p
                className="mt-2 text-xs text-amber-700 dark:text-amber-300"
                data-testid="correlation-cross-sheet-note"
              >
                {t('evaluation.statisticalResults.crossSheetNote')}
              </p>
            )}
          </Card>
        )}

      {/* Correlation per pair of methods, each side with its grading sheet */}
      {showStat('correlation') && sheetPairs.length > 0 && (
        <Card className="p-6" data-testid="correlation-pairs">
          <h3 className="mb-1 text-lg font-semibold dark:text-white">
            {t('evaluation.statisticalResults.correlationPairsTitle')}
          </h3>
          <p className="mb-4 text-sm text-zinc-600 dark:text-zinc-400">
            {t('evaluation.statisticalResults.correlationPairsDescription')}
          </p>
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400">
                  <th className="px-2 py-2">
                    {t('evaluation.statisticalResults.pairMethods')}
                  </th>
                  <th className="px-2 py-2">
                    {t('evaluation.statisticalResults.pairSheets')}
                  </th>
                  <th className="px-2 py-2 text-right">r</th>
                  <th className="px-2 py-2 text-right">
                    {t('evaluation.statisticalResults.pairMatched')}
                  </th>
                </tr>
              </thead>
              <tbody>
                {sheetPairs.map((pair) => (
                  <tr
                    key={`${pair.config_a}|${pair.metric_a}|${pair.config_b}|${pair.metric_b}`}
                    className="border-t border-zinc-100 dark:border-zinc-800"
                    data-testid="correlation-pair-row"
                  >
                    <td className="px-2 py-2 font-mono text-xs [overflow-wrap:anywhere]">
                      {pair.metric_a} ({pair.config_a}) / {pair.metric_b} (
                      {pair.config_b})
                    </td>
                    <td className="px-2 py-2 text-xs">
                      <div>{sheetNames(pair.sheets_a, t)}</div>
                      <div>{sheetNames(pair.sheets_b, t)}</div>
                      {pair.cross_sheet !== null && (
                        <Badge
                          variant={pair.cross_sheet ? 'warning' : 'default'}
                          className="mt-1"
                        >
                          {pair.cross_sheet
                            ? t('gradingSheet.crossSheet')
                            : t('gradingSheet.sameSheet')}
                        </Badge>
                      )}
                    </td>
                    <td className="px-2 py-2 text-right font-mono">
                      {pair.r === null ? '-' : formatDecimal(pair.r, locale, 2)}
                    </td>
                    <td className="px-2 py-2 text-right tabular-nums">
                      {pair.n}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {variantExperiments && (
        <JudgeAgreementBlock agreement={data.judge_agreement_by_model_metric} />
      )}
    </div>
  )
}
