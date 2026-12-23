'use client'

/**
 * CustomModelFormModal - register or edit a custom model (BYOM).
 *
 * Modal shell follows APIKeysModal. Create mode POSTs the full payload
 * (optionally including an api_key that is stored as the creator's own
 * credential); edit mode PATCHes only the changed fields and never touches
 * credentials (those are managed in CustomModelCredentialRow).
 *
 * After a successful create the modal stays open on a success step that
 * offers an immediate connection test against the new model.
 */

import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Input } from '@/components/shared/Input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { Textarea } from '@/components/shared/Textarea'
import { ToggleSwitch } from '@/components/shared/ToggleSwitch'
import { useI18n } from '@/contexts/I18nContext'
import { customModelsAPI } from '@/lib/api/customModels'
import type {
  CustomModel,
  CustomModelCreate,
  CustomModelUpdate,
} from '@/lib/api/types'
import { Dialog } from '@headlessui/react'
import { EyeIcon, EyeSlashIcon, XMarkIcon } from '@heroicons/react/24/outline'
import { useEffect, useState } from 'react'

/** Flatten any error `detail` shape (string, FastAPI 422 array of
 * {loc,msg}, or object) into a single human-readable string, so it can
 * never reach React as a non-string child. */
function coerceErrorDetail(detail: unknown): string | null {
  if (detail == null) return null
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((d) =>
        d && typeof d === 'object' && 'msg' in d
          ? String((d as { msg: unknown }).msg)
          : typeof d === 'string'
            ? d
            : null,
      )
      .filter(Boolean)
    return msgs.length ? msgs.join('; ') : null
  }
  if (typeof detail === 'object' && 'msg' in (detail as object)) {
    return String((detail as { msg: unknown }).msg)
  }
  return null
}

interface CustomModelFormModalProps {
  isOpen: boolean
  onClose: () => void
  /** Pass an existing model to switch to edit mode. */
  model?: CustomModel | null
  /** Called with the created/updated model after a successful save. */
  onSaved?: (model: CustomModel) => void
}

interface FormState {
  name: string
  description: string
  base_url: string
  endpoint_model_name: string
  requires_api_key: boolean
  max_concurrent_requests: string
  request_timeout_seconds: string
  input_cost: string
  output_cost: string
  api_key: string
  reasoning_param: string
}

// Bounds of llm_models.max_concurrent_requests (CustomModelCreate); empty
// means the worker default.
export const MAX_CONCURRENT_REQUESTS_LIMIT = 256

// Bounds and default of llm_models.request_timeout_seconds (CustomModelCreate,
// openai_compatible_service.py); empty means the default.
export const MIN_REQUEST_TIMEOUT_SECONDS = 30
export const MAX_REQUEST_TIMEOUT_SECONDS = 1500
export const DEFAULT_REQUEST_TIMEOUT_SECONDS = 300
// Seconds a grading on submit leaves its judge calls on the quick lane
// (immediate_eval_dispatch.quick_lane_call_seconds: the 420 s soft limit of
// tasks.run_single_sample_evaluation less 30 s). A judge whose timeout is
// longer grades on the slow lane, with the model's own limits.
export const QUICK_GRADING_CALL_SECONDS = 390

// The reasoning knobs the worker can forward — mirrors the backend
// allowlist in OpenAICompatibleService (_REASONING_PARAMS). 'none' keeps
// the legacy never-send behavior.
export const REASONING_PARAM_OPTIONS = [
  'reasoning_effort',
  'thinking_budget',
  'thinking_token_budget',
  'prompt_mode',
  'enable_thinking',
] as const

const emptyForm: FormState = {
  name: '',
  description: '',
  base_url: '',
  endpoint_model_name: '',
  requires_api_key: true,
  max_concurrent_requests: '',
  request_timeout_seconds: '',
  input_cost: '',
  output_cost: '',
  api_key: '',
  reasoning_param: 'none',
}

function reasoningParamFromModel(model: CustomModel): string {
  const dc = model.default_config
  if (dc && typeof dc === 'object') {
    const rc = (dc as Record<string, unknown>).reasoning_config
    if (rc && typeof rc === 'object') {
      const param = (rc as Record<string, unknown>).parameter
      if (typeof param === 'string') return param
    }
  }
  return 'none'
}

function formFromModel(model: CustomModel): FormState {
  return {
    name: model.name ?? '',
    description: model.description ?? '',
    base_url: model.base_url ?? '',
    endpoint_model_name: model.endpoint_model_name ?? '',
    requires_api_key: model.requires_api_key,
    max_concurrent_requests:
      model.max_concurrent_requests != null
        ? String(model.max_concurrent_requests)
        : '',
    request_timeout_seconds:
      model.request_timeout_seconds != null
        ? String(model.request_timeout_seconds)
        : '',
    input_cost:
      model.input_cost_per_million != null
        ? String(model.input_cost_per_million)
        : '',
    output_cost:
      model.output_cost_per_million != null
        ? String(model.output_cost_per_million)
        : '',
    api_key: '',
    reasoning_param: reasoningParamFromModel(model),
  }
}

/**
 * Full reasoning_config shapes per parameter. A bare `{parameter}` (the old
 * behavior) declared the knob without `type`/`values`/`default`, so the
 * project page rendered no control and no value ever reached the payload —
 * the run silently ignored the setting (#274 item 1). These mirror the
 * shapes official rows use in llm_models.yaml and are the two shapes the
 * model-selection UI actually renders ('select', and 'budget' + presets).
 * Owners can PATCH default_config to customize values/presets.
 */
const REASONING_CONFIG_TEMPLATES: Record<string, Record<string, unknown>> = {
  reasoning_effort: {
    parameter: 'reasoning_effort',
    type: 'select',
    values: ['low', 'medium', 'high'],
    default: 'medium',
    label: 'Thinking/Reasoning Level',
  },
  prompt_mode: {
    parameter: 'prompt_mode',
    type: 'select',
    values: ['reasoning'],
    default: 'reasoning',
    label: 'Thinking/Reasoning Mode',
  },
  // The vLLM / Qwen thinking switch (sent as chat_template_kwargs). Off at
  // first: the knob is declared to switch thinking off for the calls that
  // carry no value of their own, such as judges.
  enable_thinking: {
    parameter: 'enable_thinking',
    type: 'select',
    values: ['off', 'on'],
    default: 'off',
    label: 'Thinking',
  },
  thinking_budget: {
    parameter: 'thinking_budget',
    type: 'budget',
    presets: [
      { label: 'Low', value: 2048 },
      { label: 'Medium', value: 8192 },
      { label: 'High', value: 24576 },
    ],
    min: 1024,
    max: 128000,
    default: 8192,
    label: 'Thinking/Reasoning Budget (tokens)',
  },
  thinking_token_budget: {
    parameter: 'thinking_token_budget',
    type: 'budget',
    presets: [
      { label: 'Low', value: 2048 },
      { label: 'Medium', value: 8192 },
      { label: 'High', value: 24576 },
    ],
    min: 1024,
    max: 128000,
    default: 8192,
    label: 'Thinking/Reasoning Budget (tokens)',
  },
}

/**
 * default_config for a chosen reasoning param, preserving every OTHER key
 * the row may carry. 'none' removes reasoning_config (and drops the whole
 * default_config when that leaves it empty, matching an undeclared row).
 * When the row already declares a FULL config for the same parameter
 * (type present), it is kept verbatim — edits must not clobber a
 * customized declaration.
 */
function buildDefaultConfig(
  original: Record<string, unknown> | null | undefined,
  reasoningParam: string,
): Record<string, unknown> | undefined {
  const base: Record<string, unknown> = { ...(original ?? {}) }
  if (reasoningParam === 'none') {
    delete base.reasoning_config
    return Object.keys(base).length > 0 ? base : undefined
  }
  const existing = base.reasoning_config as Record<string, unknown> | undefined
  if (
    existing &&
    existing.parameter === reasoningParam &&
    typeof existing.type === 'string'
  ) {
    return base
  }
  base.reasoning_config = REASONING_CONFIG_TEMPLATES[reasoningParam] ?? {
    parameter: reasoningParam,
  }
  return base
}

export function CustomModelFormModal({
  isOpen,
  onClose,
  model = null,
  onSaved,
}: CustomModelFormModalProps) {
  const { t } = useI18n()
  const isEdit = !!model

  const [form, setForm] = useState<FormState>(emptyForm)
  const [errors, setErrors] = useState<
    Partial<Record<keyof FormState, string>>
  >({})
  const [showApiKey, setShowApiKey] = useState(false)
  const [saving, setSaving] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [createdModel, setCreatedModel] = useState<CustomModel | null>(null)
  const [testLoading, setTestLoading] = useState(false)
  const [testResult, setTestResult] = useState<{
    type: 'success' | 'error'
    message: string
  } | null>(null)

  // Reset on open (and prefill in edit mode).
  useEffect(() => {
    if (isOpen) {
      setForm(model ? formFromModel(model) : emptyForm)
      setErrors({})
      setSubmitError(null)
      setCreatedModel(null)
      setTestResult(null)
      setShowApiKey(false)
      setSaving(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, model?.id])

  const setField = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }))
    setErrors((prev) => ({ ...prev, [key]: undefined }))
  }

  const parseBaseUrl = (value: string): URL | null => {
    try {
      const url = new URL(value)
      if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
      return url
    } catch {
      return null
    }
  }

  const parsedUrl = parseBaseUrl(form.base_url.trim())
  const showHttpWarning =
    !!parsedUrl &&
    parsedUrl.protocol === 'http:' &&
    !['localhost', '127.0.0.1'].includes(parsedUrl.hostname)
  // Escalated: with an API key required, every request ships the bearer in
  // plain text over http (issue #274 item 2 — policy: warn, don't block,
  // private-network endpoints are a legitimate BYOM use case)
  const showHttpKeyWarning = showHttpWarning && form.requires_api_key

  const validate = (): boolean => {
    const next: Partial<Record<keyof FormState, string>> = {}

    if (!form.name.trim()) {
      next.name = t('customModels.form.nameRequired')
    } else if (form.name.trim().length > 100) {
      next.name = t('customModels.form.nameTooLong')
    }

    if (!form.base_url.trim()) {
      next.base_url = t('customModels.form.baseUrlRequired')
    } else if (!parseBaseUrl(form.base_url.trim())) {
      next.base_url = t('customModels.form.baseUrlInvalid')
    }

    if (!form.endpoint_model_name.trim()) {
      next.endpoint_model_name = t(
        'customModels.form.endpointModelNameRequired',
      )
    } else if (form.endpoint_model_name.trim().length > 255) {
      // Backend caps endpoint_model_name at 255 (CustomModelCreate); catch
      // it here so an over-long value is a field error, not a 422.
      next.endpoint_model_name = t('customModels.form.endpointModelNameTooLong')
    }

    const concurrency = form.max_concurrent_requests.trim()
    if (concurrency !== '') {
      const value = Number(concurrency)
      if (
        !Number.isInteger(value) ||
        value < 1 ||
        value > MAX_CONCURRENT_REQUESTS_LIMIT
      ) {
        next.max_concurrent_requests = t(
          'customModels.form.maxConcurrentRequestsInvalid',
          { max: MAX_CONCURRENT_REQUESTS_LIMIT },
        )
      }
    }

    const timeout = form.request_timeout_seconds.trim()
    if (timeout !== '') {
      const value = Number(timeout)
      if (
        !Number.isInteger(value) ||
        value < MIN_REQUEST_TIMEOUT_SECONDS ||
        value > MAX_REQUEST_TIMEOUT_SECONDS
      ) {
        next.request_timeout_seconds = t(
          'customModels.form.requestTimeoutSecondsInvalid',
          {
            min: MIN_REQUEST_TIMEOUT_SECONDS,
            max: MAX_REQUEST_TIMEOUT_SECONDS,
          },
        )
      }
    }

    const inputCost = form.input_cost.trim()
    const outputCost = form.output_cost.trim()
    if ((inputCost === '') !== (outputCost === '')) {
      next.input_cost = t('customModels.form.pricingBothOrNeither')
    } else if (inputCost !== '') {
      const inVal = Number(inputCost)
      const outVal = Number(outputCost)
      if (
        !Number.isFinite(inVal) ||
        !Number.isFinite(outVal) ||
        inVal < 0 ||
        outVal < 0
      ) {
        next.input_cost = t('customModels.form.pricingInvalid')
      }
    }

    setErrors(next)
    return Object.keys(next).length === 0
  }

  const buildCreatePayload = (): CustomModelCreate => {
    const payload: CustomModelCreate = {
      name: form.name.trim(),
      base_url: form.base_url.trim(),
      endpoint_model_name: form.endpoint_model_name.trim(),
      requires_api_key: form.requires_api_key,
    }
    if (form.description.trim()) payload.description = form.description.trim()
    if (form.max_concurrent_requests.trim() !== '') {
      payload.max_concurrent_requests = Number(
        form.max_concurrent_requests.trim(),
      )
    }
    if (form.request_timeout_seconds.trim() !== '') {
      payload.request_timeout_seconds = Number(
        form.request_timeout_seconds.trim(),
      )
    }
    if (form.input_cost.trim() !== '') {
      payload.input_cost_per_million = Number(form.input_cost.trim())
      payload.output_cost_per_million = Number(form.output_cost.trim())
    }
    if (form.requires_api_key && form.api_key.trim()) {
      payload.api_key = form.api_key.trim()
    }
    const defaultConfig = buildDefaultConfig(null, form.reasoning_param)
    if (defaultConfig) payload.default_config = defaultConfig
    return payload
  }

  const buildUpdatePayload = (original: CustomModel): CustomModelUpdate => {
    const payload: CustomModelUpdate = {}
    const name = form.name.trim()
    if (name !== original.name) payload.name = name

    const description = form.description.trim()
    if (description !== (original.description ?? '')) {
      payload.description = description
    }

    const baseUrl = form.base_url.trim()
    if (baseUrl !== original.base_url) payload.base_url = baseUrl

    const endpointName = form.endpoint_model_name.trim()
    if (endpointName !== original.endpoint_model_name) {
      payload.endpoint_model_name = endpointName
    }

    if (form.requires_api_key !== original.requires_api_key) {
      payload.requires_api_key = form.requires_api_key
    }

    const concurrency =
      form.max_concurrent_requests.trim() === ''
        ? null
        : Number(form.max_concurrent_requests.trim())
    if (concurrency !== (original.max_concurrent_requests ?? null)) {
      payload.max_concurrent_requests = concurrency
    }

    const timeout =
      form.request_timeout_seconds.trim() === ''
        ? null
        : Number(form.request_timeout_seconds.trim())
    if (timeout !== (original.request_timeout_seconds ?? null)) {
      payload.request_timeout_seconds = timeout
    }

    const inputCost =
      form.input_cost.trim() === '' ? null : Number(form.input_cost.trim())
    const outputCost =
      form.output_cost.trim() === '' ? null : Number(form.output_cost.trim())
    if (inputCost !== (original.input_cost_per_million ?? null)) {
      payload.input_cost_per_million = inputCost
    }
    if (outputCost !== (original.output_cost_per_million ?? null)) {
      payload.output_cost_per_million = outputCost
    }

    if (form.reasoning_param !== reasoningParamFromModel(original)) {
      // Backend PATCH sets fields verbatim: send the merged object (or an
      // empty one to clear) so other default_config keys survive.
      payload.default_config =
        buildDefaultConfig(original.default_config, form.reasoning_param) ?? {}
    }

    return payload
  }

  const handleSubmit = async () => {
    if (!validate()) return

    setSaving(true)
    setSubmitError(null)

    try {
      if (isEdit && model) {
        const payload = buildUpdatePayload(model)
        const updated = await customModelsAPI.update(model.id, payload)
        onSaved?.(updated)
        onClose()
      } else {
        const created = await customModelsAPI.create(buildCreatePayload())
        setCreatedModel(created)
        onSaved?.(created)
      }
    } catch (error: any) {
      const rawDetail =
        error?.response?.data?.detail ??
        (error instanceof Error ? error.message : null)
      // FastAPI 422 returns `detail` as an array of {loc,msg,...} objects.
      // Rendering that array as a JSX child throws ("Objects are not valid
      // as a React child") and takes the whole page down, so flatten any
      // non-string shape into a readable string first.
      const detail = coerceErrorDetail(rawDetail)
      setSubmitError(
        detail ||
          (isEdit
            ? t('customModels.form.updateFailed')
            : t('customModels.form.createFailed')),
      )
    } finally {
      setSaving(false)
    }
  }

  const handleTestCreated = async () => {
    if (!createdModel) return
    setTestLoading(true)
    setTestResult(null)
    try {
      const result = await customModelsAPI.testConnection(createdModel.id)
      setTestResult({ type: result.status, message: result.message })
    } catch (error: any) {
      const detail =
        error?.response?.data?.detail || t('customModels.form.testFailed')
      setTestResult({ type: 'error', message: detail })
    } finally {
      setTestLoading(false)
    }
  }

  const fieldError = (key: keyof FormState) =>
    errors[key] && (
      <p
        className="mt-1 text-sm text-red-600 dark:text-red-400"
        data-testid={`custom-model-error-${key}`}
      >
        {errors[key]}
      </p>
    )

  return (
    <Dialog open={isOpen} onClose={onClose} className="relative z-50">
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-black/30 dark:bg-black/50"
        aria-hidden="true"
      />

      {/* Full-screen container to center the panel */}
      <div className="fixed inset-0 flex items-center justify-center p-4">
        <Dialog.Panel
          className="mx-auto w-full max-w-2xl rounded-2xl bg-white shadow-xl dark:bg-zinc-800"
          data-testid="custom-model-form-modal"
        >
          {/* Header */}
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <div>
              <Dialog.Title className="text-lg font-semibold text-zinc-900 dark:text-white">
                {isEdit
                  ? t('customModels.form.editTitle')
                  : t('customModels.form.createTitle')}
              </Dialog.Title>
              <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
                {t('customModels.form.subtitle')}
              </p>
            </div>
            <button
              onClick={onClose}
              className="rounded-md p-2 text-zinc-400 transition-colors hover:text-zinc-500 dark:text-zinc-500 dark:hover:text-zinc-400"
              aria-label={t('shared.alertDialog.close')}
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>

          {/* Content */}
          <div className="max-h-[70vh] overflow-y-auto px-6 py-4">
            {createdModel ? (
              /* Success step after create: offer an immediate connection test. */
              <div
                className="space-y-4"
                data-testid="custom-model-form-success"
              >
                <Alert variant="success">
                  <p className="text-sm text-emerald-700 dark:text-emerald-400">
                    {t('customModels.form.successMessage', {
                      name: createdModel.name,
                    })}
                  </p>
                </Alert>

                {testResult && (
                  <div data-testid="custom-model-form-test-result">
                    <Alert
                      variant={
                        testResult.type === 'success' ? 'success' : 'error'
                      }
                    >
                      <div
                        className={`text-sm whitespace-pre-wrap ${
                          testResult.type === 'success'
                            ? 'text-emerald-700 dark:text-emerald-400'
                            : 'text-red-700 dark:text-red-400'
                        }`}
                      >
                        {testResult.message}
                      </div>
                    </Alert>
                  </div>
                )}

                <div className="flex justify-end space-x-2">
                  <Button
                    variant="outline"
                    onClick={handleTestCreated}
                    disabled={testLoading}
                    data-testid="custom-model-form-test-button"
                  >
                    {testLoading
                      ? t('customModels.form.testing')
                      : t('customModels.form.testConnection')}
                  </Button>
                  <Button
                    variant="filled"
                    onClick={onClose}
                    data-testid="custom-model-form-close-button"
                  >
                    {t('customModels.form.close')}
                  </Button>
                </div>
              </div>
            ) : (
              <div className="space-y-4">
                {submitError && (
                  <div data-testid="custom-model-form-error">
                    <Alert variant="error">
                      <p className="text-sm text-red-700 dark:text-red-400">
                        {submitError}
                      </p>
                    </Alert>
                  </div>
                )}

                {/* Name */}
                <div>
                  <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('customModels.form.name')}
                    <span className="ml-1 text-red-600 dark:text-red-400">
                      *
                    </span>
                  </label>
                  <Input
                    type="text"
                    maxLength={100}
                    value={form.name}
                    onChange={(e) => setField('name', e.target.value)}
                    placeholder={t('customModels.form.namePlaceholder')}
                    data-testid="custom-model-name-input"
                  />
                  {fieldError('name')}
                </div>

                {/* Description */}
                <div>
                  <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('customModels.form.description')}
                  </label>
                  <Textarea
                    rows={2}
                    value={form.description}
                    onChange={(e) => setField('description', e.target.value)}
                    placeholder={t('customModels.form.descriptionPlaceholder')}
                    data-testid="custom-model-description-input"
                  />
                </div>

                {/* Base URL */}
                <div>
                  <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('customModels.form.baseUrl')}
                    <span className="ml-1 text-red-600 dark:text-red-400">
                      *
                    </span>
                  </label>
                  <Input
                    type="text"
                    value={form.base_url}
                    onChange={(e) => setField('base_url', e.target.value)}
                    placeholder="https://api.example.com/v1"
                    data-testid="custom-model-base-url-input"
                  />
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('customModels.form.baseUrlHelp')}
                  </p>
                  {fieldError('base_url')}
                  {showHttpWarning && (
                    <p
                      className="mt-1 text-sm text-amber-600 dark:text-amber-400"
                      data-testid="custom-model-http-warning"
                    >
                      {t('customModels.form.httpWarning')}
                    </p>
                  )}
                  {showHttpKeyWarning && (
                    <p
                      className="mt-1 text-sm font-medium text-red-600 dark:text-red-400"
                      data-testid="custom-model-http-key-warning"
                    >
                      {t('customModels.form.httpKeyWarning')}
                    </p>
                  )}
                </div>

                {/* Endpoint model name */}
                <div>
                  <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('customModels.form.endpointModelName')}
                    <span className="ml-1 text-red-600 dark:text-red-400">
                      *
                    </span>
                  </label>
                  <Input
                    type="text"
                    value={form.endpoint_model_name}
                    onChange={(e) =>
                      setField('endpoint_model_name', e.target.value)
                    }
                    placeholder="llama-3.3-70b-instruct"
                    maxLength={255}
                    data-testid="custom-model-endpoint-name-input"
                  />
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('customModels.form.endpointModelNameHelp')}
                  </p>
                  {fieldError('endpoint_model_name')}
                </div>

                {/* Requires API key */}
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <span className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
                      {t('customModels.form.requiresApiKey')}
                    </span>
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t('customModels.form.requiresApiKeyHelp')}
                    </p>
                  </div>
                  <div data-testid="custom-model-requires-key-toggle">
                    <ToggleSwitch
                      enabled={form.requires_api_key}
                      onChange={(enabled) =>
                        setField('requires_api_key', enabled)
                      }
                    />
                  </div>
                </div>

                {/* Reasoning parameter (default_config.reasoning_config) */}
                <div>
                  <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('customModels.form.reasoningParam')}
                  </label>
                  <Select
                    value={form.reasoning_param}
                    onValueChange={(v) => setField('reasoning_param', v)}
                  >
                    <SelectTrigger data-testid="custom-model-reasoning-select">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="none">
                        {t('customModels.form.reasoningParamNone')}
                      </SelectItem>
                      {REASONING_PARAM_OPTIONS.map((param) => (
                        <SelectItem key={param} value={param}>
                          {param}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('customModels.form.reasoningParamHelp')}
                  </p>
                </div>

                {/* API key (create mode only, when a key is required) */}
                {!isEdit && form.requires_api_key && (
                  <div>
                    <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                      {t('customModels.form.apiKey')}
                    </label>
                    <div className="relative">
                      <Input
                        type={showApiKey ? 'text' : 'password'}
                        value={form.api_key}
                        onChange={(e) => setField('api_key', e.target.value)}
                        placeholder={t('customModels.form.apiKeyPlaceholder')}
                        className="pr-10"
                        data-testid="custom-model-api-key-input"
                      />
                      <button
                        type="button"
                        onClick={() => setShowApiKey((prev) => !prev)}
                        className="absolute inset-y-0 right-0 flex items-center pr-3 text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-300"
                      >
                        {showApiKey ? (
                          <EyeSlashIcon className="h-4 w-4" />
                        ) : (
                          <EyeIcon className="h-4 w-4" />
                        )}
                      </button>
                    </div>
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t('customModels.form.apiKeyHelp')}
                    </p>
                  </div>
                )}

                {/* Concurrency limit (llm_models.max_concurrent_requests) */}
                <div>
                  <label
                    htmlFor="custom-model-max-concurrent-requests"
                    className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300"
                  >
                    {t('customModels.form.maxConcurrentRequests')}
                  </label>
                  <Input
                    id="custom-model-max-concurrent-requests"
                    type="number"
                    min={1}
                    max={MAX_CONCURRENT_REQUESTS_LIMIT}
                    step={1}
                    value={form.max_concurrent_requests}
                    onChange={(e) =>
                      setField('max_concurrent_requests', e.target.value)
                    }
                    placeholder="2"
                    data-testid="custom-model-max-concurrent-requests-input"
                  />
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('customModels.form.maxConcurrentRequestsHelp')}
                  </p>
                  {fieldError('max_concurrent_requests')}
                </div>

                {/* Request timeout (llm_models.request_timeout_seconds) */}
                <div>
                  <label
                    htmlFor="custom-model-request-timeout-seconds"
                    className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300"
                  >
                    {t('customModels.form.requestTimeoutSeconds')}
                  </label>
                  <Input
                    id="custom-model-request-timeout-seconds"
                    type="number"
                    min={MIN_REQUEST_TIMEOUT_SECONDS}
                    max={MAX_REQUEST_TIMEOUT_SECONDS}
                    step={1}
                    value={form.request_timeout_seconds}
                    onChange={(e) =>
                      setField('request_timeout_seconds', e.target.value)
                    }
                    placeholder={String(DEFAULT_REQUEST_TIMEOUT_SECONDS)}
                    data-testid="custom-model-request-timeout-seconds-input"
                  />
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('customModels.form.requestTimeoutSecondsHelp', {
                      default: DEFAULT_REQUEST_TIMEOUT_SECONDS,
                      min: MIN_REQUEST_TIMEOUT_SECONDS,
                      max: MAX_REQUEST_TIMEOUT_SECONDS,
                      quick: QUICK_GRADING_CALL_SECONDS,
                    })}
                  </p>
                  {fieldError('request_timeout_seconds')}
                </div>

                {/* Pricing */}
                <div>
                  <label className="mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('customModels.form.pricing')}
                  </label>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <Input
                        type="number"
                        min={0}
                        step="0.01"
                        value={form.input_cost}
                        onChange={(e) => setField('input_cost', e.target.value)}
                        placeholder={t('customModels.form.inputCost')}
                        data-testid="custom-model-input-cost-input"
                      />
                    </div>
                    <div>
                      <Input
                        type="number"
                        min={0}
                        step="0.01"
                        value={form.output_cost}
                        onChange={(e) =>
                          setField('output_cost', e.target.value)
                        }
                        placeholder={t('customModels.form.outputCost')}
                        data-testid="custom-model-output-cost-input"
                      />
                    </div>
                  </div>
                  <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                    {t('customModels.form.pricingHelp')}
                  </p>
                  {fieldError('input_cost')}
                </div>
              </div>
            )}
          </div>

          {/* Footer */}
          {!createdModel && (
            <div className="flex items-center justify-end space-x-2 border-t border-zinc-200 px-6 py-4 dark:border-zinc-700">
              <Button
                variant="outline"
                onClick={onClose}
                disabled={saving}
                data-testid="custom-model-form-cancel"
              >
                {t('customModels.form.cancel')}
              </Button>
              <Button
                variant="filled"
                onClick={handleSubmit}
                disabled={saving}
                data-testid="custom-model-form-submit"
              >
                {saving
                  ? t('customModels.form.saving')
                  : isEdit
                    ? t('customModels.form.saveChanges')
                    : t('customModels.form.create')}
              </Button>
            </div>
          )}
        </Dialog.Panel>
      </div>
    </Dialog>
  )
}
