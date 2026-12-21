/**
 * Selection→offset math for Angabe span annotation.
 *
 * Extracted from AngabeModal's handleTextSelection so the modal and the
 * modern layout's Angabe panel compute IDENTICAL character offsets — the
 * offsets are persisted in annotations and must be stable across surfaces
 * (a span created in the panel must highlight the same characters in the
 * modal and vice versa).
 */

export interface SelectionOffsets {
  start: number
  end: number
  text: string
}

/**
 * Compute the character offsets of the current selection relative to the
 * rendered text container (the ReactMarkdown output), or null when the
 * selection is collapsed, empty, or outside the container.
 */
export function computeSelectionOffsets(
  container: HTMLElement,
  selection: Selection | null,
): SelectionOffsets | null {
  if (!selection || selection.isCollapsed) return null

  const range = selection.getRangeAt(0)
  if (!container.contains(range.commonAncestorContainer)) return null

  const selectedText = selection.toString()
  if (!selectedText.trim()) return null

  const preCaretRange = document.createRange()
  preCaretRange.selectNodeContents(container)
  preCaretRange.setEnd(range.startContainer, range.startOffset)
  const startOffset = preCaretRange.toString().length
  const endOffset = startOffset + selectedText.length

  return { start: startOffset, end: endOffset, text: selectedText }
}
