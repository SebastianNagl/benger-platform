'use client'

import { CheckCircleIcon, XMarkIcon } from '@heroicons/react/24/outline'

import { useI18n } from '@/contexts/I18nContext'

import {
  EMPTY_PILL_CLASSES,
  PART_PILL_CLASSES,
  type ExamPartDef,
} from '@/lib/exam/examParts'

interface PartPillProps {
  def: ExamPartDef
  filled: boolean
  /** Short content summary shown on a filled pill ("1.234 Zeichen"). */
  summary: string | null
  onOpen: () => void
  /** Present only for optional pills — required parts can't be removed. */
  onRemove?: () => void
}

/**
 * One content-part pill of the structured exam form. A div wrapping two sibling
 * buttons (open + remove) — never a button inside a button. Empty parts render
 * dashed/neutral; filled parts get their registry color + a check icon.
 */
export function PartPill({
  def,
  filled,
  summary,
  onOpen,
  onRemove,
}: PartPillProps) {
  const { t } = useI18n()
  const label = t(def.labelKey)

  return (
    <div
      // eslint-disable-next-line no-restricted-syntax -- the part's colour matches its bookmark tab in the exam view (lib/exam/examParts.ts); no shared pill carries it
      className={`inline-flex items-center gap-1 rounded-full border text-sm font-medium transition-colors ${
        filled ? PART_PILL_CLASSES[def.color] : EMPTY_PILL_CLASSES
      }`}
      data-testid={`exam-part-pill-${def.key}`}
    >
      <button
        type="button"
        onClick={onOpen}
        className={`flex items-center gap-1.5 py-1.5 pl-3 ${onRemove ? 'pr-1' : 'pr-3'} focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500`}
      >
        {filled && <CheckCircleIcon className="h-4 w-4 shrink-0" />}
        <span>
          {label}
          {def.required && <span className="ml-0.5 text-red-500">*</span>}
        </span>
        <span className="text-xs opacity-70">
          {filled && summary
            ? summary
            : !filled
              ? t('student.exam.create.parts.empty')
              : null}
        </span>
      </button>
      {onRemove && (
        <button
          type="button"
          onClick={onRemove}
          aria-label={t('student.exam.create.parts.remove') + `: ${label}`}
          className="mr-1.5 rounded-full p-0.5 opacity-60 hover:opacity-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2 dark:focus-visible:ring-offset-zinc-900"
          data-testid={`exam-part-remove-${def.key}`}
        >
          <XMarkIcon className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  )
}

export default PartPill
