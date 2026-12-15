/**
 * Shared helper for computing an evaluation config's default display name.
 *
 * Two evaluation configs that use the same metric (e.g. two `llm_judge_*`
 * configs with different judge models) otherwise render identically in the
 * evaluations-page method dropdown. This helper enriches the base metric
 * label with the resolved judge model so same-metric configs stay
 * distinguishable, while leaving non-judge configs untouched.
 *
 * A custom (BYOM) judge is named by the name its owner gave it, not by its
 * `custom-<uuid>` id: callers that list models pass `customModelNames(models)`
 * as `modelName`. Catalog models keep their id.
 *
 * The rule is intentionally simple and MUST stay in lockstep with the Python
 * reimplementation in
 * `services/api/scripts/backfill_eval_config_display_names.py` — both the
 * wizards (defaults) and the backfill produce identical names.
 */

import {
  getMetricDefinitions,
  type AvailableMetric,
  type MetricParameters,
} from '@/lib/api/evaluation-types'
import { hasTranslation, translateKey } from '@/lib/i18n/catalog'
import { LOCALES } from '@/lib/i18n/locales'

type MetricDefLike = Pick<AvailableMetric, 'display_name'> | undefined | null
type MetricParamsLike =
  MetricParameters | Record<string, any> | undefined | null

/** The display name of a model id, or `undefined` to keep the id. */
export type ModelNameLookup = (modelId: string) => string | undefined

/** A model as far as naming is concerned (`useModels` entries fit). */
interface NamedModelLike {
  id: string
  name?: string | null
  is_official?: boolean
}

/**
 * The lookup that names custom (BYOM, `is_official: false`) models by their
 * own name. Catalog models are left out, so their id stays in the name.
 */
export function customModelNames(
  models: ReadonlyArray<NamedModelLike> | undefined | null,
): ModelNameLookup {
  const names = new Map<string, string>()
  for (const m of models ?? []) {
    const name = m.name?.trim()
    if (m.is_official === false && name) names.set(m.id, name)
  }
  return (modelId) => names.get(modelId)
}

// A custom model's id as it appears inside a stored name.
const CUSTOM_MODEL_ID = /(?<![\w-])custom-[0-9A-Za-z][0-9A-Za-z-]*/g

/**
 * `text` with every custom model id it holds (`custom-<uuid>`, which stored
 * config names carry for a custom judge) replaced by the model's name when
 * `modelName` knows it. Unknown ids and catalog ids stay as they are.
 */
export function nameCustomModelIds(
  text: string,
  modelName?: ModelNameLookup,
): string {
  if (!modelName) return text
  return text.replace(CUSTOM_MODEL_ID, (id) => modelName(id)?.trim() || id)
}

/**
 * Resolve the judge-model descriptor for a config, or `undefined` when none.
 *
 * Rule (must stay identical to the Python backfill):
 *  1. Build `(model_id, runs)` pairs from `metricParams.judges` — each element's
 *     `judge_model_id` with its `runs` (default 1 when missing). If `judges` is
 *     absent/empty but `metricParams.judge_model` is set, treat it as a single
 *     `(judge_model, 1)`.
 *  2. Aggregate runs per DISTINCT model by SUMMING across entries, preserving
 *     first-appearance order (NOT alphabetical).
 *  3. Per model token = `model` when summed runs <= 1, else `` `${model} ×${runs}` ``
 *     (U+00D7 multiplication sign), where `model` is the custom model's
 *     name when `modelName` knows it, else the id.
 *  4. Join tokens with `' + '`.
 *
 * Run counts matter: two configs can share a model and differ only by run count
 * (e.g. gpt-5-mini ×1 vs ×3), which model-only naming would collide.
 */
function resolveJudgeModel(
  metricParams: MetricParamsLike,
  modelName?: ModelNameLookup,
): string | undefined {
  const pairs: Array<[string, number]> = []
  const judges = metricParams?.judges
  if (Array.isArray(judges) && judges.length > 0) {
    for (const j of judges) {
      const id = (j as any)?.judge_model_id
      if (typeof id !== 'string' || id.length === 0) continue
      const rawRuns = (j as any)?.runs
      const runs =
        typeof rawRuns === 'number' && Number.isFinite(rawRuns) ? rawRuns : 1
      pairs.push([id, runs])
    }
  } else {
    const legacy = metricParams?.judge_model
    if (typeof legacy === 'string' && legacy.length > 0) pairs.push([legacy, 1])
  }

  if (pairs.length === 0) return undefined

  // Sum runs per distinct model, preserving first-appearance order.
  const order: string[] = []
  const runsByModel = new Map<string, number>()
  for (const [model, runs] of pairs) {
    if (!runsByModel.has(model)) order.push(model)
    runsByModel.set(model, (runsByModel.get(model) || 0) + runs)
  }

  return order
    .map((model) => {
      const runs = runsByModel.get(model) || 0
      const label = modelName?.(model) || model
      return runs <= 1 ? label : `${label} ×${runs}`
    })
    .join(' + ')
}

/**
 * Compute the default display name for an evaluation config.
 *
 * - Base label = `metricDef.display_name || metric`.
 * - For `llm_judge_*` metrics with a resolved judge model → `` `${base} (${model})` ``
 *   (a custom judge under its own name when `modelName` knows it).
 * - Everything else (korrektur_*, automated metrics, judge-less configs) →
 *   `base` unchanged.
 * - Idempotent: if `base` already ends with `` `(${model})` ``, it is returned
 *   unchanged (no double-append).
 */
export function computeDefaultEvalName(
  metricDef: MetricDefLike,
  metricParams: MetricParamsLike,
  metric: string,
  modelName?: ModelNameLookup,
): string {
  const base = metricDef?.display_name || metric
  const model = resolveJudgeModel(metricParams, modelName)

  if (metric.startsWith('llm_judge_') && model) {
    if (base.endsWith(`(${model})`)) return base
    return `${base} (${model})`
  }
  return base
}

type Translate = (key: string) => string

/** `[text, key]` for every UI language's text of each name key of a metric:
 * its `displayNameKey` (plus the registry literal `display_name`) and its
 * `presetNameKeys`. */
function knownNames(def: AvailableMetric): Array<[string, string]> {
  const names: Array<[string, string]> = []
  const keys = [def.displayNameKey, ...(def.presetNameKeys ?? [])]
  for (const key of keys) {
    if (!key) continue
    for (const locale of LOCALES) {
      if (hasTranslation(locale, key)) {
        names.push([String(translateKey(locale, key)), key])
      }
    }
  }
  if (def.displayNameKey && def.display_name) {
    names.push([def.display_name, def.displayNameKey])
  }
  return names
}

/** An evaluation config as far as its displayed name is concerned. */
export interface EvalConfigNameLike {
  display_name?: string | null
  metric?: string | null
  metric_parameters?: MetricParamsLike
}

/**
 * The name of an evaluation config in the reader's language.
 *
 * Configs store their name as text (`display_name`), written in whatever
 * language the preset or the wizard used, so a French reader would see a
 * German preset name. A stored name that is still a name the system gave
 * the config renders in the reader's language: the metric's own name or one
 * of its `presetNameKeys`, in any UI language, either alone or followed by
 * exactly the judge-model suffix `computeDefaultEvalName` appends for the
 * config's own parameters (` (gpt-5-mini ×3)`), which is kept. A custom
 * judge in that suffix may appear under any one-line name, so its name
 * (looked up through `modelName` or not), an older name or its
 * `custom-<uuid>` id all match. Any other
 * name, also a known name with another ` (…)` suffix, was typed by someone
 * and stays exactly as stored. Display only: the stored name stays what
 * configs are matched by.
 */
export function localizedEvalConfigName(
  config: EvalConfigNameLike,
  t: Translate,
  definitions: Record<string, AvailableMetric> = getMetricDefinitions(),
  modelName?: ModelNameLookup,
): string {
  const name = config.display_name ?? ''
  const def = config.metric ? definitions[config.metric] : undefined
  const stored = name.trim()
  if (!def || !stored) return name
  const render = (key: string) => {
    const text = t(key)
    return text === key ? null : text
  }
  const suffixes = new Set<string>()
  for (const lookup of [modelName, undefined]) {
    const model = resolveJudgeModel(config.metric_parameters, lookup)
    if (model) suffixes.add(` (${model})`)
  }
  const customSuffix = customJudgeSuffixPattern(config.metric_parameters)
  const names = knownNames(def).sort(([a], [b]) => b.length - a.length)
  for (const [text, key] of names) {
    if (text === stored) return render(key) ?? name
    if (!stored.startsWith(text)) continue
    const suffix = stored.slice(text.length)
    if (suffixes.has(suffix) || customSuffix?.test(suffix)) {
      const head = render(key)
      return head ? `${head}${suffix}` : name
    }
  }
  return name
}

const CUSTOM_MODEL_PLACEHOLDER = '\u0000'

/** The judge-model suffix of a config with a custom judge, its name unknown:
 * every custom model stands for any one-line name. `undefined` when no
 * judge is custom. */
function customJudgeSuffixPattern(
  metricParams: MetricParamsLike,
): RegExp | undefined {
  const model = resolveJudgeModel(metricParams, (id) =>
    id.startsWith('custom-') ? CUSTOM_MODEL_PLACEHOLDER : undefined,
  )
  if (!model?.includes(CUSTOM_MODEL_PLACEHOLDER)) return undefined
  const pattern = ` (${model})`
    .split(CUSTOM_MODEL_PLACEHOLDER)
    .map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    .join('[^\\n]+')
  return new RegExp(`^${pattern}$`)
}

/** One judge model that graded a config's stored results, with its rows
 * (`GET /evaluations/projects/{id}/result-judges`). */
export interface ResultJudge {
  judge_model_id: string
  rows: number
}

/** Per evaluation config id, the judges that graded its stored results,
 * most rows first. */
export type ResultJudgesByConfig = Record<string, ResultJudge[]>

/** The distinct judge model ids a config names, in order. */
function configuredJudgeIds(metricParams: MetricParamsLike): string[] {
  const ids: string[] = []
  const judges = metricParams?.judges
  if (Array.isArray(judges) && judges.length > 0) {
    for (const j of judges) {
      const id = (j as any)?.judge_model_id
      if (typeof id === 'string' && id.length > 0 && !ids.includes(id))
        ids.push(id)
    }
  } else {
    const legacy = metricParams?.judge_model
    if (typeof legacy === 'string' && legacy.length > 0) ids.push(legacy)
  }
  return ids
}

/**
 * The judges that graded `judges` as one label: `gpt-5-nano`, or
 * `gpt-5-nano / gpt-6-luna, <mixed>` when several did. `undefined` without
 * any.
 */
export function resultJudgesLabel(
  judges: ReadonlyArray<ResultJudge> | undefined | null,
  t: Translate,
  modelName?: ModelNameLookup,
): string | undefined {
  const ids = (judges ?? []).map((j) => j.judge_model_id).filter(Boolean)
  if (ids.length === 0) return undefined
  const labels = ids.map((id) => modelName?.(id)?.trim() || id)
  if (labels.length === 1) return labels[0]
  return `${labels.join(' / ')}, ${t('evaluation.results.mixedJudges')}`
}

/**
 * The name of an evaluation config next to its stored results.
 *
 * A config's saved judge is the one its next gradings use; its stored
 * results keep the judge that produced them (their judge runs), and the two
 * part when the judge changes after grading, as when the retired-model
 * migrations moved saved configs to replacement models. While every judge
 * that graded (`resultJudges`) is one the config names, this is
 * `localizedEvalConfigName`. Otherwise the config's own judge suffix is
 * dropped from the name, where it ends in one, and the judges that graded
 * are named instead (`… (gpt-5-nano)`, `… (gpt-5-nano / gpt-6-luna,
 * mixed)`), so a score never stands under a model that did not produce it.
 * Same rule as `services/shared/result_judges.py`.
 */
export function resultEvalConfigName(
  config: EvalConfigNameLike & { id?: string | null },
  t: Translate,
  resultJudges: ResultJudgesByConfig | undefined | null,
  modelName?: ModelNameLookup,
  definitions: Record<string, AvailableMetric> = getMetricDefinitions(),
): string {
  const stored = config.display_name?.trim()
  const name = stored
    ? localizedEvalConfigName(config, t, definitions, modelName)
    : config.metric || config.id || ''
  const judges = config.id ? resultJudges?.[config.id] : undefined
  if (!judges || judges.length === 0) return name
  const named = new Set(configuredJudgeIds(config.metric_parameters))
  if (judges.every((j) => named.has(j.judge_model_id))) return name
  let base = name
  for (const lookup of [modelName, undefined]) {
    const model = resolveJudgeModel(config.metric_parameters, lookup)
    const suffix = model ? ` (${model})` : undefined
    if (suffix && base.endsWith(suffix)) {
      base = base.slice(0, -suffix.length)
      break
    }
  }
  return `${base} (${resultJudgesLabel(judges, t, modelName)})`
}
