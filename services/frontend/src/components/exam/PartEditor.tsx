'use client'

import { ChevronLeftIcon } from '@heroicons/react/24/outline'
import { useState } from 'react'

import { Button } from '@/components/shared/Button'
import { useI18n } from '@/contexts/I18nContext'
import type {
  ExamExtraPart,
  ExamFormState,
  ExamPartDef,
} from '@/lib/exam/examParts'

import { ExtractableTextField } from './ExtractableTextField'

/** What a part editor commits: a text part's text, or an extra part's
 *  value with the other parts it commits along (`also`). */
export type PartCommit =
  { text: string } | { value: unknown; also: Record<string, unknown> }

interface PartEditorProps {
  def: ExamPartDef
  form: ExamFormState
  /** The host's part, for a part with `editor: 'custom'`. */
  extra?: ExamExtraPart<any>
  /** Commit the local buffer back into the form. */
  onSave: (commit: PartCommit) => void
  /** Discard the local buffer (a changed buffer asks first). */
  onCancel: () => void
}

const same = (a: unknown, b: unknown) =>
  JSON.stringify(a ?? null) === JSON.stringify(b ?? null)

/**
 * The editor of one part, shown IN PLACE of the pill grid (a nested dialog
 * would break the outside click of a dialog around the form). Edits happen
 * on a local buffer: "Apply" commits it, back and cancel discard it, after
 * asking when it changed. A text part is an extractable text field; an
 * extra part renders the host's editor inside this frame.
 */
export function PartEditor({
  def,
  form,
  extra,
  onSave,
  onCancel,
}: PartEditorProps) {
  const { t } = useI18n()
  const initialText =
    def.editor === 'text'
      ? (form.texts[def.key as keyof ExamFormState['texts']] ?? '')
      : ''
  const initialValue = def.editor === 'custom' ? form.parts[def.key] : undefined
  const [text, setText] = useState(initialText)
  const [value, setValue] = useState<unknown>(initialValue)
  const [also, setAlso] = useState<Record<string, unknown>>({})
  const [applyBlocked, setApplyBlocked] = useState(false)

  const dirty =
    def.editor === 'text'
      ? text !== initialText
      : !same(value, initialValue) || Object.keys(also).length > 0

  const handleCancel = () => {
    if (
      dirty &&
      !window.confirm(t('student.exam.create.editor.discardConfirm'))
    ) {
      return
    }
    onCancel()
  }

  const handleSave = () => {
    if (def.editor === 'text') {
      onSave({ text })
      return
    }
    if (applyBlocked) return
    onSave({ value, also })
  }

  return (
    <div data-testid={`exam-part-editor-${def.key}`}>
      <div className="mb-4 flex items-center gap-2">
        <button
          type="button"
          onClick={handleCancel}
          aria-label={t('student.exam.create.editor.back')}
          className="rounded-md p-1 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-600 focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 dark:hover:bg-zinc-800"
        >
          <ChevronLeftIcon className="h-5 w-5" />
        </button>
        <h3 className="text-base font-semibold text-zinc-900 dark:text-white">
          {t(def.labelKey)}
          {def.required && <span className="ml-0.5 text-red-500">*</span>}
        </h3>
      </div>

      <div className="max-h-[60vh] overflow-y-auto pr-1">
        {def.editor === 'text' && (
          <ExtractableTextField
            label={t(def.labelKey)}
            value={text}
            onChange={setText}
            required={def.required}
            placeholder={t(def.placeholderKey)}
            rows={14}
            confirmOverwrite
          />
        )}
        {def.editor === 'custom' &&
          extra?.renderEditor({
            value: initialValue,
            onChange: setValue,
            form,
            alsoCommit: (key, other) =>
              setAlso((current) => ({ ...current, [key]: other })),
            setApplyBlocked,
          })}
      </div>

      <div className="mt-6 flex items-center justify-end gap-3">
        <Button variant="outline" onClick={handleCancel}>
          {t('common.cancel')}
        </Button>
        <Button
          variant="filled"
          onClick={handleSave}
          disabled={def.editor === 'custom' && applyBlocked}
          data-testid="exam-part-editor-apply"
        >
          {t('student.exam.create.editor.apply')}
        </Button>
      </div>
    </div>
  )
}

export default PartEditor
