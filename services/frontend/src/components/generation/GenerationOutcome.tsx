'use client'

import { Alert } from '@/components/shared/Alert'
import { Collapsible } from '@/components/shared/Collapsible'
import { useI18n } from '@/contexts/I18nContext'
import { formatDecimal } from '@/lib/i18n/locales'

/**
 * What the provider reported for the call that failed a generation job
 * (`failure_details` of `/generation-result`, migration 188). A failed call
 * writes no answer, so without this a cell whose model reasoned until
 * max_tokens showed only its error text.
 */
export interface GenerationFailureDetails {
  finish_reason?: string | null
  truncated?: boolean | null
  max_tokens?: number | null
  usage?: {
    prompt_tokens?: number
    completion_tokens?: number
    total_tokens?: number
    reasoning_tokens?: number
    cost_usd?: number
  } | null
  reasoning_chars?: number | null
  error_type?: string | null
  response_time_ms?: number | null
  run_index?: number | null
}

/** Output tokens of a call, reasoning included: Gemini leaves its thinking
 *  tokens out of completion_tokens but counts them in total_tokens. */
function outputTokens(usage: GenerationFailureDetails['usage']): number | null {
  if (!usage) return null
  const candidates: number[] = []
  if (typeof usage.completion_tokens === 'number')
    candidates.push(usage.completion_tokens)
  if (typeof usage.total_tokens === 'number')
    candidates.push(usage.total_tokens - (usage.prompt_tokens ?? 0))
  return candidates.length ? Math.max(...candidates) : null
}

/**
 * The finish reason, token usage and cost of the failed call, and the
 * reasoning it returned instead of an answer (a shared Collapsible).
 * Renders nothing when the job recorded no details.
 */
export function GenerationFailureInfo({
  details,
  reasoning,
}: {
  details: GenerationFailureDetails | null | undefined
  reasoning?: string | null
}) {
  const { t, locale } = useI18n()
  if (!details && !reasoning) return null
  const usage = details?.usage ?? null
  const output = outputTokens(usage)
  const lines: string[] = []
  if (details?.truncated) lines.push(String(t('generation.outcome.hitLimit')))
  if (details?.finish_reason)
    lines.push(
      String(
        t('generation.outcome.finishReason', { reason: details.finish_reason }),
      ),
    )
  if (output !== null) {
    lines.push(
      String(
        typeof details?.max_tokens === 'number'
          ? t('generation.outcome.outputTokens', {
              output: formatDecimal(output, locale),
              max: formatDecimal(details.max_tokens, locale),
            })
          : t('generation.outcome.outputTokensNoMax', {
              output: formatDecimal(output, locale),
            }),
      ),
    )
  }
  if (typeof usage?.reasoning_tokens === 'number')
    lines.push(
      String(
        t('generation.outcome.reasoningTokens', {
          tokens: formatDecimal(usage.reasoning_tokens, locale),
        }),
      ),
    )
  if (typeof usage?.prompt_tokens === 'number')
    lines.push(
      String(
        t('generation.outcome.inputTokens', {
          tokens: formatDecimal(usage.prompt_tokens, locale),
        }),
      ),
    )
  if (typeof usage?.cost_usd === 'number' && usage.cost_usd > 0)
    lines.push(
      String(
        t('generation.outcome.cost', {
          cost: formatDecimal(usage.cost_usd, locale, 4),
        }),
      ),
    )
  if (details && !usage) lines.push(String(t('generation.outcome.noUsage')))

  const chars = reasoning?.length ?? details?.reasoning_chars ?? 0
  return (
    <div className="space-y-3" data-testid="generation-failure-info">
      {lines.length > 0 && (
        <ul className="space-y-1 text-sm text-zinc-600 dark:text-zinc-400">
          {lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {reasoning && (
        <Collapsible
          title={t('generation.outcome.viewReasoning', {
            chars: formatDecimal(chars, locale),
          })}
          description={t('generation.outcome.reasoningHint')}
          data-testid="generation-failure-reasoning"
        >
          <pre className="max-h-96 overflow-y-auto text-sm whitespace-pre-wrap text-zinc-600 dark:text-zinc-400">
            {reasoning}
          </pre>
        </Collapsible>
      )}
    </div>
  )
}

/** Run numbers (1-based) of a result's answers cut off at max_tokens. */
export function truncatedRuns(
  data: Record<string, any> | undefined,
): number[] | null {
  if (!data) return null
  if (Array.isArray(data.generations)) {
    return data.generations.flatMap((gen: any, index: number) =>
      gen?.truncated ? [index + 1] : [],
    )
  }
  return data.truncated ? [1] : []
}

/**
 * Notice for an answer cut off at max_tokens (`truncated`, #854): it ends
 * mid-text and is scored as it is. Names the runs of a multi-run result.
 */
export function TruncatedAnswerNotice({
  result,
}: {
  result: Record<string, any> | undefined
}) {
  const { t } = useI18n()
  const runs = truncatedRuns(result)
  if (!runs || runs.length === 0) return null
  const multi = Array.isArray(result?.generations)
  return (
    <div role="status" data-testid="truncated-answer-notice">
      <Alert variant="warning">
        <p className="text-sm text-amber-800 dark:text-amber-300">
          {multi
            ? t('generation.outcome.truncatedRuns', { runs: runs.join(', ') })
            : t('generation.outcome.truncatedSingle')}
        </p>
      </Alert>
    </div>
  )
}
