'use client'

import { Alert } from '@/components/shared/Alert'
import { Input } from '@/components/shared/Input'
import { useI18n } from '@/contexts/I18nContext'
import { partHasContent } from '@/lib/exam/examForm'
import {
  examPartDefs,
  isTextPartKey,
  type ExamExtraPart,
  type ExamFormState,
} from '@/lib/exam/examParts'
import { intlTag } from '@/lib/i18n/locales'
import { TASK_TITLE_MAX_LENGTH } from '@/lib/utils/taskLabel'

import { AddPartMenu } from './AddPartMenu'
import { PartEditor, type PartCommit } from './PartEditor'
import { PartPill } from './PartPill'

export interface StructuredExamFormProps {
  form: ExamFormState
  onChange: (next: ExamFormState) => void
  /** Which part editor is open (null: the pill grid). Controlled by the
   *  host, so Escape or a backdrop click can close the editor instead of a
   *  dialog around the form. */
  openPart: string | null
  onOpenPartChange: (key: string | null) => void
  /** The host's own parts next to the text parts (see lib/exam/examParts). */
  extraParts?: readonly ExamExtraPart<any>[]
  /** Show the "existing attempts refer to the old version" notice. */
  showAttemptWarning?: boolean
  /** Parts this host does not offer. Parts already added stay visible. */
  hiddenParts?: string[]
  /** Hide the title field (the title is set elsewhere). */
  hideTitle?: boolean
  /** The title field names this exam as a task of its project
   *  (`tasks.title`): optional, at most 200 characters. Wins over
   *  `hideTitle`. */
  taskTitle?: boolean
  /** The id of the task title field, unique per form on the page. */
  titleInputId?: string
}

/**
 * The pill-based exam content form (core 2.132): the title, the required
 * parts (case text and reference solution) and the optional ones the "+"
 * menu adds. Each pill opens its part's editor IN PLACE of the grid. Pure
 * over its props: the host persists the form (as task data through
 * lib/exam/examForm, plus whatever its extra parts store).
 */
export function StructuredExamForm({
  form,
  onChange,
  openPart,
  onOpenPartChange,
  extraParts = [],
  showAttemptWarning = false,
  hiddenParts = [],
  hideTitle = false,
  taskTitle = false,
  titleInputId = 'structured-exam-task-title',
}: StructuredExamFormProps) {
  const { t, locale } = useI18n()
  const defs = examPartDefs(extraParts)
  const extraOf = (key: string) => extraParts.find((p) => p.def.key === key)

  const addPart = (key: string) => {
    if (!form.enabledOptional.includes(key)) {
      const extra = extraOf(key)
      const parts =
        extra?.initialValue && form.parts[key] === undefined
          ? { ...form.parts, [key]: extra.initialValue(form) }
          : form.parts
      onChange({
        ...form,
        parts,
        enabledOptional: [...form.enabledOptional, key],
      })
    }
    onOpenPartChange(key) // adding opens the part's editor at once
  }

  const removePart = (key: string) => {
    const def = defs.find((d) => d.key === key)
    if (!def || def.required) return
    if (
      partHasContent(form, key, extraParts) &&
      !window.confirm(
        t('student.exam.create.parts.removeConfirm', {
          label: t(def.labelKey),
        }),
      )
    ) {
      return
    }
    const parts = { ...form.parts }
    delete parts[key]
    onChange({
      ...form,
      enabledOptional: form.enabledOptional.filter((k) => k !== key),
      texts: isTextPartKey(key) ? { ...form.texts, [key]: '' } : form.texts,
      parts,
    })
  }

  const savePart = (key: string, commit: PartCommit) => {
    if ('text' in commit) {
      onChange({ ...form, texts: { ...form.texts, [key]: commit.text } })
      onOpenPartChange(null)
      return
    }
    const parts = { ...form.parts, [key]: commit.value, ...commit.also }
    // A part committed along (a grade key read from the same sheet) also
    // lights up its own pill.
    const added = Object.entries(commit.also)
      .filter(
        ([other, value]) =>
          !form.enabledOptional.includes(other) &&
          (extraOf(other)?.hasContent(value) ?? false),
      )
      .map(([other]) => other)
    onChange({
      ...form,
      parts,
      enabledOptional: [...form.enabledOptional, ...added],
    })
    onOpenPartChange(null)
  }

  const partSummary = (key: string): string | null => {
    const extra = extraOf(key)
    if (extra) {
      return extra.summary?.(form.parts[key], { form, locale, t }) ?? null
    }
    const len = isTextPartKey(key) ? (form.texts[key] ?? '').trim().length : 0
    return len > 0
      ? t('student.exam.create.parts.chars', {
          count: len.toLocaleString(intlTag(locale)),
        })
      : null
  }

  const enabledParts = defs.filter(
    (d) => d.required || form.enabledOptional.includes(d.key),
  )
  const availableParts = defs.filter(
    (d) =>
      !d.required &&
      !form.enabledOptional.includes(d.key) &&
      !hiddenParts.includes(d.key),
  )
  const openDef = openPart ? defs.find((d) => d.key === openPart) : undefined

  if (openDef) {
    return (
      <PartEditor
        key={openDef.key}
        def={openDef}
        form={form}
        extra={extraOf(openDef.key)}
        onSave={(commit) => savePart(openDef.key, commit)}
        onCancel={() => onOpenPartChange(null)}
      />
    )
  }

  return (
    <>
      {showAttemptWarning && (
        <div data-testid="exam-edit-attempt-warning" className="mb-4">
          <Alert variant="warning">
            <p className="text-sm text-amber-800 dark:text-amber-300">
              {t('student.exam.edit.attemptWarning')}
            </p>
          </Alert>
        </div>
      )}

      <div className="space-y-5">
        {taskTitle ? (
          <div className="space-y-1.5">
            <label
              htmlFor={titleInputId}
              className="text-sm font-medium text-zinc-700 dark:text-zinc-300"
            >
              {t('projects.creation.structuredExam.taskTitle.label')}
            </label>
            <Input
              id={titleInputId}
              data-testid="structured-exam-task-title"
              value={form.title}
              maxLength={TASK_TITLE_MAX_LENGTH}
              onChange={(e) => onChange({ ...form, title: e.target.value })}
              placeholder={t(
                'projects.creation.structuredExam.taskTitle.placeholder',
              )}
            />
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              {t('projects.creation.structuredExam.taskTitle.hint')}
            </p>
          </div>
        ) : null}
        {!hideTitle && !taskTitle && (
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
              {t('student.exam.create.titleField')}
              <span className="ml-0.5 text-red-500">*</span>
            </label>
            <Input
              value={form.title}
              onChange={(e) => onChange({ ...form, title: e.target.value })}
              placeholder={t('student.exam.create.titlePlaceholder')}
            />
          </div>
        )}

        <div className="space-y-2">
          <p className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
            {t('student.exam.create.parts.title')}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            {enabledParts.map((def) => (
              <PartPill
                key={def.key}
                def={def}
                filled={partHasContent(form, def.key, extraParts)}
                summary={partSummary(def.key)}
                onOpen={() => onOpenPartChange(def.key)}
                onRemove={def.required ? undefined : () => removePart(def.key)}
              />
            ))}
            <AddPartMenu available={availableParts} onAdd={addPart} />
          </div>
          <p className="text-xs text-zinc-400 dark:text-zinc-500">
            {t('student.exam.create.parts.hint')}
          </p>
        </div>
      </div>
    </>
  )
}

export default StructuredExamForm
