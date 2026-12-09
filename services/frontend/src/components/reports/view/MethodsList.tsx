import { Card } from '@/components/shared/Card'
import { sheetNames } from '@/lib/evaluation/gradingSheets'
import { formatCount, scaleLabel } from '@/lib/reports/format'
import type {
  ReportConfigRef,
  ReportMethod,
  ReportSheetComparison,
} from '@/types/report'
import type { TranslateFn } from './chartTheme'
import { SubHeading } from './ReportSection'

interface MethodsListProps {
  /** Methods actually used by the visible configs (non-derived). */
  methods: ReportMethod[]
  configs: ReportConfigRef[]
  /** Human grading vs method pairs that rest on a grading sheet. */
  sheetComparisons?: ReportSheetComparison[]
  labelFor: (metricId: string) => string
  locale: string
  t: TranslateFn
}

/** Explains how the numbers were produced: metrics + scales, and judge configs. */
export function MethodsList({
  methods,
  configs,
  sheetComparisons = [],
  labelFor,
  locale,
  t,
}: MethodsListProps) {
  if (methods.length === 0 && configs.length === 0) return null
  return (
    <div className="mb-6" data-testid="methods-list">
      <SubHeading>{t('reports.view.methods')}</SubHeading>
      <ul className="grid gap-2 sm:grid-cols-2">
        {methods.map((m) => (
          <li key={m.id}>
            <Card className="h-full px-3 py-2 text-sm">
              <div className="font-medium text-zinc-900 dark:text-white">
                {labelFor(m.id)}
              </div>
              <div className="text-xs text-zinc-500 dark:text-zinc-400">
                {t('reports.view.scale')}: {scaleLabel(m.scale, t)}
                {' · '}
                {categoryLabel(m.category, t)}
              </div>
            </Card>
          </li>
        ))}
      </ul>
      {configs.length > 0 && (
        <ul className="mt-3 flex flex-wrap gap-2 text-xs text-zinc-600 dark:text-zinc-300">
          {configs.map((c) => (
            <li
              key={c.id || c.metric}
              className="rounded-full bg-zinc-100 px-3 py-1 dark:bg-zinc-800"
              data-testid="config-chip"
            >
              {c.judge_label
                ? t('reports.view.judgeConfig', {
                    judge: c.judge_label,
                  })
                : c.name || labelFor(c.metric)}
              {' · '}
              {t('reports.view.samples', {
                n: formatCount(c.n, locale),
              })}
              {c.sheets && c.sheets.length > 0 && (
                <>
                  {' · '}
                  <span data-testid="config-sheet">
                    {t('reports.view.sheetOfConfig', {
                      sheet: sheetNames(c.sheets, t),
                    })}
                  </span>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {sheetComparisons.length > 0 && (
        <div className="mt-4" data-testid="sheet-comparisons">
          <SubHeading>{t('reports.view.sheetComparisonsTitle')}</SubHeading>
          <p className="mb-2 text-sm text-zinc-600 dark:text-zinc-400">
            {t('reports.view.sheetComparisonsIntro')}
          </p>
          <ul className="space-y-1 text-sm">
            {sheetComparisons.map((cmp) => (
              <li
                key={`${cmp.human_config_id}|${cmp.method_config_id}`}
                className="flex flex-wrap items-center gap-2"
                data-testid="sheet-comparison"
                data-cross-sheet={cmp.cross_sheet ? 'true' : 'false'}
              >
                <span className="text-zinc-800 dark:text-zinc-200">
                  {t('reports.view.sheetComparisonRow', {
                    human: configName(
                      configs,
                      cmp.human_config_id,
                      cmp.human_metric,
                      labelFor,
                    ),
                    humanSheets: sheetNames(cmp.human_sheets, t),
                    method: configName(
                      configs,
                      cmp.method_config_id,
                      cmp.method_metric,
                      labelFor,
                    ),
                    methodSheets: sheetNames(cmp.method_sheets, t),
                  })}
                </span>
                <span
                  className={
                    cmp.cross_sheet
                      ? 'rounded-full bg-amber-100 px-2 py-0.5 text-xs text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
                      : 'rounded-full bg-zinc-100 px-2 py-0.5 text-xs text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'
                  }
                >
                  {cmp.cross_sheet
                    ? t('gradingSheet.crossSheet')
                    : t('gradingSheet.sameSheet')}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

/** A config's name for a sentence: its display name, else its judge, else its metric. */
function configName(
  configs: ReportConfigRef[],
  configId: string,
  metric: string,
  labelFor: (metricId: string) => string,
): string {
  const config = configs.find((c) => c.id === configId)
  return config?.name || config?.judge_label || labelFor(metric)
}

function categoryLabel(category: string, t: TranslateFn): string {
  switch (category) {
    case 'llm_judge':
      return t('reports.view.category.llmJudge')
    case 'human':
      return t('reports.view.category.human')
    case 'lexical':
      return t('reports.view.category.lexical')
    case 'semantic':
      return t('reports.view.category.semantic')
    case 'classification':
      return t('reports.view.category.classification')
    case 'factuality':
      return t('reports.view.category.factuality')
    case 'discourse':
      return t('reports.view.category.discourse')
    default:
      return category
  }
}
