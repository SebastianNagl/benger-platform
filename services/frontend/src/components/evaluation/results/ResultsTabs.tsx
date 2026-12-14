/**
 * ResultsTabs — the per-tab content panels of the result-details modal
 * (annotation / generation / evaluation). Pure presentational block
 * extracted verbatim from EvaluationResults.tsx's `ResultDetailsModal`.
 *
 * The tab *bar* stays in the modal (it owns `activeTab` and sits in the
 * modal header region); this component renders the *body* for the active
 * tab. Output is byte-identical to the inline version — moving this JSX
 * into a child that renders the same markup must not change anything the
 * tests assert on.
 */

'use client'

import { TruncatedAnswerNotice } from '@/components/generation/GenerationOutcome'
import { GenerationReasoning } from '@/components/generation/GenerationReasoning'
import { Card } from '@/components/shared/Card'
import { Collapsible } from '@/components/shared/Collapsible'
import { ExpandableText } from '@/components/shared/ExpandableText'
import { ItemGroup } from '@/components/shared/ItemGroup'
import { LoadingSpinner } from '@/components/shared/LoadingSpinner'
import { useI18n } from '@/contexts/I18nContext'
import { isFeedbackOnlyResult } from '@/lib/evaluation/feedbackOnly'
import { getMetricDetail } from '@/lib/extensions/metricRenderers'
import { EMPTY_VALUE, formatDecimal, intlTag } from '@/lib/i18n/locales'
import { CutCopyMarker } from '../CutCopyMarker'

import type {
  AnnotationData,
  EvaluationDetailData,
  GenerationData,
} from './types'

interface ResultsTabsProps {
  activeTab: 'annotation' | 'generation' | 'evaluation'
  annotationData: AnnotationData | null
  generationData: GenerationData | null
  evaluationData: EvaluationDetailData | null
  annotationLoading: boolean
  generationLoading: boolean
  evaluationLoading: boolean
  selectedStructureIndex: number
  setSelectedStructureIndex: (index: number) => void
  /** Filters Evaluation Results tab to rows for this metric only. */
  selectedMetricName?: string | null
  /** Opens the cell's full generation (its "Generierte Antwort" tab). */
  onOpenGeneration?: () => void
}

// Format metric value for display
// A stored reference or prediction as text: a string as it is, a
// structured value as indented JSON.
const sampleText = (value: unknown): string =>
  typeof value === 'string' ? value : (JSON.stringify(value, null, 2) ?? '')

const formatMetricValue = (value: any, locale: string): string => {
  if (value === null || value === undefined) {
    return EMPTY_VALUE
  }
  if (typeof value === 'number') {
    // Whole numbers (grade points, counts) without decimals: in German
    // "14,000" reads as fourteen thousand.
    return formatDecimal(value, locale, Number.isInteger(value) ? 0 : 3)
  }
  if (typeof value === 'string') {
    return value
  }
  return JSON.stringify(value)
}

/** A metric's standard result: its score, an error and how it was computed. */
type ResultBlob = {
  value?: unknown
  error?: unknown
  details?: Record<string, unknown> | null
}

const resultBlob = (value: unknown): ResultBlob | null =>
  value !== null &&
  typeof value === 'object' &&
  !Array.isArray(value) &&
  'value' in value
    ? (value as ResultBlob)
    : null

/** A row failed when it carries an error, on the row or in a metric's result. */
const hasError = (result: {
  error_message?: string | null
  metrics?: Record<string, unknown> | null
}): boolean =>
  !!result.error_message ||
  Object.values(result.metrics ?? {}).some(
    (value) => !!resultBlob(value)?.error,
  )

export function ResultsTabs({
  activeTab,
  annotationData,
  generationData,
  evaluationData,
  annotationLoading,
  generationLoading,
  evaluationLoading,
  selectedStructureIndex,
  setSelectedStructureIndex,
  selectedMetricName = null,
  onOpenGeneration,
}: ResultsTabsProps) {
  const { t, locale } = useI18n()

  return (
    <>
      {activeTab === 'annotation' ? (
        // Annotation Result Tab
        annotationLoading ? (
          <div className="flex items-center justify-center py-12">
            <LoadingSpinner />
          </div>
        ) : annotationData && annotationData.length > 0 ? (
          <div className="space-y-6">
            {annotationData.map((annotation, annIndex) => (
              <Card key={annotation.id} className="p-4">
                {/* Annotation Header */}
                <div className="mb-4 flex items-center justify-between">
                  <div className="flex items-center gap-3">
                    <span
                      className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                        annotation.ground_truth
                          ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/20 dark:text-emerald-400'
                          : 'bg-zinc-100 text-zinc-800 dark:bg-zinc-800 dark:text-zinc-300'
                      }`}
                    >
                      {annotation.ground_truth
                        ? t('evaluation.multiFieldResults.groundTruth')
                        : t('evaluation.multiFieldResults.annotation')}
                    </span>
                    <span className="text-sm text-zinc-600 dark:text-zinc-400">
                      {t('evaluation.multiFieldResults.annotator')}:{' '}
                      {annotation.completed_by}
                    </span>
                  </div>
                  <span className="text-xs text-zinc-500 dark:text-zinc-400">
                    {new Date(annotation.created_at).toLocaleString(
                      intlTag(locale),
                    )}
                  </span>
                </div>

                {/* Annotation Results */}
                {annotation.result && annotation.result.length > 0 ? (
                  <div className="space-y-3">
                    {annotation.result.map((res, resIndex) => (
                      <div
                        key={resIndex}
                        className="rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800"
                      >
                        <div className="mb-1 flex items-center gap-2">
                          <span className="text-xs font-medium text-zinc-500 dark:text-zinc-400">
                            {res.from_name}
                          </span>
                          <span className="text-xs text-zinc-400 dark:text-zinc-500">
                            ({res.type})
                          </span>
                        </div>
                        <div className="text-sm text-zinc-900 dark:text-white">
                          {typeof res.value === 'string' ? (
                            <p className="whitespace-pre-wrap">{res.value}</p>
                          ) : (
                            <pre className="text-xs whitespace-pre-wrap">
                              {JSON.stringify(res.value, null, 2)}
                            </pre>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-sm text-zinc-500 dark:text-zinc-400">
                    {t('evaluation.multiFieldResults.noAnnotationResults')}
                  </p>
                )}

                {/* Metadata */}
                <div className="mt-4 grid grid-cols-2 gap-4 text-sm">
                  {annotation.lead_time != null && (
                    <div className="rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800">
                      <span className="text-zinc-500 dark:text-zinc-400">
                        {t('evaluation.multiFieldResults.duration')}:
                      </span>
                      <span className="ml-2 text-zinc-900 dark:text-white">
                        {formatDecimal(annotation.lead_time, locale, 1)}s
                      </span>
                    </div>
                  )}
                  {annotation.was_cancelled && (
                    <div className="rounded-lg bg-red-50 p-3 dark:bg-red-900/20">
                      <span className="text-red-700 dark:text-red-300">
                        {annotation.withdrawn_at
                          ? t('evaluation.multiFieldResults.withdrawn')
                          : t('evaluation.multiFieldResults.cancelled')}
                      </span>
                      {annotation.withdrawal_reason && (
                        <p className="mt-1 whitespace-pre-line text-red-700 dark:text-red-300">
                          {t('annotation.comparison.withdrawal.reason', {
                            reason: annotation.withdrawal_reason,
                          })}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              </Card>
            ))}

            {/* Full JSON Section (collapsed) */}
            <details className="group">
              <summary className="cursor-pointer font-medium text-zinc-900 dark:text-white">
                {t('evaluation.multiFieldResults.rawJsonResponse')}
              </summary>
              <div className="mt-2 rounded-lg bg-zinc-50 p-4 dark:bg-zinc-800">
                <pre className="overflow-x-auto text-xs text-zinc-700 dark:text-zinc-300">
                  {JSON.stringify(annotationData, null, 2)}
                </pre>
              </div>
            </details>
          </div>
        ) : (
          <div className="py-12 text-center text-zinc-500 dark:text-zinc-400">
            {t('evaluation.multiFieldResults.noAnnotationData')}
          </div>
        )
      ) : activeTab === 'generation' ? (
        // Generation Results Tab
        generationLoading ? (
          <div className="flex items-center justify-center py-12">
            <LoadingSpinner />
          </div>
        ) : generationData && generationData.length > 0 ? (
          <div className="space-y-6">
            {/* Structure Tabs (if multiple structures) */}
            {generationData.length > 1 && (
              <div>
                <nav className="inline-flex max-w-full items-center gap-0.5 overflow-x-auto rounded-full bg-zinc-100 p-0.5 dark:bg-zinc-800">
                  {generationData.map((result, index) => (
                    <button
                      key={index}
                      onClick={() => setSelectedStructureIndex(index)}
                      className={`h-7 rounded-full px-3 text-sm font-medium whitespace-nowrap transition-colors ${
                        selectedStructureIndex === index
                          ? 'bg-white text-zinc-900 shadow-sm dark:bg-zinc-700 dark:text-white'
                          : 'text-zinc-600 hover:text-zinc-900 dark:text-zinc-400 dark:hover:text-white'
                      } focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2 dark:focus-visible:ring-offset-zinc-900`}
                    >
                      {result.structure_key ||
                        t('evaluation.multiFieldResults.default')}
                    </button>
                  ))}
                </nav>
              </div>
            )}

            {/* Selected Structure Content */}
            {(() => {
              const selectedGen = generationData[selectedStructureIndex]
              if (!selectedGen) return null
              return (
                <>
                  <TruncatedAnswerNotice result={selectedGen.result} />
                  {/* Generated Text Section */}
                  {selectedGen.result?.generated_text && (
                    <div>
                      <h4 className="mb-2 font-medium text-zinc-900 dark:text-white">
                        {t('evaluation.multiFieldResults.generatedResponse')}
                      </h4>
                      <div className="rounded-lg bg-zinc-50 p-4 dark:bg-zinc-800">
                        <pre className="text-sm whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">
                          {selectedGen.result.generated_text}
                        </pre>
                      </div>
                    </div>
                  )}
                  <GenerationReasoning result={selectedGen.result} />

                  {/* Fields Section (for structured outputs) */}
                  {selectedGen.result?.fields &&
                    Object.keys(selectedGen.result.fields).length > 0 && (
                      <div>
                        <h4 className="mb-2 font-medium text-zinc-900 dark:text-white">
                          {t('evaluation.multiFieldResults.generatedFields')}
                        </h4>
                        <div className="rounded-lg bg-zinc-50 p-4 dark:bg-zinc-800">
                          <pre className="text-sm whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">
                            {JSON.stringify(selectedGen.result.fields, null, 2)}
                          </pre>
                        </div>
                      </div>
                    )}

                  {/* Prompt Used Section */}
                  {selectedGen.prompt_used && (
                    <div>
                      <h4 className="mb-2 font-medium text-zinc-900 dark:text-white">
                        {t('evaluation.multiFieldResults.promptUsed')}
                      </h4>
                      {/* eslint-disable-next-line no-restricted-syntax -- code block: the raw prompt sent to the model, shown preformatted */}
                      <div className="rounded-lg border border-zinc-200 bg-zinc-50 p-4 dark:border-zinc-700 dark:bg-zinc-800/50">
                        <pre className="text-sm whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">
                          {selectedGen.prompt_used}
                        </pre>
                      </div>
                    </div>
                  )}

                  {/* Metadata Section */}
                  <div>
                    <h4 className="mb-2 font-medium text-zinc-900 dark:text-white">
                      {t('evaluation.multiFieldResults.metadata')}
                    </h4>
                    <div className="grid grid-cols-2 gap-4 text-sm">
                      <div className="rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800">
                        <span className="text-zinc-500 dark:text-zinc-400">
                          {t('evaluation.multiFieldResults.statusLabel')}:
                        </span>
                        <span className="ml-2 text-zinc-900 dark:text-white">
                          {selectedGen.status}
                        </span>
                      </div>
                      {selectedGen.generated_at && (
                        <div className="rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800">
                          <span className="text-zinc-500 dark:text-zinc-400">
                            {t('evaluation.multiFieldResults.generated')}:
                          </span>
                          <span className="ml-2 text-zinc-900 dark:text-white">
                            {new Date(selectedGen.generated_at).toLocaleString(
                              intlTag(locale),
                            )}
                          </span>
                        </div>
                      )}
                      {selectedGen.generation_time_seconds != null && (
                        <div className="rounded-lg bg-zinc-50 p-3 dark:bg-zinc-800">
                          <span className="text-zinc-500 dark:text-zinc-400">
                            {t('evaluation.multiFieldResults.duration')}:
                          </span>
                          <span className="ml-2 text-zinc-900 dark:text-white">
                            {formatDecimal(
                              selectedGen.generation_time_seconds,
                              locale,
                              2,
                            )}
                            s
                          </span>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Full JSON Section (collapsed) */}
                  <details className="group">
                    <summary className="cursor-pointer font-medium text-zinc-900 dark:text-white">
                      {t('evaluation.multiFieldResults.rawJsonResponse')}
                    </summary>
                    <div className="mt-2 rounded-lg bg-zinc-50 p-4 dark:bg-zinc-800">
                      <pre className="overflow-x-auto text-xs text-zinc-700 dark:text-zinc-300">
                        {JSON.stringify(selectedGen, null, 2)}
                      </pre>
                    </div>
                  </details>
                </>
              )
            })()}
          </div>
        ) : (
          <div className="py-12 text-center text-zinc-500 dark:text-zinc-400">
            {t('evaluation.multiFieldResults.noGenerationData')}
          </div>
        )
      ) : // Evaluation Results Tab
      evaluationLoading ? (
        <div className="flex items-center justify-center py-12">
          <LoadingSpinner />
        </div>
      ) : evaluationData && evaluationData.results.length > 0 ? (
        (() => {
          // Filter to entries for the currently-selected metric.
          // field_name shape from worker: "<metric>-<slug>|<pred>|<ref>"
          // (see tasks.py: field_key = f"{config_id}|...", config_id = "{metric}-{slug}")
          const visibleResults = selectedMetricName
            ? evaluationData.results.filter((r) => {
                const fieldMetric = (r.field_name || '').split('-')[0]
                const inMetricsKeys =
                  r.metrics &&
                  Object.keys(r.metrics).some(
                    (k) =>
                      k === selectedMetricName ||
                      k.startsWith(`${selectedMetricName}_`),
                  )
                return fieldMetric === selectedMetricName || inMetricsKeys
              })
            : evaluationData.results
          if (visibleResults.length === 0) {
            return (
              <div className="py-8 text-center text-sm text-zinc-500 dark:text-zinc-400">
                {t('evaluation.multiFieldResults.noResultsForMetric')}
              </div>
            )
          }
          return (
            <div className="space-y-6">
              {visibleResults.map((result, index) => (
                <Card key={result.id} className="p-4">
                  {/* Result Header */}
                  <div className="mb-4 flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      {/* A score-less (feedback-only) result has no verdict,
                          nor has a metric without a pass rule (BERTScore,
                          SummaC-ZS, ...): no verdict is no error. */}
                      {!isFeedbackOnlyResult(result.metrics) &&
                        (hasError(result) || result.passed !== null) && (
                          <span
                            className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${
                              hasError(result)
                                ? 'bg-amber-100 text-amber-800 dark:bg-amber-900/20 dark:text-amber-400'
                                : result.passed
                                  ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/20 dark:text-emerald-400'
                                  : 'bg-red-100 text-red-800 dark:bg-red-900/20 dark:text-red-400'
                            }`}
                          >
                            {hasError(result)
                              ? t('evaluation.multiFieldResults.error')
                              : result.passed
                                ? t('evaluation.multiFieldResults.passed')
                                : t('evaluation.multiFieldResults.notPassed')}
                          </span>
                        )}
                      <span className="text-sm font-medium text-zinc-900 dark:text-white">
                        {t('evaluation.multiFieldResults.field')}:{' '}
                        {result.field_name}
                      </span>
                      <span className="text-xs text-zinc-500 dark:text-zinc-400">
                        ({result.answer_type})
                      </span>
                      {/* A grading waiting for a teacher's release: shown
                          next to the current score, never instead of it. */}
                      {result.is_waiting_draft && (
                        <span
                          className="inline-flex items-center rounded-full bg-violet-100 px-2 py-0.5 text-xs font-medium text-violet-800 dark:bg-violet-900/30 dark:text-violet-300"
                          title={t('evaluation.multiFieldResults.draftHint')}
                          data-testid="draft-badge"
                        >
                          {result.review_status &&
                          result.review_status !== 'draft'
                            ? t(
                                'evaluation.multiFieldResults.draftBadgeStatus',
                                {
                                  status: result.review_status,
                                },
                              )
                            : t('evaluation.multiFieldResults.draftBadge')}
                        </span>
                      )}
                      {/* A plain batch row that is not the student's
                          grade: it never replaces another grading. */}
                      {result.is_batch_result && (
                        <span
                          className="inline-flex items-center rounded-full bg-sky-100 px-2 py-0.5 text-xs font-medium text-sky-800 dark:bg-sky-900/30 dark:text-sky-300"
                          title={t(
                            'evaluation.multiFieldResults.batchResultHint',
                          )}
                          data-testid="batch-result-badge"
                        >
                          {t('evaluation.multiFieldResults.batchResultBadge')}
                        </span>
                      )}
                      {/* An earlier grading of the same method: history. */}
                      {result.is_current === false &&
                        !result.is_waiting_draft &&
                        !result.is_batch_result && (
                          <span className="inline-flex items-center rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
                            {t('evaluation.multiFieldResults.historyBadge')}
                          </span>
                        )}
                      {/* Another config of the method supplies the score:
                          the official one has none for this answer. */}
                      {result.stands_in_for_config_id && (
                        <span
                          className="inline-flex items-center rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900/30 dark:text-amber-300"
                          title={t('evaluation.multiFieldResults.standInHint')}
                        >
                          {result.evaluation_config_label
                            ? t('evaluation.multiFieldResults.standInBadge', {
                                config: result.evaluation_config_label,
                              })
                            : t(
                                'evaluation.multiFieldResults.standInBadgeUnnamed',
                              )}
                        </span>
                      )}
                      {/* A config that is not the official one here. */}
                      {result.is_official === false && (
                        <span className="inline-flex items-center rounded-full bg-sky-100 px-2 py-0.5 text-xs font-medium text-sky-800 dark:bg-sky-900/30 dark:text-sky-300">
                          {t('evaluation.multiFieldResults.researchBadge')}
                        </span>
                      )}
                    </div>
                    {result.confidence_score != null && (
                      <span className="text-sm text-zinc-600 dark:text-zinc-400">
                        {t('evaluation.multiFieldResults.confidence')}:{' '}
                        {formatDecimal(
                          result.confidence_score * 100,
                          locale,
                          1,
                        )}
                        %
                      </span>
                    )}
                  </div>

                  {/* Metrics */}
                  {result.metrics &&
                    Object.keys(result.metrics).length > 0 &&
                    (() => {
                      // Separate _response objects from numeric metrics
                      const llmResponses: Record<
                        string,
                        Record<string, any>
                      > = {}
                      const numericMetrics: Record<string, any> = {}

                      Object.entries(result.metrics).forEach(([key, value]) => {
                        if (
                          key.endsWith('_response') &&
                          value &&
                          typeof value === 'object'
                        ) {
                          llmResponses[key.replace('_response', '')] =
                            value as Record<string, any>
                        } else if (!key.endsWith('_response')) {
                          numericMetrics[key] = value
                        }
                      })

                      return (
                        <div className="mb-4">
                          <h5 className="mb-2 text-sm font-medium text-zinc-700 dark:text-zinc-300">
                            {t('evaluation.multiFieldResults.metrics')}
                          </h5>
                          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                            {Object.entries(numericMetrics).map(
                              ([key, value]) => {
                                // Extension hook: extended metrics may register
                                // a detail component that renders the full
                                // structured payload (dimensions, justification,
                                // grade points, etc.) instead of the bare
                                // formatMetricValue. Falls back to generic
                                // numeric display when nothing is registered.
                                const DetailComp = getMetricDetail(key)
                                if (DetailComp) {
                                  return (
                                    <div key={key} className="col-span-full">
                                      <DetailComp
                                        value={value}
                                        evaluation={
                                          result as unknown as Record<
                                            string,
                                            unknown
                                          >
                                        }
                                      />
                                    </div>
                                  )
                                }
                                return (
                                  <div
                                    key={key}
                                    className="rounded bg-zinc-50 p-2 dark:bg-zinc-800"
                                  >
                                    <span className="text-xs text-zinc-500 dark:text-zinc-400">
                                      {key}:
                                    </span>
                                    <span className="ml-1 font-mono text-sm text-zinc-900 dark:text-white">
                                      {formatMetricValue(
                                        resultBlob(value)
                                          ? resultBlob(value)!.value
                                          : value,
                                        locale,
                                      )}
                                    </span>
                                  </div>
                                )
                              },
                            )}
                          </div>

                          {/* How each score was computed (model, revision,
                              per-sentence scores, ...), closed by default. */}
                          {Object.entries(numericMetrics).map(
                            ([key, value]) => {
                              const details = resultBlob(value)?.details
                              if (
                                getMetricDetail(key) ||
                                !details ||
                                Object.keys(details).length === 0
                              ) {
                                return null
                              }
                              return (
                                <Collapsible
                                  key={`${key}-details`}
                                  title={t(
                                    'evaluation.multiFieldResults.metricDetails',
                                    { metric: key },
                                  )}
                                  className="mt-3"
                                  data-testid={`metric-details-${key}`}
                                >
                                  <pre className="overflow-x-auto rounded bg-zinc-50 p-2 text-xs text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200">
                                    {JSON.stringify(details, null, 2)}
                                  </pre>
                                </Collapsible>
                              )
                            },
                          )}

                          {/* Full LLM Judge Response */}
                          {Object.keys(llmResponses).length > 0 && (
                            <div className="mt-4">
                              <h5 className="mb-2 text-sm font-medium text-zinc-700 dark:text-zinc-300">
                                {t(
                                  'evaluation.multiFieldResults.llmJudgeResponse',
                                )}
                              </h5>
                              {Object.entries(llmResponses).map(
                                ([metric, response]) => (
                                  <ItemGroup key={metric} className="mb-3 p-3">
                                    <span className="mb-2 block text-xs font-medium text-zinc-500 dark:text-zinc-400">
                                      {metric}
                                    </span>
                                    <div className="space-y-2">
                                      {Object.entries(response).map(
                                        ([fieldKey, fieldValue]) => {
                                          if (fieldKey === 'score') return null
                                          return (
                                            <div
                                              key={fieldKey}
                                              className="text-sm"
                                            >
                                              <span className="font-medium text-zinc-700 dark:text-zinc-300">
                                                {fieldKey}:
                                              </span>
                                              {typeof fieldValue ===
                                              'string' ? (
                                                <p className="mt-1 whitespace-pre-wrap text-zinc-800 dark:text-zinc-200">
                                                  {fieldValue}
                                                </p>
                                              ) : (
                                                <pre className="mt-1 overflow-x-auto rounded bg-zinc-50 p-2 text-xs text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200">
                                                  {JSON.stringify(
                                                    fieldValue,
                                                    null,
                                                    2,
                                                  )}
                                                </pre>
                                              )}
                                            </div>
                                          )
                                        },
                                      )}
                                    </div>
                                  </ItemGroup>
                                ),
                              )}
                            </div>
                          )}
                        </div>
                      )
                    })()}

                  {/* Ground Truth vs Prediction */}
                  <div className="grid gap-4 md:grid-cols-2">
                    <div>
                      <div className="mb-2 flex flex-wrap items-center gap-2">
                        <h5 className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
                          {t('evaluation.multiFieldResults.groundTruth')}
                        </h5>
                        {result.ground_truth_cut && (
                          <CutCopyMarker data-testid="results-ground-truth-cut" />
                        )}
                      </div>
                      <div className="rounded-lg bg-emerald-50 p-3 dark:bg-emerald-900/20">
                        <ExpandableText
                          text={sampleText(result.ground_truth)}
                          className="font-mono text-xs whitespace-pre-wrap text-emerald-800 dark:text-emerald-200"
                          data-testid="results-ground-truth"
                        />
                      </div>
                    </div>
                    <div>
                      <div className="mb-2 flex flex-wrap items-center gap-2">
                        <h5 className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
                          {t('evaluation.multiFieldResults.modelPrediction')}
                        </h5>
                        {result.prediction_cut && (
                          <CutCopyMarker
                            data-testid="results-prediction-cut"
                            onOpen={onOpenGeneration}
                          />
                        )}
                      </div>
                      {/* eslint-disable-next-line no-restricted-syntax -- code block: the raw model prediction, shown preformatted */}
                      <div className="rounded-lg border border-zinc-200 bg-zinc-50 p-3 dark:border-zinc-700 dark:bg-zinc-800/50">
                        <ExpandableText
                          text={sampleText(result.prediction)}
                          className="font-mono text-xs whitespace-pre-wrap text-zinc-700 dark:text-zinc-300"
                          data-testid="results-prediction"
                        />
                      </div>
                    </div>
                  </div>

                  {/* Error Message if any */}
                  {result.error_message && (
                    <div className="mt-4 rounded-lg bg-red-50 p-3 dark:bg-red-900/20">
                      <p className="text-sm text-red-700 dark:text-red-300">
                        {t('evaluation.multiFieldResults.error')}:{' '}
                        {result.error_message}
                      </p>
                    </div>
                  )}

                  {/* Evaluation Context */}
                  {result.evaluation_context && (
                    <div className="mt-4 text-xs text-zinc-500 dark:text-zinc-400">
                      {t('evaluation.multiFieldResults.evaluation')}:{' '}
                      {result.evaluation_context.evaluation_type} (
                      {result.evaluation_context.status})
                      {result.created_at &&
                        ` | ${new Date(result.created_at).toLocaleString(intlTag(locale))}`}
                    </div>
                  )}
                </Card>
              ))}

              {/* Full JSON Section (collapsed) */}
              <details className="group">
                <summary className="cursor-pointer font-medium text-zinc-900 dark:text-white">
                  {t('evaluation.multiFieldResults.rawJsonResponse')}
                </summary>
                <div className="mt-2 rounded-lg bg-zinc-50 p-4 dark:bg-zinc-800">
                  <pre className="overflow-x-auto text-xs text-zinc-700 dark:text-zinc-300">
                    {JSON.stringify(evaluationData, null, 2)}
                  </pre>
                </div>
              </details>
            </div>
          )
        })()
      ) : (
        <div className="py-12 text-center text-zinc-500 dark:text-zinc-400">
          {evaluationData?.message ||
            t('evaluation.multiFieldResults.noEvalResults')}
        </div>
      )}
    </>
  )
}
