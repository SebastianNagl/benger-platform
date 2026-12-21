/**
 * The structured exam form's state and how it maps onto an exam task's data
 * (core 2.132). The parts are defined in ./examParts; a host's extra parts
 * take part in every function here through `extraParts`.
 */

import {
  EXAM_TASK_DATA_KEYS,
  EXAM_TEXT_PARTS,
  type ExamExtraPart,
  type ExamFormState,
  type ExamTextPartKey,
  isTextPartKey,
} from './examParts'

export type { ExamFormState } from './examParts'

type Extra = readonly ExamExtraPart<any>[]

export const EMPTY_EXAM_FORM: ExamFormState = {
  title: '',
  texts: {},
  parts: {},
  enabledOptional: [],
}

const filled = (text: string | undefined) => (text ?? '').trim().length > 0

/** The required parts hold text (and, unless `requireTitle` is off, the
 *  exam has a title). */
export function isExamFormValid(
  state: ExamFormState,
  { requireTitle = true }: { requireTitle?: boolean } = {},
): boolean {
  return (
    (!requireTitle || state.title.trim().length > 0) &&
    EXAM_TEXT_PARTS.filter((p) => p.required).every((p) =>
      filled(state.texts[p.key]),
    )
  )
}

/** Whether the part currently holds content (drives the pill's look). */
export function partHasContent(
  state: ExamFormState,
  key: string,
  extraParts: Extra = [],
): boolean {
  if (isTextPartKey(key)) return filled(state.texts[key])
  const extra = extraParts.find((p) => p.def.key === key)
  return extra ? extra.hasContent(state.parts[key]) : false
}

/**
 * Form → the exam task's data. Required text parts are always written,
 * blank optional ones are left out; extra parts write their own keys.
 */
export function examFormToTaskData(
  state: ExamFormState,
  extraParts: Extra = [],
): Record<string, string> {
  const data: Record<string, string> = {}
  for (const part of EXAM_TEXT_PARTS) {
    const text = state.texts[part.key] ?? ''
    if (part.required || filled(text)) {
      data[EXAM_TASK_DATA_KEYS[part.key]] = text
    }
  }
  for (const extra of extraParts) {
    Object.assign(data, extra.toTaskData?.(state.parts[extra.def.key]) ?? {})
  }
  return data
}

/**
 * Existing task data + form → new task data. Keys that are not exam parts
 * stay; every exam key the form left blank is removed, so clearing a part
 * deletes it from the task.
 */
export function mergeExamFormIntoTaskData(
  existing: Record<string, unknown> | null | undefined,
  state: ExamFormState,
  extraParts: Extra = [],
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...(existing ?? {}) }
  for (const key of Object.values(EXAM_TASK_DATA_KEYS)) delete next[key]
  for (const extra of extraParts) {
    for (const key of extra.taskDataKeys ?? []) delete next[key]
  }
  return { ...next, ...examFormToTaskData(state, extraParts) }
}

/**
 * The form of an exam task's data (the inverse of examFormToTaskData).
 * `title` comes from the caller; `parts` seeds extra parts that are not
 * task data (a grading sheet kept elsewhere). An optional part with
 * content starts as an added pill.
 */
export function taskDataToExamForm(
  data: Record<string, unknown> | null | undefined,
  opts: { title?: string; parts?: Record<string, unknown> } = {},
  extraParts: Extra = [],
): ExamFormState {
  const texts: ExamFormState['texts'] = {}
  const enabledOptional: string[] = []
  for (const part of EXAM_TEXT_PARTS) {
    const raw = data?.[EXAM_TASK_DATA_KEYS[part.key]]
    if (typeof raw === 'string' && raw.trim()) {
      texts[part.key as ExamTextPartKey] = raw
      if (!part.required) enabledOptional.push(part.key)
    }
  }
  const parts: Record<string, unknown> = { ...(opts.parts ?? {}) }
  for (const extra of extraParts) {
    const key = extra.def.key
    if (parts[key] === undefined && data && extra.fromTaskData) {
      const value = extra.fromTaskData(data)
      if (value !== undefined) parts[key] = value
    }
    if (!extra.def.required && extra.hasContent(parts[key])) {
      enabledOptional.push(key)
    }
  }
  return { title: opts.title ?? '', texts, parts, enabledOptional }
}
