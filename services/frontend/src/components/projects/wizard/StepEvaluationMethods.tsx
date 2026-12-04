'use client'

import { Alert } from '@/components/shared/Alert'
import { Badge } from '@/components/shared/Badge'
import { Collapsible } from '@/components/shared/Collapsible'
import { Input } from '@/components/shared/Input'
import { ItemGroup } from '@/components/shared/ItemGroup'
import { Label } from '@/components/shared/Label'
import { renderProviderGroupedOptions } from '@/components/shared/ProviderGroupedOptions'
import {
  Select,
  SelectContent,
  SelectGroupLabel,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useI18n } from '@/contexts/I18nContext'
import { useModels } from '@/hooks/useModels'
import {
  buildPredictionFieldOptions,
  buildReferenceFieldOptions,
  EvaluationConfig,
  type FieldOption,
  generateEvaluationId,
  getBaseFieldName,
  getGroupedMetrics,
  getMetricDefinitions,
  groupPredictionFieldOptions,
  isMetricImmediateEligible,
  matchFieldOption,
  metricDescription,
  metricDisplayName,
  metricGroupDescription,
  metricGroupLabel,
  resolveDefaultFieldSelection,
} from '@/lib/api/evaluation-types'
import {
  computeDefaultEvalName,
  customModelNames,
  localizedEvalConfigName,
} from '@/lib/evaluation/evalName'
import { isHumanMethod } from '@/lib/evaluation/humanGradedMetrics'
import { useSlot } from '@/lib/extensions/slots'
import { getWizardEvaluationEditHook } from '@/lib/extensions/wizardTemplates'
import { useFeatureFlagMap } from '@/lib/featureFlags'
import { OutputField } from '@/lib/labelConfig/fieldExtractor'
import { DEFAULT_MODEL_ID } from '@/lib/modelDefaults'
import { ChevronDownIcon, ChevronUpIcon } from '@heroicons/react/24/outline'
import { createElement, Fragment, useEffect, useMemo, useState } from 'react'

interface StepEvaluationMethodsProps {
  evaluationConfigs: EvaluationConfig[]
  onEvaluationConfigsChange: (configs: EvaluationConfig[]) => void
  immediateEvaluationEnabled: boolean
  onImmediateEvaluationChange: (val: boolean) => void
  annotationFields: OutputField[]
  dataColumns: string[]
  selectedModelIds: string[]
  /** Raw wizard state + updater, only for extension slots hosted by this
   *  step (the exam-level Notenschlüssel). Same convention as
   *  StepDataImport's structured-exam tab. */
  wizardData?: Record<string, any>
  onWizardChange?: (partial: Record<string, any>) => void
}

const LLM_JUDGE_CATEGORY = 'LLM-as-Judge'

export function StepEvaluationMethods({
  evaluationConfigs,
  onEvaluationConfigsChange,
  immediateEvaluationEnabled,
  onImmediateEvaluationChange,
  annotationFields,
  dataColumns,
  selectedModelIds,
  wizardData,
  onWizardChange,
}: StepEvaluationMethodsProps) {
  const { t } = useI18n()
  const { models } = useModels()
  // A custom judge appears in method names under its own name.
  const modelName = useMemo(() => customModelNames(models), [models])
  // Extended: the exam's Notenschlüssel as a section of this step. The slice
  // it writes is handed to a post-create hook once the project exists;
  // community builds register nothing and the step is unchanged.
  const GradeScaleSection = useSlot('ProjectWizardEvaluationGradeScale')
  // Extended: project-wide judge settings right below the immediate
  // evaluation toggle (the KI margin notes). The slot reads and writes the
  // wizard's evaluationConfigs through the same state + updater pair.
  const EvaluationSettings = useSlot('ProjectWizardEvaluationSettings')
  // Extended: a choice of grading presets at the top of the step (an exam's
  // grading approach). Choosing one sets the evaluation configs below
  // through the same state + updater pair; the user can adjust them after.
  const EvaluationPresets = useSlot('ProjectWizardEvaluationPresets')
  const [expandedMetric, setExpandedMetric] = useState<string | null>(null)

  // A metric of a feature flag the viewer has off is not offered.
  const flags = useFeatureFlagMap()
  const groupedMetrics = getGroupedMetrics(flags)
  const metricDefinitions = getMetricDefinitions()

  const selectedMetrics = new Set(evaluationConfigs.map((c) => c.metric))

  // Build prediction field options from label_config output fields
  // One builder for every surface (see `evaluation-types.ts`). This step used
  // to hand-roll its own lists and offered NO human prediction field at all,
  // so a judge that grades a submitted answer could not be configured here:
  // the resulting config pointed at model generations an exam never has and
  // graded nothing, silently. The label_config being authored is the only
  // field source at wizard time - no project or data exists yet - so the same
  // names serve both roles.
  const fieldNames = annotationFields.map((f) => f.name)
  const predictionOptions = buildPredictionFieldOptions({
    model_response_fields: fieldNames,
    human_annotation_fields: fieldNames,
  })
  const referenceOptions = buildReferenceFieldOptions({
    human_annotation_fields: fieldNames,
    reference_fields: dataColumns,
  })
  // The human and the model option for one field share a name, so the
  // prediction picker heads them by role instead of a flat list.
  const predictionOptionGroups = groupPredictionFieldOptions(predictionOptions)

  const typeByName = new Map(annotationFields.map((f) => [f.name, f.type]))
  const labelFor = (opt: FieldOption): string => {
    if (opt.labelKey) return t(opt.labelKey)
    if (opt.kind === 'data')
      return t('projects.creation.wizard.dataFieldOption', { field: opt.value })
    if (opt.kind === 'human') {
      const base = getBaseFieldName(opt.value)
      const type = typeByName.get(base)
      return type ? `${base} (${type})` : opt.label
    }
    return opt.label
  }

  // A stored value the pickers spell differently (a preset's bare `loesung`
  // or `task.musterloesung`) is shown as the option it stands for, so the
  // trigger names that option instead of a raw value matching none. The
  // stored config stays as it is until the user picks another option.
  const shownFieldValue = (
    stored: string | undefined,
    options: FieldOption[],
    role: 'prediction' | 'reference',
    declared?: string[],
  ): string =>
    stored
      ? (matchFieldOption(stored, options, role, declared)?.value ?? stored)
      : ''

  const defaultPrediction =
    predictionOptions.length > 0 ? predictionOptions[0].value : ''
  const defaultReference =
    referenceOptions.length > 0 ? referenceOptions[0].value : ''

  // A change the user makes in the method list below. A registered edit
  // hook (extended: an exam's grading becomes "set up by hand") adds its
  // partial to the same update; without one it is a plain config change.
  const editConfigs = (next: EvaluationConfig[]) => {
    const hook = getWizardEvaluationEditHook()
    const extra =
      hook && wizardData && onWizardChange
        ? hook({ ...wizardData, evaluationConfigs: next })
        : null
    if (extra && onWizardChange) {
      onWizardChange({ ...extra, evaluationConfigs: next })
    } else {
      onEvaluationConfigsChange(next)
    }
  }

  const toggleMetric = (metricKey: string) => {
    if (selectedMetrics.has(metricKey)) {
      editConfigs(evaluationConfigs.filter((c) => c.metric !== metricKey))
    } else {
      const def = metricDefinitions[metricKey]
      if (!def) return

      const defaultParams: Record<string, any> = def.default_parameters
        ? { ...def.default_parameters }
        : {}
      // The judge picker below displays the shared default model for a
      // config that names none, but the worker runs such a config on its own
      // fallback model. Store what the picker shows, so the judge that grades
      // is the judge the user saw.
      if (
        def.category === LLM_JUDGE_CATEGORY &&
        !defaultParams.judge_model &&
        !defaultParams.judges &&
        models.some((m) => m.id === DEFAULT_MODEL_ID)
      ) {
        defaultParams.judge_model = DEFAULT_MODEL_ID
      }

      editConfigs([
        ...evaluationConfigs,
        {
          id: generateEvaluationId(metricKey),
          metric: metricKey,
          display_name: computeDefaultEvalName(
            def,
            defaultParams,
            metricKey,
            modelName,
          ),
          prediction_fields: resolveDefaultFieldSelection(
            def.default_prediction_fields,
            predictionOptions,
            defaultPrediction,
          ),
          reference_fields: resolveDefaultFieldSelection(
            def.default_reference_fields,
            referenceOptions,
            defaultReference,
          ),
          enabled: true,
          metric_parameters:
            Object.keys(defaultParams).length > 0 ? defaultParams : undefined,
        },
      ])
    }
  }

  // Keyed by config ID, not metric: a metric can carry several configs at
  // once (e.g. the synthetic prefill's free/paid Falllösung judge pair), and
  // each must stay individually editable.
  const updateConfig = (
    configId: string,
    field: keyof EvaluationConfig,
    value: any,
  ) => {
    editConfigs(
      evaluationConfigs.map((c) =>
        c.id === configId ? { ...c, [field]: value } : c,
      ),
    )
  }

  // Derived from the RAW inputs, not the option lists: the two bulk selectors
  // are unconditional, so `predictionOptions.length` is always >= 2 and would
  // report "has fields" for a project that has none, hiding the notice below
  // and offering a field mapping with nothing to map.
  const hasFieldOptions = annotationFields.length > 0 || dataColumns.length > 0
  const isKorrekturClassicSelected = selectedMetrics.has('korrektur_classic')
  // Immediate evaluation runs the automatic methods after a submission. With
  // only human methods chosen (a grading without AI) it has nothing to run,
  // so the toggle is hidden and switched off rather than left on.
  const hasAutomaticMethod =
    evaluationConfigs.length === 0 ||
    evaluationConfigs.some((c) => !isHumanMethod(c.metric))
  useEffect(() => {
    if (!hasAutomaticMethod && immediateEvaluationEnabled) {
      onImmediateEvaluationChange(false)
    }
  }, [
    hasAutomaticMethod,
    immediateEvaluationEnabled,
    onImmediateEvaluationChange,
  ])
  const korrekturClassicConfig = evaluationConfigs.find(
    (c) => c.metric === 'korrektur_classic',
  )

  const DEFAULT_KORREKTUR_LABELS = [
    { value: 'Error', background: '#FF6B6B' },
    { value: 'Correct', background: '#4ECDC4' },
    { value: 'Suggestion', background: '#FFEAA7' },
  ]

  const getKorrekturLabels = (): Array<{
    value: string
    background: string
  }> => {
    const params = (korrekturClassicConfig?.metric_parameters as any) || {}
    const labels = params.highlight_labels
    if (Array.isArray(labels) && labels.length > 0) return labels
    return DEFAULT_KORREKTUR_LABELS
  }

  const setKorrekturLabels = (
    labels: Array<{ value: string; background: string }>,
  ) => {
    if (!korrekturClassicConfig) return
    updateConfig(korrekturClassicConfig.id, 'metric_parameters', {
      ...(korrekturClassicConfig.metric_parameters as any),
      highlight_labels: labels,
    })
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="mb-2 text-2xl font-semibold text-zinc-900 dark:text-white">
          {t('projects.creation.wizard.step7.title')}
        </h2>
        <p className="text-zinc-600 dark:text-zinc-400">
          {t('projects.creation.wizard.step7.subtitle')}
        </p>
      </div>

      {EvaluationPresets && wizardData && onWizardChange
        ? createElement(EvaluationPresets, {
            data: wizardData,
            onChange: onWizardChange,
          })
        : null}

      {/* Immediate evaluation toggle: only while some chosen method runs
          automatically; under human grading alone it has nothing to run. */}
      {hasAutomaticMethod && (
        <div className="flex items-center justify-between">
          <Label htmlFor="wizard-immediate-evaluation">
            {t('projects.creation.wizard.step7.immediateEvaluation')}
          </Label>
          <input
            id="wizard-immediate-evaluation"
            data-testid="wizard-immediate-evaluation"
            type="checkbox"
            checked={immediateEvaluationEnabled}
            onChange={(e) => onImmediateEvaluationChange(e.target.checked)}
            className="h-4 w-4 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500 dark:border-zinc-600"
          />
        </div>
      )}

      {EvaluationSettings && wizardData && onWizardChange
        ? createElement(EvaluationSettings, {
            data: wizardData,
            onChange: onWizardChange,
            immediateEvaluationEnabled,
          })
        : null}

      {/* Selected metrics summary */}
      {evaluationConfigs.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {evaluationConfigs.map((config) => (
            <Badge key={config.id} variant="default" className="text-xs">
              {config.display_name
                ? localizedEvalConfigName(config, t, undefined, modelName)
                : config.metric}
            </Badge>
          ))}
        </div>
      )}

      {/* Metric groups, each collapsed until opened */}
      <div className="space-y-3">
        {groupedMetrics.map((group) => {
          const groupSelected = group.metrics.filter((m) =>
            selectedMetrics.has(m),
          ).length
          return (
            <Collapsible
              key={group.name}
              title={metricGroupLabel(group, t)}
              badge={
                groupSelected > 0
                  ? t('projects.creation.wizard.step7.groupSelected', {
                      count: groupSelected,
                    })
                  : undefined
              }
              data-testid={`wizard-metric-group-${group.name}`}
            >
              <p className="mb-3 text-xs text-zinc-500 dark:text-zinc-400">
                {metricGroupDescription(group, t)}
              </p>

              <div className="space-y-2">
                {group.metrics.map((metricKey) => {
                  const def = metricDefinitions[metricKey]
                  if (!def) return null

                  const isSelected = selectedMetrics.has(metricKey)
                  // ALL configs of this metric — usually one, but pairs exist
                  // (tier-selected judge configs); each gets its own editor.
                  const metricConfigs = evaluationConfigs.filter(
                    (c) => c.metric === metricKey,
                  )
                  const isExpanded = expandedMetric === metricKey

                  return (
                    <div key={metricKey}>
                      <div
                        className="flex items-center justify-between"
                        data-testid={`wizard-metric-${metricKey}`}
                      >
                        <div className="flex-1">
                          <p className="flex items-center gap-2 text-sm font-medium text-zinc-900 dark:text-white">
                            {metricDisplayName(def, t)}
                            {immediateEvaluationEnabled &&
                              !isMetricImmediateEligible(metricKey) && (
                                <span
                                  title={t(
                                    'projects.creation.wizard.step7.batchOnlyHint',
                                  )}
                                  className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-medium text-amber-700 dark:bg-amber-900/30 dark:text-amber-400"
                                  data-testid={`metric-batch-only-${metricKey}`}
                                >
                                  {t(
                                    'projects.creation.wizard.step7.batchOnly',
                                  )}
                                </span>
                              )}
                          </p>
                          <p
                            id={`wizard-metric-${metricKey}-description`}
                            className="text-xs text-zinc-500 dark:text-zinc-400"
                          >
                            {metricDescription(def, t)}
                          </p>
                        </div>
                        <div className="flex items-center gap-2">
                          {isSelected && hasFieldOptions && (
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedMetric(isExpanded ? null : metricKey)
                              }
                              aria-expanded={isExpanded}
                              aria-label={t(
                                isExpanded
                                  ? 'projects.creation.wizard.step7.hideFieldMapping'
                                  : 'projects.creation.wizard.step7.showFieldMapping',
                                { metric: metricDisplayName(def, t) },
                              )}
                              className="text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-300"
                            >
                              {isExpanded ? (
                                <ChevronUpIcon className="h-4 w-4" />
                              ) : (
                                <ChevronDownIcon className="h-4 w-4" />
                              )}
                            </button>
                          )}
                          <input
                            type="checkbox"
                            id={`wizard-metric-${metricKey}-checkbox`}
                            checked={isSelected}
                            onChange={() => toggleMetric(metricKey)}
                            aria-label={metricDisplayName(def, t)}
                            aria-describedby={`wizard-metric-${metricKey}-description`}
                            className="h-4 w-4 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500 dark:border-zinc-600"
                          />
                        </div>
                      </div>

                      {/* Field mapping (expanded) — one editor per config of
                        this metric, so pairs stay individually editable. */}
                      {isSelected &&
                        isExpanded &&
                        hasFieldOptions &&
                        metricConfigs.map((config, configIndex) => (
                          <ItemGroup
                            key={config.id}
                            className="mt-2 ml-4 space-y-3 p-3"
                            data-testid={`wizard-metric-config-${metricKey}-${configIndex}`}
                          >
                            {metricConfigs.length > 1 && (
                              <p className="flex items-center gap-2 text-xs font-semibold text-zinc-700 dark:text-zinc-300">
                                {config.display_name
                                  ? localizedEvalConfigName(
                                      config,
                                      t,
                                      undefined,
                                      modelName,
                                    )
                                  : `${def.display_name} ${configIndex + 1}`}
                                {config.variant && (
                                  <span className="rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400">
                                    {config.variant}
                                  </span>
                                )}
                              </p>
                            )}
                            <div>
                              <Label
                                className="text-xs"
                                htmlFor={`wizard-metric-${config.id}-name`}
                              >
                                {t('projects.creation.wizard.step7.name')}
                              </Label>
                              <Input
                                id={`wizard-metric-${config.id}-name`}
                                type="text"
                                value={config.display_name || ''}
                                placeholder={
                                  computeDefaultEvalName(
                                    def,
                                    config.metric_parameters,
                                    metricKey,
                                    modelName,
                                  ) ||
                                  t(
                                    'projects.creation.wizard.step7.namePlaceholder',
                                  )
                                }
                                onChange={(e) =>
                                  updateConfig(
                                    config.id,
                                    'display_name',
                                    e.target.value,
                                  )
                                }
                                className="mt-1 h-8"
                                data-testid={
                                  configIndex === 0
                                    ? `wizard-metric-name-${metricKey}`
                                    : `wizard-metric-name-${metricKey}-${configIndex}`
                                }
                              />
                            </div>

                            {predictionOptions.length > 0 && (
                              <div>
                                <Label
                                  className="text-xs"
                                  htmlFor={`wizard-metric-${config.id}-prediction`}
                                >
                                  {t(
                                    'projects.creation.wizard.step7.predictionField',
                                  )}
                                </Label>
                                <Select
                                  searchable
                                  value={shownFieldValue(
                                    config.prediction_fields[0],
                                    predictionOptions,
                                    'prediction',
                                    def.default_prediction_fields,
                                  )}
                                  onValueChange={(val) =>
                                    updateConfig(
                                      config.id,
                                      'prediction_fields',
                                      [val],
                                    )
                                  }
                                >
                                  <SelectTrigger
                                    id={`wizard-metric-${config.id}-prediction`}
                                  >
                                    <SelectValue />
                                  </SelectTrigger>
                                  <SelectContent>
                                    {predictionOptionGroups.map((group) => (
                                      <Fragment key={group.kind}>
                                        <SelectGroupLabel>
                                          {t(group.labelKey)}
                                        </SelectGroupLabel>
                                        {group.options.map((opt) => (
                                          <SelectItem
                                            key={opt.value}
                                            value={opt.value}
                                            // "All model responses" before
                                            // "All human annotations".
                                            pinned={group.kind === 'special'}
                                          >
                                            {labelFor(opt)}
                                          </SelectItem>
                                        ))}
                                      </Fragment>
                                    ))}
                                  </SelectContent>
                                </Select>
                              </div>
                            )}

                            {referenceOptions.length > 0 && (
                              <div>
                                <Label
                                  className="text-xs"
                                  htmlFor={`wizard-metric-${config.id}-reference`}
                                >
                                  {t(
                                    'projects.creation.wizard.step7.referenceField',
                                  )}
                                </Label>
                                <Select
                                  searchable
                                  value={shownFieldValue(
                                    config.reference_fields[0],
                                    referenceOptions,
                                    'reference',
                                  )}
                                  onValueChange={(val) =>
                                    updateConfig(
                                      config.id,
                                      'reference_fields',
                                      [val],
                                    )
                                  }
                                >
                                  <SelectTrigger
                                    id={`wizard-metric-${config.id}-reference`}
                                  >
                                    <SelectValue />
                                  </SelectTrigger>
                                  <SelectContent>
                                    {referenceOptions.map((opt) => (
                                      <SelectItem
                                        key={opt.value}
                                        value={opt.value}
                                      >
                                        {labelFor(opt)}
                                      </SelectItem>
                                    ))}
                                  </SelectContent>
                                </Select>
                              </div>
                            )}

                            {def.category === LLM_JUDGE_CATEGORY &&
                              models.length > 0 && (
                                <div>
                                  <Label
                                    className="text-xs"
                                    htmlFor={`wizard-metric-${config.id}-judge-model`}
                                  >
                                    {t(
                                      'projects.creation.wizard.step7.judgeModel',
                                    )}
                                  </Label>
                                  <Select
                                    searchable
                                    keepOrder
                                    value={
                                      (config.metric_parameters as any)
                                        ?.judge_model ||
                                      // Preselect the shared default, but only when the
                                      // catalog actually offers it — a value with no
                                      // matching SelectItem renders as a blank trigger.
                                      (models.some(
                                        (m) => m.id === DEFAULT_MODEL_ID,
                                      )
                                        ? DEFAULT_MODEL_ID
                                        : '')
                                    }
                                    onValueChange={(val) =>
                                      updateConfig(
                                        config.id,
                                        'metric_parameters',
                                        {
                                          ...config.metric_parameters,
                                          judge_model: val,
                                        },
                                      )
                                    }
                                  >
                                    <SelectTrigger
                                      id={`wizard-metric-${config.id}-judge-model`}
                                    >
                                      <SelectValue
                                        placeholder={t(
                                          'projects.creation.wizard.step7.selectJudgeModel',
                                        )}
                                      />
                                    </SelectTrigger>
                                    <SelectContent>
                                      {renderProviderGroupedOptions(
                                        models,
                                        (m) => (
                                          <SelectItem key={m.id} value={m.id}>
                                            {m.name}
                                          </SelectItem>
                                        ),
                                      )}
                                    </SelectContent>
                                  </Select>
                                </div>
                              )}
                          </ItemGroup>
                        ))}
                    </div>
                  )
                })}
              </div>
            </Collapsible>
          )
        })}
      </div>

      {/* Korrektur Classic config: editable highlight labels */}
      {isKorrekturClassicSelected && korrekturClassicConfig && (
        // A section of the step like the method groups above: no frame.
        <section className="space-y-3">
          <div>
            <h3 className="text-sm font-semibold text-zinc-900 dark:text-white">
              {t('projects.creation.wizard.korrekturLabels.title')}
            </h3>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              {t('projects.creation.wizard.korrekturLabels.description')}
            </p>
          </div>
          <div className="space-y-2">
            {getKorrekturLabels().map((label, index) => (
              <div key={index} className="flex items-center gap-2">
                <input
                  type="color"
                  id={`wizard-korrektur-label-${index}-color`}
                  aria-label={t(
                    'projects.creation.wizard.korrekturLabels.colorLabel',
                    { number: index + 1 },
                  )}
                  value={label.background}
                  onChange={(e) => {
                    const updated = [...getKorrekturLabels()]
                    updated[index] = {
                      ...updated[index],
                      background: e.target.value,
                    }
                    setKorrekturLabels(updated)
                  }}
                  // eslint-disable-next-line no-restricted-syntax -- colour swatch of the native colour picker
                  className="h-8 w-8 cursor-pointer rounded border border-zinc-300 dark:border-zinc-600"
                />
                <Input
                  type="text"
                  id={`wizard-korrektur-label-${index}-name`}
                  aria-label={t(
                    'projects.creation.wizard.korrekturLabels.nameLabel',
                    { number: index + 1 },
                  )}
                  value={label.value}
                  onChange={(e) => {
                    const updated = [...getKorrekturLabels()]
                    updated[index] = {
                      ...updated[index],
                      value: e.target.value,
                    }
                    setKorrekturLabels(updated)
                  }}
                  placeholder={t(
                    'projects.creation.wizard.korrekturLabels.namePlaceholder',
                  )}
                  className="h-8 flex-1"
                />
                <button
                  type="button"
                  onClick={() => {
                    setKorrekturLabels(
                      getKorrekturLabels().filter((_, i) => i !== index),
                    )
                  }}
                  className="text-zinc-400 hover:text-red-500"
                  aria-label={t(
                    'projects.creation.wizard.korrekturLabels.remove',
                  )}
                >
                  &times;
                </button>
              </div>
            ))}
            <button
              type="button"
              onClick={() => {
                const existing = getKorrekturLabels()
                const next =
                  DEFAULT_KORREKTUR_LABELS[
                    existing.length % DEFAULT_KORREKTUR_LABELS.length
                  ]
                setKorrekturLabels([
                  ...existing,
                  {
                    value: `Label ${existing.length + 1}`,
                    background: next.background,
                  },
                ])
              }}
              className="text-sm text-emerald-600 hover:text-emerald-700 dark:text-emerald-400"
            >
              {t('projects.creation.wizard.korrekturLabels.add')}
            </button>
          </div>
        </section>
      )}

      {!hasFieldOptions && (
        <Alert variant="info">
          <p className="text-sm">
            {t('projects.creation.wizard.step7.noFieldsNote')}
          </p>
        </Alert>
      )}

      <Alert variant="info">
        <p className="text-sm">
          {t('projects.creation.wizard.step7.advancedNote')}
        </p>
      </Alert>

      {/* createElement, not JSX: a slot component is looked up during render,
          which the React-Compiler lint rule react-hooks/static-components
          rejects as a JSX element type. */}
      {GradeScaleSection && wizardData && onWizardChange
        ? createElement(GradeScaleSection, {
            data: wizardData,
            onChange: onWizardChange,
          })
        : null}
    </div>
  )
}
