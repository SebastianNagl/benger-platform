/**
 * The content parts of a structured exam (core 2.133): what the
 * structured exam form offers as pills, how each is edited and where it
 * lives in the exam task's data.
 *
 * The platform owns the text parts: the case text (Angabe) and the
 * reference solution (Musterlösung), both required, and the optional
 * outline, Bearbeitervermerk, Zusatzmaterial and grading notes. A host of
 * the form adds parts of its own (a grading sheet, a grade key, exam facts)
 * as `ExamExtraPart`s: their own value, content check, summary, editor and,
 * when they are task data, their task-data mapping. `order` places every
 * part in one sequence (the text parts use 10, 20, 30, 60, 70, 80).
 *
 * React-free apart from types, so it stays unit-testable.
 */

import type { ReactNode } from 'react'

export type ExamPartColor =
  | 'amber'
  | 'emerald'
  | 'violet'
  | 'rose'
  | 'indigo'
  | 'sky'
  | 'teal'
  | 'orange'
  | 'zinc'

export interface ExamPartDef {
  key: string
  /** 'text': an extractable text field the form edits itself; 'custom': a
   *  part whose editor its host supplies (`ExamExtraPart`). */
  editor: 'text' | 'custom'
  required: boolean
  /** Catalog keys of the part's label and placeholder. */
  labelKey: string
  placeholderKey: string
  /** Shown in the "+" picker so the user knows what the part does. */
  descriptionKey: string
  color: ExamPartColor
  /** Position among all parts (pills and the "+" menu follow it). */
  order: number
}

export type ExamTextPartKey =
  | 'angabe'
  | 'musterloesung'
  | 'gliederung'
  | 'bearbeitervermerk'
  | 'zusatzmaterial'
  | 'korrekturhinweise'

export interface ExamTextPartDef extends ExamPartDef {
  key: ExamTextPartKey
  editor: 'text'
}

export const EXAM_TEXT_PARTS: readonly ExamTextPartDef[] = [
  {
    key: 'angabe',
    editor: 'text',
    required: true,
    labelKey: 'student.exam.create.angabe',
    placeholderKey: 'student.exam.create.angabePlaceholder',
    descriptionKey: 'student.exam.create.angabeDescription',
    color: 'amber',
    order: 10,
  },
  {
    key: 'musterloesung',
    editor: 'text',
    required: true,
    labelKey: 'student.exam.create.musterloesung',
    placeholderKey: 'student.exam.create.musterloesungPlaceholder',
    descriptionKey: 'student.exam.create.musterloesungDescription',
    color: 'emerald',
    order: 20,
  },
  {
    key: 'gliederung',
    editor: 'text',
    required: false,
    labelKey: 'student.exam.create.gliederung',
    placeholderKey: 'student.exam.create.gliederungPlaceholder',
    descriptionKey: 'student.exam.create.gliederungDescription',
    color: 'violet',
    order: 30,
  },
  {
    key: 'bearbeitervermerk',
    editor: 'text',
    required: false,
    labelKey: 'student.exam.create.bearbeitervermerk',
    placeholderKey: 'student.exam.create.bearbeitervermerkPlaceholder',
    descriptionKey: 'student.exam.create.bearbeitervermerkDescription',
    color: 'sky',
    order: 60,
  },
  {
    key: 'zusatzmaterial',
    editor: 'text',
    required: false,
    labelKey: 'student.exam.create.zusatzmaterial',
    placeholderKey: 'student.exam.create.zusatzmaterialPlaceholder',
    descriptionKey: 'student.exam.create.zusatzmaterialDescription',
    color: 'teal',
    order: 70,
  },
  {
    key: 'korrekturhinweise',
    editor: 'text',
    required: false,
    labelKey: 'student.exam.create.korrekturhinweise',
    placeholderKey: 'student.exam.create.korrekturhinweisePlaceholder',
    descriptionKey: 'student.exam.create.korrekturhinweiseDescription',
    color: 'orange',
    order: 80,
  },
]

/**
 * Text part → task data key (the exam answer primitives read the case text
 * from `sachverhalt` and grade against `musterloesung`).
 */
export const EXAM_TASK_DATA_KEYS: Record<ExamTextPartKey, string> = {
  angabe: 'sachverhalt',
  musterloesung: 'musterloesung',
  gliederung: 'muster_gliederung',
  bearbeitervermerk: 'bearbeitervermerk',
  zusatzmaterial: 'zusatzmaterial',
  korrekturhinweise: 'korrekturhinweise',
}

export function isTextPartKey(key: string): key is ExamTextPartKey {
  return EXAM_TEXT_PARTS.some((p) => p.key === key)
}

/** The structured exam form's state (see ./examForm). */
export interface ExamFormState {
  title: string
  /** Text part contents, keyed by part. Absent or blank: not provided. */
  texts: Partial<Record<ExamTextPartKey, string>>
  /** The values of the host's extra parts, keyed by part. */
  parts: Record<string, unknown>
  /** Optional parts the user added as pills, in add order (UI state; what
   *  is saved follows the content, not this list). */
  enabledOptional: string[]
}

type Translate = (key: string, vars?: Record<string, string | number>) => string

/** What an extra part's editor works with, inside the form's part frame. */
export interface ExamPartEditorProps<V = unknown> {
  /** The part's value when the editor opened (the buffer starts here). */
  value: V | undefined
  /** Update the buffer; "Apply" commits it. */
  onChange: (value: V) => void
  form: ExamFormState
  /** Commit another part's value together with this one (a grade key read
   *  from the same uploaded sheet, say). That part is added to the form. */
  alsoCommit: (key: string, value: unknown) => void
  /** Keep "Apply" disabled while the editor still waits for an answer. */
  setApplyBlocked: (blocked: boolean) => void
}

/** A part a host of the structured exam form adds to the text parts. */
export interface ExamExtraPart<V = unknown> {
  def: ExamPartDef & { editor: 'custom' }
  hasContent: (value: V | undefined) => boolean
  /** The value a part starts from when the user adds it. */
  initialValue?: (form: ExamFormState) => V
  /** The short summary on a filled pill ("12 steps, 100 points"). */
  summary?: (
    value: V | undefined,
    context: { form: ExamFormState; locale: string; t: Translate },
  ) => string | null
  /** The part's editor, framed by the form (title, back, apply, cancel). */
  renderEditor: (props: ExamPartEditorProps<V>) => ReactNode
  /** For a part stored in the task data: the keys it writes. */
  toTaskData?: (value: V | undefined) => Record<string, string>
  /** Read back from the task data; undefined when the data has none. */
  fromTaskData?: (data: Record<string, unknown>) => V | undefined
  /** Every task data key the part owns (dropped before a merge writes it). */
  taskDataKeys?: readonly string[]
}

/** Every part of a form with these extra parts, in order. */
export function examPartDefs(
  extraParts: readonly ExamExtraPart<any>[] = [],
): ExamPartDef[] {
  return [...EXAM_TEXT_PARTS, ...extraParts.map((p) => p.def)].sort(
    (a, b) => a.order - b.order,
  )
}

/** The definition of `key`, or undefined for an unknown part. */
export function findPartDef(
  key: string,
  extraParts: readonly ExamExtraPart<any>[] = [],
): ExamPartDef | undefined {
  return examPartDefs(extraParts).find((p) => p.key === key)
}

/**
 * Literal Tailwind classes per color for a FILLED pill (JIT-safe, no string
 * interpolation). Where a part also exists in the exam view, the color
 * matches its bookmark tab there (amber: case text, violet: outline).
 */
export const PART_PILL_CLASSES: Record<ExamPartColor, string> = {
  amber:
    'border-amber-300 bg-amber-100 text-amber-800 hover:bg-amber-200 dark:border-amber-700 dark:bg-amber-900/40 dark:text-amber-300 dark:hover:bg-amber-900/60',
  emerald:
    'border-emerald-300 bg-emerald-100 text-emerald-800 hover:bg-emerald-200 dark:border-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300 dark:hover:bg-emerald-900/60',
  violet:
    'border-violet-300 bg-violet-100 text-violet-800 hover:bg-violet-200 dark:border-violet-700 dark:bg-violet-900/40 dark:text-violet-300 dark:hover:bg-violet-900/60',
  indigo:
    'border-indigo-300 bg-indigo-100 text-indigo-800 hover:bg-indigo-200 dark:border-indigo-700 dark:bg-indigo-900/40 dark:text-indigo-300 dark:hover:bg-indigo-900/60',
  rose: 'border-rose-300 bg-rose-100 text-rose-800 hover:bg-rose-200 dark:border-rose-700 dark:bg-rose-900/40 dark:text-rose-300 dark:hover:bg-rose-900/60',
  sky: 'border-sky-300 bg-sky-100 text-sky-800 hover:bg-sky-200 dark:border-sky-700 dark:bg-sky-900/40 dark:text-sky-300 dark:hover:bg-sky-900/60',
  teal: 'border-teal-300 bg-teal-100 text-teal-800 hover:bg-teal-200 dark:border-teal-700 dark:bg-teal-900/40 dark:text-teal-300 dark:hover:bg-teal-900/60',
  orange:
    'border-orange-300 bg-orange-100 text-orange-800 hover:bg-orange-200 dark:border-orange-700 dark:bg-orange-900/40 dark:text-orange-300 dark:hover:bg-orange-900/60',
  zinc: 'border-zinc-300 bg-zinc-100 text-zinc-800 hover:bg-zinc-200 dark:border-zinc-600 dark:bg-zinc-800 dark:text-zinc-200 dark:hover:bg-zinc-700',
}

/** Neutral (dashed) style for a pill whose part has no content yet. */
export const EMPTY_PILL_CLASSES =
  'border-dashed border-zinc-300 bg-transparent text-zinc-500 hover:border-zinc-400 hover:text-zinc-700 dark:border-zinc-600 dark:text-zinc-400 dark:hover:border-zinc-500 dark:hover:text-zinc-200'
