import { Badge } from '@/components/shared/Badge'
import type { ReportSubject } from '@/types/report'
import type { TranslateFn } from './chartTheme'

interface ModelChipsProps {
  models: ReportSubject[]
  t: TranslateFn
}

function Chip({ model }: { model: ReportSubject }) {
  const tooltip = [model.id, model.provider].filter(Boolean).join(' · ')
  return (
    <li title={tooltip} data-testid="model-chip">
      <Badge className="text-sm">{model.label}</Badge>
    </li>
  )
}

/** Evaluated models as chips; custom (BYOM) models grouped under their own hint. */
export function ModelChips({ models, t }: ModelChipsProps) {
  if (models.length === 0) return null
  const official = models.filter((m) => !m.is_custom)
  const custom = models.filter((m) => m.is_custom)
  return (
    <div className="space-y-3" data-testid="model-chips">
      {official.length > 0 && (
        <ul className="flex flex-wrap gap-2">
          {official.map((m) => (
            <Chip key={m.id} model={m} />
          ))}
        </ul>
      )}
      {custom.length > 0 && (
        <div>
          <div className="mb-1 text-xs font-medium tracking-wide text-zinc-500 uppercase dark:text-zinc-400">
            {t('reports.view.customModels')}
          </div>
          <ul className="flex flex-wrap gap-2">
            {custom.map((m) => (
              <Chip key={m.id} model={m} />
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}
