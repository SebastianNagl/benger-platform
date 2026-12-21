'use client'

/**
 * After a grading sheet or grading scheme changed: how many AI gradings of
 * the project rest on the older version, with the way to re-grade them.
 * The count is the platform's (`GET /evaluations/projects/{id}/outdated-gradings`);
 * it shows nothing while everything is current or the viewer may not see
 * the counts (no edit rights).
 *
 * Two variants:
 * - Project-wide (`regradeHref`): counts the AI configs of the project (or
 *   only `metrics`) and links to the page where they are re-graded. An
 *   overlay adds lines of its own (gradings by people, say) as `children`;
 *   they show even while no AI grading is outdated.
 * - Per method (`regrade`): the host already holds one method's count and
 *   offers its re-grade button in place of the link; nothing is fetched.
 */

import { ArrowPathIcon } from '@heroicons/react/24/outline'
import { useEffect, useState, type ReactNode } from 'react'

import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'
import apiClient from '@/lib/api'

/** One method's outdated gradings and its re-grade, held by the host. */
export interface MethodRegrade {
  outdated: number
  /** A re-grade the host started still runs. */
  running: boolean
  disabled?: boolean
  onRegrade: () => void
}

interface Props {
  projectId: string
  /** Count only these AI metrics (all AI configs without). */
  metrics?: readonly string[]
  /** Where the outdated AI gradings are re-graded (project-wide variant). */
  regradeHref?: string
  /** Changes when the caller saved something: count again. */
  refreshKey?: unknown
  /** The per-method variant: counts nothing itself and offers the re-grade. */
  regrade?: MethodRegrade
  /** More lines and actions an overlay shows in the same notice. */
  children?: ReactNode
}

const K = 'outdatedGradingsHint'

function MethodOutdatedHint({ regrade }: { regrade: MethodRegrade }) {
  const { t } = useI18n()
  if (regrade.outdated <= 0) return null
  return (
    <div data-testid="outdated-gradings-hint">
      <Alert variant="warning">
        <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
          <div className="min-w-0 space-y-1">
            <p className="font-medium" data-testid="outdated-gradings-hint-ai">
              {t(
                regrade.outdated === 1
                  ? `${K}.method.titleSingular`
                  : `${K}.method.titlePlural`,
                { count: regrade.outdated },
              )}
            </p>
            <p>{t(`${K}.method.body`)}</p>
            {regrade.running && (
              <p data-testid="outdated-gradings-hint-running">
                {t(`${K}.method.running`)}
              </p>
            )}
          </div>
          <Button
            variant="primary"
            className="gap-1.5"
            disabled={regrade.disabled}
            onClick={regrade.onRegrade}
            data-testid="outdated-gradings-hint-regrade"
          >
            <ArrowPathIcon className="h-4 w-4" />
            {t(`${K}.method.regrade`)}
          </Button>
        </div>
      </Alert>
    </div>
  )
}

export function OutdatedGradingsHint({
  projectId,
  metrics,
  regradeHref,
  refreshKey,
  regrade,
  children,
}: Props) {
  const { t } = useI18n()
  const [ai, setAi] = useState(0)
  const metricKey = (metrics ?? []).join(',')
  const perMethod = regrade !== undefined

  useEffect(() => {
    if (perMethod) return
    let live = true
    const wanted = metricKey ? metricKey.split(',') : null
    apiClient.evaluations
      .getOutdatedGradings(projectId)
      .then((summary) => {
        if (!live) return
        setAi(
          summary.configs
            .filter((c) => !c.human && (!wanted || wanted.includes(c.metric)))
            .reduce((n, c) => n + c.outdated, 0),
        )
      })
      .catch(() => {
        // Without edit rights there is nothing to offer here.
      })
    return () => {
      live = false
    }
  }, [perMethod, projectId, metricKey, refreshKey])

  if (regrade) return <MethodOutdatedHint regrade={regrade} />
  if (ai === 0 && !children) return null
  return (
    <div data-testid="outdated-gradings-hint">
      <Alert variant="warning">
        <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
          {ai > 0 && (
            <p className="min-w-0" data-testid="outdated-gradings-hint-ai">
              {t(ai === 1 ? `${K}.aiSingular` : `${K}.aiPlural`, {
                count: ai,
              })}
            </p>
          )}
          {ai > 0 && regradeHref && (
            <Button
              href={regradeHref}
              variant="primary"
              className="gap-1.5"
              data-testid="outdated-gradings-hint-regrade"
            >
              <ArrowPathIcon className="h-4 w-4" />
              {t(`${K}.toRegrade`)}
            </Button>
          )}
          {children}
        </div>
      </Alert>
    </div>
  )
}

export default OutdatedGradingsHint
