/**
 * ReferenceFieldsStep — wizard step 3 (reference field selection).
 *
 * Extracted from EvaluationBuilder.tsx `renderWizardStep()`
 * (`case 'reference_fields'`). For an LLM judge it also picks the task field
 * that holds the case facts the judge sees.
 */

'use client'

import { Badge } from '@/components/shared/Badge'
import { Checkbox } from '@/components/shared/Checkbox'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useI18n } from '@/contexts/I18nContext'
import { InformationCircleIcon } from '@heroicons/react/24/outline'

/** Select value of the automatic facts-field choice (no field stored). */
export const AUTO_FACTS_FIELD = '__auto__'

interface ReferenceOption {
  value: string
  label: string
}

export interface ReferenceFieldsStepProps {
  /** Reference field options, memoized by caller. */
  referenceOptions: ReferenceOption[]
  /** Currently selected reference fields. */
  selectedFields: string[]
  /** Toggles a reference field (wizard's `handleFieldToggle`). */
  onFieldToggle: (
    fieldType: 'prediction_fields' | 'reference_fields',
    value: string,
  ) => void
  /**
   * The LLM judge's case-facts field (`metric_parameters.facts_field`):
   * shown for LLM judges only. Unset means automatic: the field the
   * generation prompt reads, else sachverhalt, aufgabe, text or input.
   */
  factsField?: {
    value: string | undefined
    onChange: (field: string | undefined) => void
  }
}

export function ReferenceFieldsStep({
  referenceOptions,
  selectedFields,
  onFieldToggle,
  factsField,
}: ReferenceFieldsStepProps) {
  const { t } = useI18n()

  return (
    <div className="space-y-4">
      <h4 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
        {t('evaluationBuilder.steps.referenceFields.title')}
      </h4>
      <p className="text-xs text-zinc-500">
        {t('evaluationBuilder.steps.referenceFields.description')}
      </p>
      <div className="space-y-2">
        {referenceOptions.length > 0 ? (
          referenceOptions.map((opt) => (
            <label
              key={opt.value}
              className="flex cursor-pointer items-center gap-2 rounded p-2 hover:bg-zinc-50 dark:hover:bg-zinc-800"
            >
              <Checkbox
                checked={selectedFields.includes(opt.value)}
                onChange={() => onFieldToggle('reference_fields', opt.value)}
              />
              <span className="text-sm">{opt.label}</span>
              <Badge variant="default" className="text-[10px]">
                {t('evaluationBuilder.fields.reference')}
              </Badge>
            </label>
          ))
        ) : (
          <p className="py-4 text-xs text-zinc-500 italic">
            {t('evaluationBuilder.fields.noReferenceFields')}
          </p>
        )}
      </div>
      {new Set(selectedFields).size > 1 && (
        <div className="rounded-lg bg-emerald-50 p-3 dark:bg-emerald-900/20">
          <div className="flex items-start gap-2">
            <InformationCircleIcon className="mt-0.5 h-4 w-4 text-emerald-500" />
            <div className="text-xs text-emerald-700 dark:text-emerald-300">
              <strong>
                {t('evaluationBuilder.fields.multipleReferencesTitle')}
              </strong>{' '}
              {t('evaluationBuilder.fields.multipleReferencesDescription')}
            </div>
          </div>
        </div>
      )}
      {factsField && (
        <div>
          <label
            htmlFor="evaluation-facts-field"
            className="mb-2 block text-xs font-medium text-zinc-700 dark:text-zinc-300"
          >
            {t('evaluationBuilder.steps.referenceFields.factsField.label')}
          </label>
          <Select
            searchable
            value={factsField.value || AUTO_FACTS_FIELD}
            onValueChange={(value: string) =>
              factsField.onChange(
                value === AUTO_FACTS_FIELD ? undefined : value,
              )
            }
          >
            <SelectTrigger
              id="evaluation-facts-field"
              data-testid="evaluation-facts-field"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem pinned value={AUTO_FACTS_FIELD}>
                {t('evaluationBuilder.steps.referenceFields.factsField.auto')}
              </SelectItem>
              {[
                ...new Set([
                  ...referenceOptions.map((opt) => opt.value),
                  ...(factsField.value ? [factsField.value] : []),
                ]),
              ].map((field) => (
                <SelectItem key={field} value={field}>
                  {field}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
            {t(
              'evaluationBuilder.steps.referenceFields.factsField.description',
            )}
          </p>
        </div>
      )}
    </div>
  )
}
