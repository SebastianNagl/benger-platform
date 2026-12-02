/**
 * Which grading sheet (Bewertungsbogen) a result was graded on, as the
 * statistics endpoint and the report snapshot name it.
 *
 * A sheet is identified by its generator: the model id that wrote it, or
 * `source:<source>` for a sheet a person wrote or uploaded. A generator the
 * reader may not see (a private model in a published report) arrives as
 * `private:<hash>` without a label. Two results rest on different sheets when
 * their sheet keys differ; the server computes that flag, the viewer only
 * names the sheets.
 */

/** One sheet kind a group of results rests on. */
export interface SheetRef {
  /** Generator model id, `source:<source>` or `private:<hash>`. */
  key: string
  generator_model_id?: string | null
  source?: string | null
  /** The generator's catalog name; null without one. */
  label?: string | null
  /** Results that rest on this sheet. */
  n: number
}

type Translate = (
  key: string,
  params?: Record<string, string | number>,
) => string

const SOURCE_KEYS: Record<string, string> = {
  llm: 'gradingSheet.sourceLlm',
  llm_edited: 'gradingSheet.sourceLlmEdited',
  human: 'gradingSheet.sourceHuman',
}

/** The name of one sheet: its generator, else where it came from. */
export function sheetName(ref: SheetRef, t: Translate): string {
  if (ref.key.startsWith('private:')) {
    // The name is hidden, but two private generators must stay apart: a short
    // tag of the stand-in key tells them apart without naming either.
    return `${t('gradingSheet.private')} (${ref.key.slice('private:'.length, 'private:'.length + 4)})`
  }
  if (ref.label) return ref.label
  if (ref.source) {
    return t(SOURCE_KEYS[ref.source] ?? 'gradingSheet.sourceUnknown')
  }
  return ref.generator_model_id ?? ref.key
}

/** The names of all sheets a group rests on, e.g. "GPT-6 Luna, Qwen 4". */
export function sheetNames(
  refs: readonly SheetRef[] | null | undefined,
  t: Translate,
): string {
  return (refs ?? []).map((ref) => sheetName(ref, t)).join(', ')
}
