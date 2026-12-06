import { AnnotationResult, buildAnnotationResult } from './dataBinding'
import { ParsedComponent } from './parser'

const VALUE_ENVELOPES: Record<string, string> = {
  TextArea: 'text',
  Choices: 'choices',
  Rating: 'rating',
  Likert: 'likert',
  Number: 'number',
}
const MARKDOWN_TYPES = ['Loesung', 'Gliederung', 'Notizen']

/** Snapshot live field values, including edits whose onAnnotation is pending. */
export function draftSnapshot(
  config: ParsedComponent,
  annotations: Map<string, AnnotationResult>,
  values: Map<string, unknown>,
): AnnotationResult[] {
  const results = new Map(annotations)
  const visit = (field: ParsedComponent) => {
    const name = field.props.name || field.name
    if (name && values.has(name)) {
      const raw = values.get(name)
      const previous = annotations.get(name)
      const known =
        field.type in VALUE_ENVELOPES || MARKDOWN_TYPES.includes(field.type)
      if (!known && previous) {
        field.children.forEach(visit)
        return
      }
      let value = raw
      // These are persisted value shapes, shared with the overlay editors.
      // Keep auxiliary metadata (for example outline headings) when present.
      if (MARKDOWN_TYPES.includes(field.type) && typeof raw === 'string') {
        value = {
          ...(previous?.value && typeof previous.value === 'object'
            ? previous.value
            : {}),
          markdown: raw,
        }
      } else if (['Rating', 'Likert', 'Number'].includes(field.type)) {
        value = { [field.type.toLowerCase()]: raw }
      }
      const result = buildAnnotationResult(
        name,
        field.type,
        value,
        field.props.toName || previous?.to_name || 'text',
      )
      // Initial/restored componentValues may already be annotation values.
      // Do not wrap another field's restored { choices } or { rating } again
      // when the writer saves the answer next to it.
      const envelope = VALUE_ENVELOPES[field.type]
      if (envelope && raw && typeof raw === 'object' && envelope in raw) {
        result.value = raw
      }
      results.set(name, {
        ...previous,
        ...result,
      })
    }
    field.children.forEach(visit)
  }
  visit(config)
  return [...results.values()]
}
