/**
 * EvaluationBuilder Component
 *
 * Configured evaluation methods as a compact list; creating or editing one
 * opens a step-by-step dialog (EvaluationMethodDialog).
 * Supports N:M field mappings where multiple prediction fields can be
 * evaluated against multiple reference fields with different metrics.
 *
 * Best practices incorporated from industry research:
 * - Declarative configuration for reproducibility
 * - Live preview during configuration
 * - Per-metric parameters with sensible defaults
 * - Multi-reference aggregation support
 * - Clear validation feedback
 *
 * Issue #483 - Phase 8: Multi-Field Evaluation Mapping
 */

'use client'

import { BatchOnlyBadge } from '@/components/evaluation/BatchOnlyBadge'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { Checkbox } from '@/components/shared/Checkbox'
import { Input } from '@/components/shared/Input'
import { renderProviderGroupedOptions } from '@/components/shared/ProviderGroupedOptions'
import {
  Select,
  SelectContent,
  SelectGroupLabel,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useToast } from '@/components/shared/Toast'
import { useI18n } from '@/contexts/I18nContext'
import { api } from '@/lib/api'
import {
  type AvailableEvaluationFields,
  buildPredictionFieldOptions,
  CustomCriteriaDefinition,
  dedupeFieldSelection,
  type EvaluationConfig,
  type FieldOption,
  type FieldTypeInfo,
  generateEvaluationId,
  getFieldLabel,
  getMetricDefinitions,
  HUMAN_FIELD_PREFIX,
  isMetricImmediateEligible,
  LLM_JUDGE_TEMPLATES,
  metricDisplayName,
  MODEL_FIELD_PREFIX,
  shownFieldSelection,
  toggleFieldSelection,
} from '@/lib/api/evaluation-types'
import { MaxTokensInput } from '@/lib/evaluation/MaxTokensInput'
import { TemperatureInput } from '@/lib/evaluation/TemperatureInput'
import {
  computeDefaultEvalName,
  customModelNames,
  localizedEvalConfigName,
} from '@/lib/evaluation/evalName'
import { useJudgeModelHelpers } from '@/lib/evaluation/judgeModelHelpers'
import { getMetricEditor } from '@/lib/extensions/metricEditors'
import { DEFAULT_MODEL_ID } from '@/lib/modelDefaults'
import {
  InformationCircleIcon,
  PencilIcon,
  PlusIcon,
  TrashIcon,
} from '@heroicons/react/24/outline'
import Link from 'next/link'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { DimensionsEditor } from './DimensionsEditor'
import { FieldMappingEditor } from './FieldMappingEditor'
import { PromptTemplateEditor } from './PromptTemplateEditor'
import { TextPatternEditor, textPatternReady } from './TextPatternEditor'
import {
  EvaluationMethodDialog,
  type EvaluationMethodStepNavItem,
} from './builder/EvaluationMethodDialog'
import { JudgeEnsembleControl } from './builder/JudgeEnsembleControl'
import { MetricEditorHost } from './builder/MetricEditorHost'
import { MetricStep } from './builder/MetricStep'
import { PredictionFieldsStep } from './builder/PredictionFieldsStep'
import { ReferenceFieldsStep } from './builder/ReferenceFieldsStep'
import { ReviewStep } from './builder/ReviewStep'

interface EvaluationBuilderProps {
  projectId: string
  availableFields: AvailableEvaluationFields
  evaluations: EvaluationConfig[]
  onEvaluationsChange: (evaluations: EvaluationConfig[]) => void
  onSave?: () => void
  saving?: boolean
  /** Optional: 3-mode pre-fill strategy from the project's
   * Evaluation Defaults SubSection. Threaded through to
   * `getJudgeModelDefaults` whenever the user picks a new judge. */
  defaultsMode?: 'recommended' | 'minimum' | 'custom'
  customTemp?: number
  customMaxTokens?: number
  /** The project grades on submit (`immediate_evaluation_enabled`): methods
   * that never run then (`isMetricImmediateEligible` false) are marked
   * "batch only" in the list and the metric picker. */
  immediateEvaluation?: boolean
}

type WizardStep =
  'metric' | 'prediction_fields' | 'reference_fields' | 'parameters' | 'review'

const WIZARD_STEPS: WizardStep[] = [
  'metric',
  'prediction_fields',
  'reference_fields',
  'parameters',
  'review',
]

// Short names of the steps in the dialog's step navigation.
const STEP_NAV_LABEL_KEYS: Record<WizardStep, string> = {
  metric: 'evaluationBuilder.nav.metric',
  prediction_fields: 'evaluationBuilder.nav.predictionFields',
  reference_fields: 'evaluationBuilder.nav.referenceFields',
  parameters: 'evaluationBuilder.nav.parameters',
  review: 'evaluationBuilder.nav.review',
}

interface NewEvaluationState {
  metric: string
  /** Optional user-supplied custom name. Empty ⇒ use computed default. */
  display_name?: string
  prediction_fields: string[]
  reference_fields: string[]
  metric_parameters: Record<string, any>
}

const INITIAL_EVALUATION_STATE: NewEvaluationState = {
  metric: '',
  display_name: '',
  prediction_fields: [],
  reference_fields: [],
  metric_parameters: {},
}

export function EvaluationBuilder({
  projectId,
  availableFields,
  evaluations,
  onEvaluationsChange,
  onSave,
  saving = false,
  defaultsMode = 'recommended',
  customTemp,
  customMaxTokens,
  immediateEvaluation = false,
}: EvaluationBuilderProps) {
  const { t } = useI18n()
  const {
    judgeModels,
    getThinkingConfig,
    getJudgeModelDefaults,
    getModelConstraints,
  } = useJudgeModelHelpers()
  // A custom judge appears in method names under its own name.
  const modelName = useMemo(() => customModelNames(judgeModels), [judgeModels])

  // max_tokens for a freshly picked judge model: the model's default budget,
  // raised to the metric's declared floor (`min_max_tokens`, e.g. a
  // step-by-step judge that needs its whole sheet in one answer) and capped
  // at the model's own limit when the two conflict.
  const clampJudgeMaxTokens = (
    metric: string,
    modelId: string,
    value: number | undefined,
  ): number | undefined => {
    const floor = getMetricDefinitions()[metric]?.min_max_tokens ?? 0
    // No default and no floor: leave the field unset, as before.
    if (value === undefined && floor === 0) return undefined
    const cap = getModelConstraints(modelId).maxTokens.max
    return Math.min(Math.max(value ?? floor, floor), cap)
  }

  const [isAddingNew, setIsAddingNew] = useState(false)
  const [currentStep, setCurrentStep] = useState<WizardStep>('metric')
  const [newEvaluation, setNewEvaluation] = useState<NewEvaluationState>(
    INITIAL_EVALUATION_STATE,
  )
  const thinkingConfig = getThinkingConfig(
    newEvaluation.metric_parameters.judge_model || DEFAULT_MODEL_ID,
  )
  const hasEffortConfig = thinkingConfig?.type === 'effort'
  const effortValues = thinkingConfig?.values ?? ['low', 'medium', 'high']
  const selectedEffort = effortValues.includes(
    newEvaluation.metric_parameters.reasoning_effort,
  )
    ? newEvaluation.metric_parameters.reasoning_effort
    : String(thinkingConfig?.default ?? 'medium')
  const [editingId, setEditingId] = useState<string | null>(null)
  // The draft as the dialog opened it (plus the defaults a metric editor
  // writes as it mounts): closing with a different draft asks before the
  // changes are thrown away.
  const [openedDraft, setOpenedDraft] = useState<NewEvaluationState>(
    INITIAL_EVALUATION_STATE,
  )
  // Inner showEvaluationModal removed — the page-level Evaluation card
  // footer is the single trigger for the run modal. See the comment near
  // where the button used to live (end of this component).
  const draftDirty =
    JSON.stringify(newEvaluation) !== JSON.stringify(openedDraft)
  // A metric editor's change to the whole method list, applied on save.
  const saveTransform = useRef<
    ((configs: EvaluationConfig[]) => EvaluationConfig[]) | null
  >(null)
  const { addToast } = useToast()

  const renderTemperatureInput = () => (
    <TemperatureInput
      judgeModelId={
        newEvaluation.metric_parameters.judge_model || DEFAULT_MODEL_ID
      }
      value={newEvaluation.metric_parameters.temperature}
      onChange={(temperature) =>
        setNewEvaluation((prev) => ({
          ...prev,
          metric_parameters: { ...prev.metric_parameters, temperature },
        }))
      }
    />
  )

  // Judge picker options: the catalog models under their providers, in
  // catalog order (lib/modelOrder), then a Custom section (BYOM). Models
  // without an is_official field count as official (back-compat).
  const officialJudges = useMemo(
    () => judgeModels.filter((m) => m.is_official !== false),
    [judgeModels],
  )
  const customJudges = useMemo(
    () => judgeModels.filter((m) => m.is_official === false),
    [judgeModels],
  )
  // A custom judge whose key the user has not stored cannot run — render it
  // disabled (has_credential already ORs personal + usable org keys).
  const isJudgeMissingCredential = (m: (typeof judgeModels)[number]) =>
    m.is_official === false &&
    m.requires_api_key === true &&
    m.has_credential === false
  const renderJudgeModelOptions = () => (
    <>
      {renderProviderGroupedOptions(officialJudges, (model) => (
        <SelectItem key={model.id} value={model.id}>
          {model.name} ({model.provider})
        </SelectItem>
      ))}
      {customJudges.length > 0 && (
        <SelectGroupLabel>
          {t('customModels.picker.customSection')}
        </SelectGroupLabel>
      )}
      {customJudges.map((model) => {
        const missing = isJudgeMissingCredential(model)
        return (
          <SelectItem
            key={model.id}
            value={model.id}
            disabled={missing}
            textValue={`${model.name} (${model.provider})`}
          >
            {model.name} ({model.provider})
            {missing && (
              <span className="ml-2 text-xs text-amber-600">
                {t('customModels.picker.missingKey')}
              </span>
            )}
          </SelectItem>
        )
      })}
    </>
  )

  // One hint line under the judge Select when any custom judge is locked —
  // per-option links don't work inside a disabled Listbox option, so the
  // pointer to /models (community section) lives below the control.
  // Names the locked custom judges. The generic "No API key stored." read as
  // if grading itself lacked a key, even with an official judge selected
  // and a working organization key.
  const renderJudgeCredentialHint = () => {
    const locked = customJudges.filter(isJudgeMissingCredential)
    return locked.length > 0 ? (
      <div
        className="mt-1 text-xs text-amber-600"
        data-testid="judge-credential-hint"
      >
        {t('customModels.picker.lockedCustomJudges', {
          models: locked.map((m) => m.name).join(', '),
        })}{' '}
        <Link href="/models" className="underline hover:text-amber-700">
          {t('customModels.picker.configureKey')}
        </Link>
      </div>
    ) : null
  }

  // Field types for LLM Judge auto-detection
  const [fieldTypes, setFieldTypes] = useState<Record<string, FieldTypeInfo>>(
    {},
  )
  const [detectedAnswerType, setDetectedAnswerType] = useState<string | null>(
    null,
  )

  // Fetch field types for LLM Judge auto-detection
  useEffect(() => {
    const fetchFieldTypes = async () => {
      try {
        const response = await api.get(
          `/evaluations/projects/${projectId}/field-types`,
        )
        if (response.data?.field_types) {
          setFieldTypes(response.data.field_types)
        }
      } catch (error) {
        // Field types endpoint not critical - silently fail
        console.debug('Field types not available:', error)
      }
    }
    fetchFieldTypes()
  }, [projectId])

  // Prediction options come from the shared builder, in the order every
  // picker uses. Its bulk selectors carry an i18n key that this list used to
  // skip, so German pages showed "All model responses".
  const predictionFieldOptions = useMemo(
    () => buildPredictionFieldOptions(availableFields),
    [availableFields],
  )
  const allPredictionOptions = useMemo(
    () =>
      predictionFieldOptions.map((opt) => ({
        value: opt.value,
        label: opt.labelKey ? t(opt.labelKey) : opt.label,
        type: opt.kind as 'special' | 'model' | 'human',
      })),
    [predictionFieldOptions, t],
  )

  // Reference field options
  const referenceOptions = useMemo(() => {
    return availableFields.reference_fields.map((field) => ({
      value: field,
      label: field,
    }))
  }, [availableFields])
  const referenceFieldOptions = useMemo<FieldOption[]>(
    () =>
      availableFields.reference_fields.map((field) => ({
        value: field,
        label: field,
        kind: 'data',
      })),
    [availableFields],
  )

  // A stored config may spell a field unlike the options (a preset's bare
  // `loesung` or `task.musterloesung`). The steps tick the option it stands
  // for, and toggling goes through the same mapping, so ticking that option
  // again cannot add a second spelling of the same field.
  const fieldOptionsFor = (
    fieldType: 'prediction_fields' | 'reference_fields',
  ) =>
    fieldType === 'prediction_fields'
      ? { options: predictionFieldOptions, role: 'prediction' as const }
      : { options: referenceFieldOptions, role: 'reference' as const }
  const shownFields = (
    fieldType: 'prediction_fields' | 'reference_fields',
  ): string[] => {
    const { options, role } = fieldOptionsFor(fieldType)
    return shownFieldSelection(
      newEvaluation[fieldType],
      options,
      role,
      getMetricDefinitions()[newEvaluation.metric]?.default_prediction_fields,
    )
  }

  // Closing keeps the draft in place, so the dialog does not flash back to
  // its first step while it fades out; opening sets a fresh draft.
  const closeWizard = useCallback(() => {
    saveTransform.current = null
    setIsAddingNew(false)
  }, [])

  const openWizard = useCallback(
    (
      draft: NewEvaluationState,
      id: string | null,
      step: WizardStep = 'metric',
    ) => {
      saveTransform.current = null
      setNewEvaluation(draft)
      setOpenedDraft(draft)
      setEditingId(id)
      setDetectedAnswerType(null)
      setCurrentStep(step)
      setIsAddingNew(true)
    },
    [],
  )

  const handleAddEvaluation = useCallback(() => {
    if (!newEvaluation.metric) {
      addToast(t('evaluationBuilder.validation.selectMetric'), 'error')
      return
    }
    if (newEvaluation.prediction_fields.length === 0) {
      addToast(t('evaluationBuilder.validation.selectPrediction'), 'error')
      return
    }
    const metricDef = getMetricDefinitions()[newEvaluation.metric]
    if (
      !metricDef?.reference_free &&
      newEvaluation.reference_fields.length === 0
    ) {
      addToast(t('evaluationBuilder.validation.selectReference'), 'error')
      return
    }
    // The judge picker shows DEFAULT_MODEL_ID when no model was chosen, so the
    // saved config names it too. A judge config without a model used to be
    // graded by a different model than the one on screen.
    const judges = newEvaluation.metric_parameters.judges
    let metricParameters =
      newEvaluation.metric.startsWith('llm_judge_') &&
      !newEvaluation.metric_parameters.judge_model &&
      !(Array.isArray(judges) && judges.length > 0)
        ? { ...newEvaluation.metric_parameters, judge_model: DEFAULT_MODEL_ID }
        : newEvaluation.metric_parameters
    if (
      newEvaluation.metric.startsWith('llm_judge_') &&
      !getMetricEditor(newEvaluation.metric) &&
      !(Array.isArray(judges) && judges.length > 0) &&
      hasEffortConfig
    ) {
      metricParameters = {
        ...metricParameters,
        reasoning_effort: selectedEffort,
      }
    }
    const newConfig: EvaluationConfig = {
      id: editingId || generateEvaluationId(newEvaluation.metric),
      metric: newEvaluation.metric,
      display_name:
        newEvaluation.display_name?.trim() ||
        computeDefaultEvalName(
          metricDef,
          metricParameters,
          newEvaluation.metric,
          modelName,
        ),
      metric_parameters: metricParameters,
      prediction_fields: newEvaluation.prediction_fields,
      reference_fields: metricDef?.reference_free
        ? []
        : dedupeFieldSelection(
            newEvaluation.reference_fields,
            referenceFieldOptions,
            'reference',
          ),
      enabled: true,
      created_at: new Date().toISOString(),
    }

    // An edit overlays only the fields this editor owns on the stored entry,
    // so keys it does not know survive the save, such as the exam tier tag
    // `variant` (free/paid) that pairs two judges into one method.
    const saved = editingId
      ? evaluations.map((e) =>
          e.id === editingId
            ? {
                ...e,
                ...newConfig,
                created_at: e.created_at ?? newConfig.created_at,
              }
            : e,
        )
      : [...evaluations, newConfig]
    onEvaluationsChange(
      saveTransform.current ? saveTransform.current(saved) : saved,
    )

    closeWizard()
    addToast(
      editingId
        ? t('evaluationBuilder.toast.updated')
        : t('evaluationBuilder.toast.added'),
      'success',
    )
  }, [
    newEvaluation,
    selectedEffort,
    hasEffortConfig,
    editingId,
    evaluations,
    onEvaluationsChange,
    closeWizard,
    addToast,
    referenceFieldOptions,
    t,
    modelName,
  ])

  const handleRemoveEvaluation = useCallback(
    (id: string) => {
      onEvaluationsChange(evaluations.filter((e) => e.id !== id))
      addToast(t('evaluationBuilder.toast.deleted'), 'success')
    },
    [evaluations, onEvaluationsChange, addToast, t],
  )

  const handleEditEvaluation = useCallback(
    (evaluation: EvaluationConfig) => {
      // A config written by something other than this builder can be missing
      // keys the builder treats as guaranteed. An extension that appends an
      // entry with only {metric, enabled, metric_parameters} used to crash the
      // wizard on the field step (`prediction_fields.length` of undefined) and,
      // having no `id`, would have been SAVED AS A DUPLICATE rather than
      // updated. Normalise on the way in: missing arrays become empty (the user
      // then picks fields, which the step already requires), and a missing id is
      // synthesised so the save matches this row.
      const editId = evaluation.id || generateEvaluationId(evaluation.metric)
      if (!evaluation.id) {
        onEvaluationsChange(
          evaluations.map((e) => (e === evaluation ? { ...e, id: editId } : e)),
        )
      }
      // Distinguish a user-typed custom name from an auto-generated one so the
      // edit never (a) clobbers a real custom name, nor (b) freezes a stale
      // model into an auto-name when the judge model is changed during the edit.
      // A stored name counts as auto — and is prefilled EMPTY so it recomputes
      // on save — when it matches any name the system itself would have produced:
      // the model-enriched default, the bare metric-definition default (configs
      // that predate this feature / an un-backfilled row), or the raw metric key.
      // Only a genuinely custom name is prefilled into the input.
      const metricDef = getMetricDefinitions()[evaluation.metric]
      const stored = evaluation.display_name || ''
      const autoNames = new Set([
        computeDefaultEvalName(
          metricDef,
          evaluation.metric_parameters || {},
          evaluation.metric,
          modelName,
        ),
        // Written before custom judges were named: the `custom-<uuid>` id.
        computeDefaultEvalName(
          metricDef,
          evaluation.metric_parameters || {},
          evaluation.metric,
        ),
        metricDef?.display_name || '',
        evaluation.metric,
      ])
      const isCustomName = stored !== '' && !autoNames.has(stored)
      openWizard(
        {
          metric: evaluation.metric,
          display_name: isCustomName ? stored : '',
          prediction_fields: evaluation.prediction_fields || [],
          reference_fields: evaluation.reference_fields || [],
          metric_parameters: evaluation.metric_parameters || {},
        },
        editId,
        // An edit usually changes the settings: open on the parameters step
        // (the name and review for a metric without parameters), or on the
        // first field step a config written elsewhere left empty. The step
        // navigation reaches every other step from there.
        !evaluation.prediction_fields?.length
          ? 'prediction_fields'
          : !metricDef?.reference_free && !evaluation.reference_fields?.length
            ? 'reference_fields'
            : metricDef?.supports_parameters
              ? 'parameters'
              : 'review',
      )
    },
    [evaluations, onEvaluationsChange, openWizard, modelName],
  )

  const handleToggleEnabled = useCallback(
    (id: string) => {
      onEvaluationsChange(
        evaluations.map((e) =>
          e.id === id ? { ...e, enabled: !e.enabled } : e,
        ),
      )
    },
    [evaluations, onEvaluationsChange],
  )

  const handleFieldToggle = (
    fieldType: 'prediction_fields' | 'reference_fields',
    value: string,
  ) => {
    const { options, role } = fieldOptionsFor(fieldType)
    setNewEvaluation((prev) => {
      const currentFields = prev[fieldType]
      const declared =
        getMetricDefinitions()[prev.metric]?.default_prediction_fields
      const newFields = toggleFieldSelection(
        currentFields,
        value,
        options,
        role,
        declared,
      )
      const isSelected = newFields.length < currentFields.length

      // For LLM Judge: auto-detect answer type on prediction field selection
      if (
        fieldType === 'prediction_fields' &&
        prev.metric === 'llm_judge' &&
        !isSelected
      ) {
        // Strip source prefix to look up field type info
        const baseField = value.startsWith(MODEL_FIELD_PREFIX)
          ? value.substring(MODEL_FIELD_PREFIX.length)
          : value.startsWith(HUMAN_FIELD_PREFIX)
            ? value.substring(HUMAN_FIELD_PREFIX.length)
            : value
        const fieldTypeInfo = fieldTypes[baseField]
        if (fieldTypeInfo) {
          const answerType = fieldTypeInfo.type
          const template = LLM_JUDGE_TEMPLATES[answerType]
          if (template) {
            setDetectedAnswerType(answerType)
            addToast(
              t('evaluationBuilder.detectedAnswerType', {
                name: t(template.nameKey),
              }),
              'info',
            )
            return {
              ...prev,
              prediction_fields: newFields,
              metric_parameters: {
                ...prev.metric_parameters,
                answer_type: answerType,
                dimensions: template.criteria,
              },
            }
          }
        }
      }

      return {
        ...prev,
        [fieldType]: newFields,
      }
    })
  }

  const handleMetricSelect = (metric: string) => {
    saveTransform.current = null
    setNewEvaluation((prev) => ({
      ...prev,
      metric,
      metric_parameters: getDefaultParameters(metric),
    }))
  }

  const getDefaultParameters = (metric: string): Record<string, any> => {
    // LLM Judge Classic: predefined dimensions - all selected by default
    if (metric === 'llm_judge_classic') {
      return {
        dimensions: [
          'helpfulness',
          'correctness',
          'fluency',
          'coherence',
          'relevance',
          'safety',
          'accuracy',
        ],
        answer_type: null,
        custom_criteria: {},
        custom_prompt_template: '',
        field_mappings: {},
      }
    }

    // LLM Judge Custom: empty config for full user control
    if (metric === 'llm_judge_custom') {
      return {
        dimensions: [],
        answer_type: null,
        custom_criteria: {},
        custom_prompt_template: '',
        field_mappings: {},
      }
    }

    const def = getMetricDefinitions()[metric]
    if (!def) return {}

    // Extended metrics may declare default_parameters at registration time
    // (e.g. Falllösung's max_tokens / score_scale / answer_type). Take those
    // as the base, then layer parameter_schema defaults on top.
    const defaults: Record<string, any> = def.default_parameters
      ? { ...def.default_parameters }
      : {}

    if (def.parameter_schema) {
      Object.entries(def.parameter_schema).forEach(([key, schema]) => {
        if ('default' in (schema as any) && !(key in defaults)) {
          defaults[key] = (schema as any).default
        }
      })
    }

    // Registered llm_judge_* metrics without a dedicated extended editor
    // render the generic judge editor, whose sub-editors expect these keys
    // to exist (same scaffolding llm_judge_custom starts with).
    if (metric.startsWith('llm_judge_') && !getMetricEditor(metric)) {
      for (const [key, empty] of Object.entries({
        dimensions: [],
        custom_criteria: {},
        custom_prompt_template: '',
        field_mappings: {},
      })) {
        if (!(key in defaults)) defaults[key] = empty
      }
    }
    return defaults
  }

  // Whether a step's input is complete enough to move past it.
  const stepIsValid = (step: WizardStep): boolean => {
    switch (step) {
      case 'metric':
        return !!newEvaluation.metric
      case 'prediction_fields':
        return newEvaluation.prediction_fields.length > 0
      case 'reference_fields':
        return newEvaluation.reference_fields.length > 0
      case 'parameters':
        if (newEvaluation.metric === 'text_pattern') {
          return textPatternReady(newEvaluation.metric_parameters)
        }
        // Classic LLM Judge: require at least one dimension
        if (newEvaluation.metric === 'llm_judge_classic') {
          const dimensions = newEvaluation.metric_parameters.dimensions || []
          const customCriteria =
            newEvaluation.metric_parameters.custom_criteria || {}
          return dimensions.length > 0 || Object.keys(customCriteria).length > 0
        }
        // Generic judge metrics (llm_judge_custom + any llm_judge_* without
        // a dedicated extended editor): require either a custom prompt OR
        // custom criteria — without both, the worker would judge with its
        // generic default prompt, which is never what these metrics mean.
        if (
          newEvaluation.metric.startsWith('llm_judge_') &&
          !getMetricEditor(newEvaluation.metric)
        ) {
          const customPrompt =
            newEvaluation.metric_parameters.custom_prompt_template || ''
          const customCriteria =
            newEvaluation.metric_parameters.custom_criteria || {}
          return (
            customPrompt.trim().length > 0 ||
            Object.keys(customCriteria).length > 0
          )
        }
        return true
      case 'review':
        return true
      default:
        return false
    }
  }

  // A reference-free metric has no reference step, a metric without
  // parameters no parameters step.
  // Before a metric is chosen every step is listed.
  const stepIsSkipped = (step: WizardStep): boolean => {
    const metricDef = getMetricDefinitions()[newEvaluation.metric]
    if (!newEvaluation.metric) return false
    if (step === 'reference_fields') return !!metricDef?.reference_free
    if (step === 'parameters') return !metricDef?.supports_parameters
    return false
  }

  const stepAfter = (direction: 1 | -1): WizardStep | null => {
    let index = WIZARD_STEPS.indexOf(currentStep) + direction
    while (index >= 0 && index < WIZARD_STEPS.length) {
      if (!stepIsSkipped(WIZARD_STEPS[index])) return WIZARD_STEPS[index]
      index += direction
    }
    return null
  }

  const goToNextStep = () => {
    const next = stepAfter(1)
    if (next && stepIsValid(currentStep)) setCurrentStep(next)
  }

  const goToPreviousStep = () => {
    const previous = stepAfter(-1)
    if (previous) setCurrentStep(previous)
  }

  // The steps the chosen metric uses, in order.
  const visibleSteps = WIZARD_STEPS.filter((step) => !stepIsSkipped(step))

  // A step may be opened once every step before it is filled in, so an edit
  // can jump straight to any step and a new method to the ones done so far.
  const stepIsReachable = (step: WizardStep): boolean =>
    visibleSteps
      .slice(0, visibleSteps.indexOf(step))
      .every((earlier) => stepIsValid(earlier))

  // Saving needs every step before the review; the review only adds the
  // optional name.
  const canSave = visibleSteps
    .filter((step) => step !== 'review')
    .every((step) => stepIsValid(step))

  const goToStep = (step: string) => {
    const target = step as WizardStep
    if (visibleSteps.includes(target) && stepIsReachable(target)) {
      setCurrentStep(target)
    }
  }

  const stepSummary = (step: WizardStep): string | undefined => {
    switch (step) {
      case 'metric': {
        const def = getMetricDefinitions()[newEvaluation.metric]
        return newEvaluation.metric
          ? def?.display_name || newEvaluation.metric
          : undefined
      }
      case 'prediction_fields':
        return newEvaluation.prediction_fields.length > 0
          ? newEvaluation.prediction_fields
              .map((field) => getFieldLabel(field, t))
              .join(', ')
          : undefined
      case 'reference_fields':
        return newEvaluation.reference_fields.length > 0
          ? [...new Set(shownFields('reference_fields'))].join(', ')
          : undefined
      default:
        return undefined
    }
  }

  const stepNavItems: EvaluationMethodStepNavItem[] = visibleSteps.map(
    (step) => ({
      id: step,
      label: t(STEP_NAV_LABEL_KEYS[step]),
      summary: stepSummary(step),
      status:
        step === currentStep
          ? 'current'
          : step !== 'review' && stepIsValid(step) && stepIsReachable(step)
            ? 'complete'
            : 'upcoming',
      reachable: stepIsReachable(step),
    }),
  )

  const renderWizardStep = () => {
    switch (currentStep) {
      case 'metric':
        return (
          <MetricStep
            selectedMetric={newEvaluation.metric}
            onSelectMetric={handleMetricSelect}
            immediateEvaluation={immediateEvaluation}
          />
        )

      case 'prediction_fields':
        return (
          <PredictionFieldsStep
            availableFields={availableFields}
            allPredictionOptions={allPredictionOptions}
            selectedFields={shownFields('prediction_fields')}
            onFieldToggle={handleFieldToggle}
          />
        )

      case 'reference_fields':
        return (
          <ReferenceFieldsStep
            referenceOptions={referenceOptions}
            selectedFields={shownFields('reference_fields')}
            onFieldToggle={handleFieldToggle}
          />
        )

      case 'parameters':
        const metricDef = getMetricDefinitions()[newEvaluation.metric]
        return (
          <div className="space-y-4">
            <h4 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
              {t('evaluationBuilder.steps.parameters.title')}
            </h4>
            <p className="text-xs text-zinc-500">
              {t('evaluationBuilder.steps.parameters.descriptionWithMetric', {
                metric: metricDef?.display_name || newEvaluation.metric,
              })}
            </p>

            {newEvaluation.metric === 'llm_judge_classic' ? (
              <div className="space-y-4">
                {/* Detected Answer Type Banner */}
                {(detectedAnswerType ||
                  newEvaluation.metric_parameters.answer_type) && (
                  <div className="rounded-lg bg-emerald-50 p-3 dark:bg-emerald-900/20">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <InformationCircleIcon className="h-4 w-4 text-emerald-600" />
                        <span className="text-sm font-medium text-emerald-700 dark:text-emerald-300">
                          {t('evaluationBuilder.parameters.detected')}{' '}
                          {t(
                            (
                              LLM_JUDGE_TEMPLATES[
                                newEvaluation.metric_parameters.answer_type ||
                                  detectedAnswerType ||
                                  'text'
                              ] ?? LLM_JUDGE_TEMPLATES.text
                            ).nameKey,
                          )}
                        </span>
                      </div>
                      <Badge variant="secondary">
                        {newEvaluation.metric_parameters.answer_type ||
                          detectedAnswerType ||
                          'text'}
                      </Badge>
                    </div>
                    <p className="mt-1 text-xs text-emerald-600 dark:text-emerald-400">
                      {(() => {
                        const hintKey =
                          LLM_JUDGE_TEMPLATES[
                            newEvaluation.metric_parameters.answer_type ||
                              detectedAnswerType ||
                              'text'
                          ]?.hintKey
                        return hintKey ? t(hintKey) : ''
                      })()}
                    </p>
                  </div>
                )}

                {/* Answer Type Override */}
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.answerType')}{' '}
                    {detectedAnswerType && (
                      <span className="text-zinc-400">
                        ({t('evaluationBuilder.parameters.autoDetected')})
                      </span>
                    )}
                  </label>
                  <Select
                    value={
                      newEvaluation.metric_parameters.answer_type ||
                      detectedAnswerType ||
                      'text'
                    }
                    onValueChange={(newType) => {
                      const template = LLM_JUDGE_TEMPLATES[newType]
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          answer_type: newType,
                          dimensions: template?.criteria || [
                            'helpfulness',
                            'correctness',
                          ],
                        },
                      }))
                    }}
                    displayValue={(() => {
                      const nameKey =
                        LLM_JUDGE_TEMPLATES[
                          newEvaluation.metric_parameters.answer_type ||
                            detectedAnswerType ||
                            'text'
                        ]?.nameKey
                      return nameKey ? t(nameKey) : undefined
                    })()}
                  >
                    <SelectTrigger data-testid="answer-type-select">
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.answerType',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      {Object.entries(LLM_JUDGE_TEMPLATES).map(
                        ([key, tmpl]) => (
                          <SelectItem key={key} value={key}>
                            {t(tmpl.nameKey)}
                          </SelectItem>
                        ),
                      )}
                    </SelectContent>
                  </Select>
                </div>

                {/* Judge Model Selection */}
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.judgeModel')}
                  </label>
                  <Select
                    searchable
                    keepOrder
                    value={
                      newEvaluation.metric_parameters.judge_model ||
                      DEFAULT_MODEL_ID
                    }
                    onValueChange={(modelId) => {
                      const defaults = getJudgeModelDefaults(
                        modelId,
                        defaultsMode,
                        customTemp,
                        customMaxTokens,
                      )
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          judge_model: modelId,
                          reasoning_effort:
                            getThinkingConfig(modelId)?.type === 'effort'
                              ? String(
                                  getThinkingConfig(modelId)?.default ??
                                    'medium',
                                )
                              : undefined,
                          // Pre-fill defaults for model-specific requirements
                          temperature: defaults.temperature,
                          max_tokens: clampJudgeMaxTokens(
                            prev.metric,
                            modelId,
                            defaults.max_tokens,
                          ),
                        },
                      }))
                    }}
                    displayValue={(() => {
                      const m = judgeModels.find(
                        (m) =>
                          m.id ===
                          (newEvaluation.metric_parameters.judge_model ||
                            DEFAULT_MODEL_ID),
                      )
                      return m ? `${m.name} (${m.provider})` : undefined
                    })()}
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.judgeModel',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>{renderJudgeModelOptions()}</SelectContent>
                  </Select>
                  {renderJudgeCredentialHint()}
                </div>

                {/* Multi-judge ensemble + runs (multi-run feature) */}
                <JudgeEnsembleControl
                  metricParameters={newEvaluation.metric_parameters}
                  judgeModels={judgeModels}
                  setNewEvaluation={setNewEvaluation}
                />

                {/* Temperature */}
                {renderTemperatureInput()}

                {/* Thinking Budget - for Anthropic/Google models */}
                {getThinkingConfig(
                  newEvaluation.metric_parameters.judge_model ||
                    DEFAULT_MODEL_ID,
                )?.type === 'budget' && (
                  <div>
                    <label className="mb-2 flex items-center gap-2 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t('evaluationBuilder.parameters.thinkingBudget')}
                      <span className="rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                        {t('project.modelSelection.thinking')}
                      </span>
                    </label>
                    <Input
                      type="number"
                      min={1024}
                      max={128000}
                      value={
                        newEvaluation.metric_parameters.thinking_budget || ''
                      }
                      placeholder={String(
                        getThinkingConfig(
                          newEvaluation.metric_parameters.judge_model ||
                            DEFAULT_MODEL_ID,
                        )?.default || 8000,
                      )}
                      onChange={(e) =>
                        setNewEvaluation((prev) => ({
                          ...prev,
                          metric_parameters: {
                            ...prev.metric_parameters,
                            thinking_budget: e.target.value
                              ? parseInt(e.target.value)
                              : undefined,
                          },
                        }))
                      }
                    />
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t(
                        'evaluationBuilder.parameters.thinkingBudgetDescription',
                      )}
                    </p>
                  </div>
                )}

                {/* Reasoning Effort - from the model catalog */}
                {getThinkingConfig(
                  newEvaluation.metric_parameters.judge_model ||
                    DEFAULT_MODEL_ID,
                )?.type === 'effort' && (
                  <div>
                    <label className="mb-2 flex items-center gap-2 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t('evaluationBuilder.parameters.reasoningLevel')}
                      <span className="rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                        {t('project.modelSelection.thinking')}
                      </span>
                    </label>
                    <Select
                      value={selectedEffort}
                      onValueChange={(v) =>
                        setNewEvaluation((prev) => ({
                          ...prev,
                          metric_parameters: {
                            ...prev.metric_parameters,
                            reasoning_effort: v,
                          },
                        }))
                      }
                    >
                      <SelectTrigger>
                        <SelectValue
                          placeholder={t(
                            'evaluationBuilder.placeholders.reasoningLevel',
                          )}
                        />
                      </SelectTrigger>
                      <SelectContent>
                        {effortValues.map((value) => (
                          <SelectItem key={value} value={value}>
                            {['low', 'medium', 'high'].includes(value)
                              ? t(
                                  `evaluationBuilder.parameters.reasoning${value[0].toUpperCase()}${value.slice(1)}`,
                                )
                              : value}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t(
                        'evaluationBuilder.parameters.reasoningLevelDescription',
                      )}
                    </p>
                  </div>
                )}

                {/* Max Tokens for Judge Response */}
                <MaxTokensInput
                  judgeModelId={
                    newEvaluation.metric_parameters.judge_model ||
                    DEFAULT_MODEL_ID
                  }
                  value={newEvaluation.metric_parameters.max_tokens}
                  onChange={(max_tokens) =>
                    setNewEvaluation((prev) => ({
                      ...prev,
                      metric_parameters: {
                        ...prev.metric_parameters,
                        max_tokens,
                      },
                    }))
                  }
                />
              </div>
            ) : newEvaluation.metric.startsWith('llm_judge_') &&
              !getMetricEditor(newEvaluation.metric) ? (
              // Generic judge editor: llm_judge_custom and any registered
              // llm_judge_* metric WITHOUT a dedicated extended editor (e.g.
              // llm_judge_lexam) share the worker's generic judge path, so
              // they share this full configuration surface too. Metrics with
              // a registered editor (falloesung, rubric) fall through to the
              // extended-editor branch below; llm_judge_classic has its own
              // branch above.
              <div className="space-y-6">
                {/* Custom LLM Judge - Full configuration exposed */}
                <div className="rounded-lg bg-zinc-100 p-3 dark:bg-zinc-800">
                  <div className="flex items-center gap-2">
                    <InformationCircleIcon className="h-4 w-4 text-zinc-700 dark:text-zinc-400" />
                    <span className="text-sm text-zinc-700 dark:text-zinc-300">
                      {t('evaluation.customLLMJudge.hint')}
                    </span>
                  </div>
                </div>

                {/* Judge Model Selection */}
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.judgeModel')}
                  </label>
                  <Select
                    searchable
                    keepOrder
                    value={
                      newEvaluation.metric_parameters.judge_model ||
                      DEFAULT_MODEL_ID
                    }
                    onValueChange={(modelId) => {
                      const defaults = getJudgeModelDefaults(
                        modelId,
                        defaultsMode,
                        customTemp,
                        customMaxTokens,
                      )
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          judge_model: modelId,
                          reasoning_effort:
                            getThinkingConfig(modelId)?.type === 'effort'
                              ? String(
                                  getThinkingConfig(modelId)?.default ??
                                    'medium',
                                )
                              : undefined,
                          // Pre-fill defaults for model-specific requirements
                          temperature: defaults.temperature,
                          max_tokens: clampJudgeMaxTokens(
                            prev.metric,
                            modelId,
                            defaults.max_tokens,
                          ),
                        },
                      }))
                    }}
                    displayValue={(() => {
                      const m = judgeModels.find(
                        (m) =>
                          m.id ===
                          (newEvaluation.metric_parameters.judge_model ||
                            DEFAULT_MODEL_ID),
                      )
                      return m ? `${m.name} (${m.provider})` : undefined
                    })()}
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.judgeModel',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>{renderJudgeModelOptions()}</SelectContent>
                  </Select>
                  {renderJudgeCredentialHint()}
                </div>

                {/* Multi-judge ensemble + runs (multi-run feature) */}
                <JudgeEnsembleControl
                  metricParameters={newEvaluation.metric_parameters}
                  judgeModels={judgeModels}
                  setNewEvaluation={setNewEvaluation}
                />

                {/* Temperature */}
                {renderTemperatureInput()}

                {/* Thinking Budget - for Anthropic/Google models */}
                {getThinkingConfig(
                  newEvaluation.metric_parameters.judge_model ||
                    DEFAULT_MODEL_ID,
                )?.type === 'budget' && (
                  <div>
                    <label className="mb-2 flex items-center gap-2 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t('evaluationBuilder.parameters.thinkingBudget')}
                      <span className="rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                        {t('project.modelSelection.thinking')}
                      </span>
                    </label>
                    <Input
                      type="number"
                      min={1024}
                      max={128000}
                      value={
                        newEvaluation.metric_parameters.thinking_budget || ''
                      }
                      placeholder={String(
                        getThinkingConfig(
                          newEvaluation.metric_parameters.judge_model ||
                            DEFAULT_MODEL_ID,
                        )?.default || 8000,
                      )}
                      onChange={(e) =>
                        setNewEvaluation((prev) => ({
                          ...prev,
                          metric_parameters: {
                            ...prev.metric_parameters,
                            thinking_budget: e.target.value
                              ? parseInt(e.target.value)
                              : undefined,
                          },
                        }))
                      }
                    />
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t(
                        'evaluationBuilder.parameters.thinkingBudgetDescription',
                      )}
                    </p>
                  </div>
                )}

                {/* Reasoning Effort - from the model catalog */}
                {getThinkingConfig(
                  newEvaluation.metric_parameters.judge_model ||
                    DEFAULT_MODEL_ID,
                )?.type === 'effort' && (
                  <div>
                    <label className="mb-2 flex items-center gap-2 text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t('evaluationBuilder.parameters.reasoningLevel')}
                      <span className="rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                        {t('project.modelSelection.thinking')}
                      </span>
                    </label>
                    <Select
                      value={selectedEffort}
                      onValueChange={(v) =>
                        setNewEvaluation((prev) => ({
                          ...prev,
                          metric_parameters: {
                            ...prev.metric_parameters,
                            reasoning_effort: v,
                          },
                        }))
                      }
                    >
                      <SelectTrigger>
                        <SelectValue
                          placeholder={t(
                            'evaluationBuilder.placeholders.reasoningLevel',
                          )}
                        />
                      </SelectTrigger>
                      <SelectContent>
                        {effortValues.map((value) => (
                          <SelectItem key={value} value={value}>
                            {['low', 'medium', 'high'].includes(value)
                              ? t(
                                  `evaluationBuilder.parameters.reasoning${value[0].toUpperCase()}${value.slice(1)}`,
                                )
                              : value}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t(
                        'evaluationBuilder.parameters.reasoningLevelDescription',
                      )}
                    </p>
                  </div>
                )}

                {/* Max Tokens for Judge Response */}
                <MaxTokensInput
                  judgeModelId={
                    newEvaluation.metric_parameters.judge_model ||
                    DEFAULT_MODEL_ID
                  }
                  value={newEvaluation.metric_parameters.max_tokens}
                  onChange={(max_tokens) =>
                    setNewEvaluation((prev) => ({
                      ...prev,
                      metric_parameters: {
                        ...prev.metric_parameters,
                        max_tokens,
                      },
                    }))
                  }
                />

                {/* Dimensions Editor — drives multi-dim single-call mode when
                    any dimension has max_score. Renders above the score-scale
                    selector because score_scale is meaningless once max_score
                    weights are in play. */}
                <DimensionsEditor
                  value={
                    (newEvaluation.metric_parameters.custom_criteria as
                      Record<string, CustomCriteriaDefinition> | undefined) ||
                    {}
                  }
                  onChange={(dims) =>
                    setNewEvaluation((prev) => ({
                      ...prev,
                      metric_parameters: {
                        ...prev.metric_parameters,
                        custom_criteria:
                          Object.keys(dims).length > 0 ? dims : undefined,
                      },
                    }))
                  }
                />

                {/* Prompt Template Editor — multi-line authoring with click-to-
                    insert variable pills. The backend accepts both {var} and
                    {{var}} placeholders (Jinja-style is pre-processed to
                    Python format() syntax). */}
                <PromptTemplateEditor
                  value={
                    (newEvaluation.metric_parameters
                      .custom_prompt_template as string) || ''
                  }
                  onChange={(template) =>
                    setNewEvaluation((prev) => ({
                      ...prev,
                      metric_parameters: {
                        ...prev.metric_parameters,
                        custom_prompt_template: template || undefined,
                      },
                    }))
                  }
                  knownVariables={[
                    'context',
                    'ground_truth',
                    'prediction',
                    ...Object.keys(
                      (newEvaluation.metric_parameters.field_mappings as
                        Record<string, string> | undefined) || {},
                    ),
                  ]}
                  dimensionKeys={Object.keys(
                    (newEvaluation.metric_parameters.custom_criteria as
                      Record<string, CustomCriteriaDefinition> | undefined) ||
                      {},
                  )}
                />

                {/* Score Scale Selection — only meaningful in legacy per-
                    criterion mode. Hidden when any dimension carries a
                    max_score, since multi-dim mode encodes its own scale
                    per dimension. */}
                {!Object.values(
                  (newEvaluation.metric_parameters.custom_criteria as
                    Record<string, CustomCriteriaDefinition> | undefined) || {},
                ).some((d) => typeof d?.max_score === 'number') && (
                  <div>
                    <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                      {t('evaluationBuilder.parameters.scoreScale')}
                    </label>
                    <Select
                      value={
                        (newEvaluation.metric_parameters
                          .score_scale as string) || '1-5'
                      }
                      onValueChange={(v) =>
                        setNewEvaluation((prev) => ({
                          ...prev,
                          metric_parameters: {
                            ...prev.metric_parameters,
                            score_scale: v,
                          },
                        }))
                      }
                    >
                      <SelectTrigger>
                        <SelectValue
                          placeholder={t(
                            'evaluationBuilder.placeholders.scoreScale',
                          )}
                        />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="1-5">
                          1-5{' '}
                          {t(
                            'evaluationBuilder.parameters.scoreScaleNormalized',
                          )}
                        </SelectItem>
                        <SelectItem value="0-1">
                          0-1{' '}
                          {t('evaluationBuilder.parameters.scoreScaleDirect')}
                        </SelectItem>
                      </SelectContent>
                    </Select>
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t('evaluationBuilder.parameters.scoreScaleDescription')}
                    </p>
                  </div>
                )}

                {/* Field Mapping Editor - primary for Custom */}
                <FieldMappingEditor
                  projectId={projectId}
                  value={
                    (newEvaluation.metric_parameters.field_mappings as Record<
                      string,
                      string
                    >) || {}
                  }
                  onChange={(mappings) =>
                    setNewEvaluation((prev) => ({
                      ...prev,
                      metric_parameters: {
                        ...prev.metric_parameters,
                        field_mappings:
                          Object.keys(mappings).length > 0
                            ? mappings
                            : undefined,
                      },
                    }))
                  }
                />
              </div>
            ) : newEvaluation.metric === 'bleu' ? (
              <div className="space-y-4">
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.bleu.maxOrder')}
                  </label>
                  <Select
                    value={(
                      newEvaluation.metric_parameters.max_order || 4
                    ).toString()}
                    onValueChange={(v) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          max_order: parseInt(v),
                        },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.bleuMaxOrder',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="1">
                        {t('evaluation.metricParams.bleu.ngram1')}
                      </SelectItem>
                      <SelectItem value="2">
                        {t('evaluation.metricParams.bleu.ngram2')}
                      </SelectItem>
                      <SelectItem value="3">
                        {t('evaluation.metricParams.bleu.ngram3')}
                      </SelectItem>
                      <SelectItem value="4">
                        {t('evaluation.metricParams.bleu.ngram4')}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.bleu.smoothing')}
                  </label>
                  <Select
                    value={
                      newEvaluation.metric_parameters.smoothing || 'method1'
                    }
                    onValueChange={(v) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          smoothing: v,
                        },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.bleuSmoothing',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="method1">
                        {t('evaluation.metricParams.bleu.smoothing1')}
                      </SelectItem>
                      <SelectItem value="method2">
                        {t('evaluation.metricParams.bleu.smoothing2')}
                      </SelectItem>
                      <SelectItem value="method3">
                        {t('evaluation.metricParams.bleu.smoothing3')}
                      </SelectItem>
                      <SelectItem value="method4">
                        {t('evaluation.metricParams.bleu.smoothing4')}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>
            ) : newEvaluation.metric === 'rouge' ? (
              <div className="space-y-4">
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.rouge.variant')}
                  </label>
                  <Select
                    value={newEvaluation.metric_parameters.variant || 'rougeL'}
                    onValueChange={(v) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          variant: v,
                        },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.rougeVariant',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="rouge1">
                        {t('evaluation.metricParams.rouge.rouge1')}
                      </SelectItem>
                      <SelectItem value="rouge2">
                        {t('evaluation.metricParams.rouge.rouge2')}
                      </SelectItem>
                      <SelectItem value="rougeL">
                        {t('evaluation.metricParams.rouge.rougeL')}
                      </SelectItem>
                      <SelectItem value="rougeLsum">
                        {t('evaluation.metricParams.rouge.rougeLsum')}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex items-center gap-2">
                  <Checkbox
                    checked={
                      newEvaluation.metric_parameters.use_stemmer !== false
                    }
                    onChange={() =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          use_stemmer: !prev.metric_parameters.use_stemmer,
                        },
                      }))
                    }
                  />
                  <label className="text-xs text-zinc-700 dark:text-zinc-300">
                    {t('evaluationBuilder.parameters.rouge.useStemmer')}
                  </label>
                </div>
              </div>
            ) : newEvaluation.metric === 'meteor' ? (
              <div className="space-y-4">
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluation.metricParams.meteor.alpha')}:{' '}
                    {newEvaluation.metric_parameters.alpha ?? 0.9}
                  </label>
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.1"
                    value={newEvaluation.metric_parameters.alpha ?? 0.9}
                    onChange={(e) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          alpha: parseFloat(e.target.value),
                        },
                      }))
                    }
                    className="w-full"
                  />
                </div>
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluation.metricParams.meteor.beta')}:{' '}
                    {newEvaluation.metric_parameters.beta ?? 3.0}
                  </label>
                  <input
                    type="range"
                    min="0"
                    max="10"
                    step="0.5"
                    value={newEvaluation.metric_parameters.beta ?? 3.0}
                    onChange={(e) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          beta: parseFloat(e.target.value),
                        },
                      }))
                    }
                    className="w-full"
                  />
                </div>
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluation.metricParams.meteor.gamma')}:{' '}
                    {newEvaluation.metric_parameters.gamma ?? 0.5}
                  </label>
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.1"
                    value={newEvaluation.metric_parameters.gamma ?? 0.5}
                    onChange={(e) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          gamma: parseFloat(e.target.value),
                        },
                      }))
                    }
                    className="w-full"
                  />
                </div>
              </div>
            ) : newEvaluation.metric === 'chrf' ? (
              <div className="space-y-4">
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluation.metricParams.chrf.charOrder')}
                  </label>
                  <Select
                    value={(
                      newEvaluation.metric_parameters.char_order || 6
                    ).toString()}
                    onValueChange={(v) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          char_order: parseInt(v),
                        },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.chrfCharOrder',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((n) => (
                        <SelectItem key={n} value={n.toString()}>
                          {n}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluation.metricParams.chrf.wordOrder')}
                  </label>
                  <Select
                    value={(
                      newEvaluation.metric_parameters.word_order || 0
                    ).toString()}
                    onValueChange={(v) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          word_order: parseInt(v),
                        },
                      }))
                    }
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t(
                          'evaluationBuilder.placeholders.chrfWordOrder',
                        )}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="0">
                        {t('evaluationBuilder.parameters.chrf.wordOrder0')}
                      </SelectItem>
                      <SelectItem value="1">
                        {t('evaluationBuilder.parameters.chrf.wordOrder1')}
                      </SelectItem>
                      <SelectItem value="2">
                        {t('evaluationBuilder.parameters.chrf.wordOrder2')}
                      </SelectItem>
                      <SelectItem value="3">
                        {t('evaluationBuilder.parameters.chrf.wordOrder3')}
                      </SelectItem>
                      <SelectItem value="4">
                        {t('evaluationBuilder.parameters.chrf.wordOrder4')}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div>
                  <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                    {t('evaluation.metricParams.chrf.beta')}:{' '}
                    {newEvaluation.metric_parameters.beta || 2}
                  </label>
                  <input
                    type="range"
                    min="1"
                    max="5"
                    step="0.5"
                    value={newEvaluation.metric_parameters.beta || 2}
                    onChange={(e) =>
                      setNewEvaluation((prev) => ({
                        ...prev,
                        metric_parameters: {
                          ...prev.metric_parameters,
                          beta: parseFloat(e.target.value),
                        },
                      }))
                    }
                    className="w-full"
                  />
                </div>
              </div>
            ) : newEvaluation.metric === 'text_pattern' ? (
              <TextPatternEditor
                parameters={newEvaluation.metric_parameters}
                onChange={(patch) =>
                  setNewEvaluation((prev) => ({
                    ...prev,
                    metric_parameters: {
                      ...prev.metric_parameters,
                      ...patch,
                    },
                  }))
                }
              />
            ) : newEvaluation.metric === 'factcc' ? (
              <div>
                <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                  {t('evaluationBuilder.parameters.factcc.method')}
                </label>
                <Select
                  value={newEvaluation.metric_parameters.method || 'summac'}
                  onValueChange={(v) =>
                    setNewEvaluation((prev) => ({
                      ...prev,
                      metric_parameters: {
                        ...prev.metric_parameters,
                        method: v,
                      },
                    }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue
                      placeholder={t(
                        'evaluationBuilder.placeholders.factccMethod',
                      )}
                    />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="summac">
                      {t('evaluationBuilder.parameters.factcc.summac')}
                    </SelectItem>
                    <SelectItem value="factcc">
                      {t('evaluationBuilder.parameters.factcc.original')}
                    </SelectItem>
                  </SelectContent>
                </Select>
              </div>
            ) : (
              (() => {
                // Last-resort: extended packages may register a per-metric editor
                // (e.g. korrektur_classic / korrektur_falloesung policy fields).
                const ExtendedEditor = getMetricEditor(newEvaluation.metric)
                if (ExtendedEditor) {
                  return (
                    <MetricEditorHost
                      key={newEvaluation.metric}
                      editor={ExtendedEditor}
                      metric={newEvaluation.metric}
                      parameters={newEvaluation.metric_parameters}
                      onChange={(patch, fromMount) => {
                        const applyPatch = (prev: NewEvaluationState) => ({
                          ...prev,
                          metric_parameters: {
                            ...prev.metric_parameters,
                            ...patch,
                          },
                        })
                        setNewEvaluation(applyPatch)
                        if (fromMount && !draftDirty) setOpenedDraft(applyPatch)
                      }}
                      siblingConfigs={evaluations.map((e) => ({
                        metric: e.metric,
                        metric_parameters: e.metric_parameters as
                          Record<string, unknown> | undefined,
                      }))}
                      projectId={projectId}
                      onDraftChange={(draft) =>
                        setNewEvaluation((prev) => ({
                          ...prev,
                          metric: draft.metric,
                          metric_parameters: draft.metric_parameters,
                          display_name: draft.display_name ?? prev.display_name,
                        }))
                      }
                      onSaveTransform={(transform) => {
                        saveTransform.current = transform
                      }}
                    />
                  )
                }
                return (
                  <p className="py-4 text-xs text-zinc-500 italic">
                    {t('evaluationBuilder.parameters.defaultParameters')}
                  </p>
                )
              })()
            )}
          </div>
        )

      case 'review': {
        const reviewMetricDef = getMetricDefinitions()[newEvaluation.metric]
        const computedDefaultName = computeDefaultEvalName(
          reviewMetricDef,
          newEvaluation.metric_parameters,
          newEvaluation.metric,
          modelName,
        )
        return (
          <div className="space-y-4">
            {/* Optional custom name. Placeholder shows the computed default so
                the user sees exactly what they'll get if they leave it blank. */}
            <div>
              <label className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                {t('evaluationBuilder.name.label')}
              </label>
              <Input
                type="text"
                value={newEvaluation.display_name || ''}
                placeholder={
                  computedDefaultName || t('evaluationBuilder.name.placeholder')
                }
                onChange={(e) =>
                  setNewEvaluation((prev) => ({
                    ...prev,
                    display_name: e.target.value,
                  }))
                }
                data-testid="evaluation-name-input"
              />
              <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                {t('evaluationBuilder.name.hint')}
              </p>
            </div>
            <ReviewStep
              metric={newEvaluation.metric}
              predictionFields={newEvaluation.prediction_fields}
              referenceFields={newEvaluation.reference_fields}
              metricParameters={newEvaluation.metric_parameters}
            />
          </div>
        )
      }
    }
  }

  const currentMetricDef = getMetricDefinitions()[newEvaluation.metric]
  const saveLabel = editingId
    ? t('evaluationBuilder.update')
    : t('evaluationBuilder.addEvaluation')

  return (
    <div className="space-y-4">
      {/* Action Bar */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Badge variant="secondary" className="text-xs">
            {t('evaluationBuilder.configured', { count: evaluations.length })}
          </Badge>
        </div>
        <Button
          onClick={() => openWizard(INITIAL_EVALUATION_STATE, null)}
          className="text-sm"
          data-testid="add-evaluation-button"
        >
          <PlusIcon className="mr-1 h-4 w-4" />
          {t('evaluationBuilder.addEvaluation')}
        </Button>
      </div>

      {/* Create / edit dialog */}
      <EvaluationMethodDialog
        open={isAddingNew}
        title={
          editingId
            ? t('evaluationBuilder.editEvaluation')
            : t('evaluationBuilder.newEvaluation')
        }
        subtitle={
          newEvaluation.metric
            ? currentMetricDef?.display_name || newEvaluation.metric
            : undefined
        }
        stepIndicator={t('evaluationBuilder.stepOf', {
          current: Math.max(visibleSteps.indexOf(currentStep), 0) + 1,
          total: visibleSteps.length,
        })}
        steps={stepNavItems}
        onStepSelect={goToStep}
        dirty={draftDirty}
        onDiscard={closeWizard}
        canGoBack={stepAfter(-1) !== null}
        onBack={goToPreviousStep}
        hasNext={currentStep !== 'review'}
        canGoNext={stepIsValid(currentStep)}
        onNext={goToNextStep}
        canSave={canSave}
        onSave={handleAddEvaluation}
        saveLabel={saveLabel}
      >
        {renderWizardStep()}
      </EvaluationMethodDialog>

      {/* Configured methods: one compact row each */}
      {evaluations.length > 0 ? (
        <Card className="overflow-hidden">
          <ul
            className="divide-y divide-zinc-200 dark:divide-zinc-700"
            data-testid="evaluation-method-list"
          >
            {evaluations.map((evaluation) => {
              const metricDef = getMetricDefinitions()[evaluation.metric]
              const name =
                (evaluation.display_name &&
                  localizedEvalConfigName(
                    evaluation,
                    t,
                    undefined,
                    modelName,
                  )) ||
                (metricDef && metricDisplayName(metricDef, t)) ||
                evaluation.metric
              // In the UI language, like the name: an English registry name
              // never matches a translated config name and was shown twice.
              const metricName =
                (metricDef && metricDisplayName(metricDef, t)) ||
                evaluation.metric
              // Scripted/imported configs may omit the field arrays — never
              // crash the whole builder on it.
              const predictions = (evaluation.prediction_fields ?? [])
                .map((field) => getFieldLabel(field, t))
                .join(', ')
              const references = metricDef?.reference_free
                ? t('evaluationBuilder.review.noReferenceNeeded')
                : (evaluation.reference_fields ?? []).join(', ')
              return (
                <li
                  key={evaluation.id}
                  className="flex items-center gap-3 px-4 py-3"
                  data-testid="evaluation-method-row"
                >
                  <div
                    className={`min-w-0 flex-1 ${!evaluation.enabled ? 'opacity-50' : ''}`}
                  >
                    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="truncate font-medium text-zinc-900 dark:text-zinc-100">
                        {name}
                      </span>
                      {!name.includes(metricName) && (
                        <Badge variant="secondary" className="text-[10px]">
                          {metricName}
                        </Badge>
                      )}
                      {!evaluation.enabled && (
                        <Badge variant="secondary" className="text-[10px]">
                          {t('evaluationBuilder.list.disabled')}
                        </Badge>
                      )}
                      {immediateEvaluation &&
                        evaluation.enabled &&
                        !isMetricImmediateEligible(evaluation.metric) && (
                          <BatchOnlyBadge metric={evaluation.metric} />
                        )}
                    </div>
                    <p
                      className="mt-0.5 truncate text-xs text-zinc-500 dark:text-zinc-400"
                      title={`${t('evaluationBuilder.list.predictions')} ${predictions} · ${t('evaluationBuilder.list.references')} ${references}`}
                    >
                      <span className="font-medium">
                        {t('evaluationBuilder.list.predictions')}
                      </span>{' '}
                      {predictions}
                      <span aria-hidden="true"> · </span>
                      <span className="font-medium">
                        {t('evaluationBuilder.list.references')}
                      </span>{' '}
                      {references}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => handleToggleEnabled(evaluation.id)}
                      className="rounded-md p-1.5 text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-300"
                      title={
                        evaluation.enabled
                          ? t('common.disable')
                          : t('common.enable')
                      }
                    >
                      <Checkbox
                        checked={evaluation.enabled}
                        onChange={() => {}}
                      />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleEditEvaluation(evaluation)}
                      className="rounded-md p-1.5 text-zinc-400 hover:bg-zinc-100 hover:text-emerald-600 focus:ring-2 focus:ring-emerald-500 focus:outline-none dark:hover:bg-zinc-800 dark:hover:text-emerald-400"
                      title={t('common.edit')}
                      aria-label={`${t('common.edit')}: ${name}`}
                      data-testid="evaluation-method-edit"
                    >
                      <PencilIcon className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleRemoveEvaluation(evaluation.id)}
                      className="rounded-md p-1.5 text-zinc-400 hover:bg-zinc-100 hover:text-red-600 focus:ring-2 focus:ring-red-500 focus:outline-none dark:hover:bg-zinc-800 dark:hover:text-red-400"
                      title={t('common.remove')}
                      aria-label={`${t('common.remove')}: ${name}`}
                      data-testid="evaluation-method-delete"
                    >
                      <TrashIcon className="h-4 w-4" />
                    </button>
                  </div>
                </li>
              )
            })}
          </ul>
        </Card>
      ) : (
        <div className="py-8 text-center text-zinc-500">
          <p className="text-sm">{t('evaluationBuilder.emptyState.title')}</p>
          <p className="mt-1 text-xs">
            {t('evaluationBuilder.emptyState.description')}
          </p>
        </div>
      )}

      {/* The "Run Evaluation" CTA used to live here (in-line with the
          Evaluierungsmethoden subsection) and again at the project page's
          Evaluation card footer. Two paths to the same modal was confusing
          and the inner copy's locale wiring was incomplete, so the inner
          button + its EvaluationControlModal mount were removed. The
          card-footer trigger in projects/[id]/page.tsx is the single
          remaining entry point. `onSave` is still called when the page-
          level modal succeeds (via parent's onSuccess prop). */}
    </div>
  )
}
