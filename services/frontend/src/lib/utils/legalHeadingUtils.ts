/**
 * Legal Heading Numbering Utilities
 *
 * Pure utility functions for German legal document outline numbering (alphanumerische Gliederung).
 * Extracted for testability without React/Milkdown dependencies.
 *
 * Issue #1082: Fixed position-aware numbering and proper reset of sub-levels under new parents.
 */

/**
 * Legal outline level definitions with their patterns and sequences
 * Based on German alphanumeric outline system (alphanumerische Gliederung)
 */
export const LEGAL_LEVELS = [
  {
    level: 1,
    mdLevel: 1,
    prefix: 'A.',
    sequence: 'ABCDEFGHJKLMNOPQRSTUWYZ'.split(''),
    format: (n: string) => `${n}.`,
  },
  {
    level: 2,
    mdLevel: 2,
    prefix: 'I.',
    sequence: ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII', 'IX', 'X'],
    format: (n: string) => `${n}.`,
  },
  {
    level: 3,
    mdLevel: 3,
    prefix: '1.',
    sequence: Array.from({ length: 99 }, (_, i) => String(i + 1)),
    format: (n: string) => `${n}.`,
  },
  {
    level: 4,
    mdLevel: 4,
    prefix: 'a)',
    sequence: 'abcdefghijklmnopqrstuvwxyz'.split(''),
    format: (n: string) => `${n})`,
  },
  {
    level: 5,
    mdLevel: 5,
    prefix: 'aa)',
    sequence: 'abcdefghijklmnopqrstuvwxyz'.split('').map((c) => c + c),
    format: (n: string) => `${n})`,
  },
  {
    level: 6,
    mdLevel: 6,
    prefix: '(1)',
    sequence: Array.from({ length: 99 }, (_, i) => String(i + 1)),
    format: (n: string) => `(${n})`,
  },
] as const

export type LegalLevel = (typeof LEGAL_LEVELS)[number]

export interface ExtractedHeading {
  level: number
  prefix: string
  text: string
  line: number
}

/**
 * Extract all headings from markdown content with their prefixes
 */
export function extractHeadingsFromMarkdown(
  markdown: string,
): ExtractedHeading[] {
  const lines = markdown.split('\n')
  const headings: ExtractedHeading[] = []

  const prefixPattern =
    /^([ABCDEFGHJKLMNOPQRSTUWYZ]\.|[IVXLCDM]+\.|[0-9]+\.|[a-z]\)|[a-z]{2}\)|\(\d+\))\s*/

  lines.forEach((line, index) => {
    const headingMatch = line.match(/^(#{1,6})\s+(.+)$/)
    if (headingMatch) {
      const content = headingMatch[2]
      const prefixMatch = content.match(prefixPattern)

      if (prefixMatch) {
        const prefix = prefixMatch[1]
        const text = content.slice(prefixMatch[0].length)
        const legalLevel = LEGAL_LEVELS.find((l) => {
          if (prefix.match(/^[ABCDEFGHJKLMNOPQRSTUWYZ]\.$/))
            return l.level === 1
          if (prefix.match(/^[IVXLCDM]+\.$/)) return l.level === 2
          if (prefix.match(/^[0-9]+\.$/)) return l.level === 3
          if (prefix.match(/^[a-z]\)$/) && !prefix.match(/^[a-z]{2}\)$/))
            return l.level === 4
          if (prefix.match(/^[a-z]{2}\)$/)) return l.level === 5
          if (prefix.match(/^\(\d+\)$/)) return l.level === 6
          return false
        })

        headings.push({
          level: legalLevel?.level || 0,
          prefix,
          text,
          line: index,
        })
      }
    }
  })

  return headings
}

/**
 * Get the next available prefix for a given legal level based on existing headings.
 * Position-aware: considers where the new heading will be inserted in the document.
 *
 * Issue #1082: Fixed to be position-aware for all levels and reset sub-levels under new parents.
 */
export function getNextPrefix(
  level: number,
  markdown: string,
  currentLine: number,
): string {
  const levelDef = LEGAL_LEVELS.find((l) => l.level === level)
  if (!levelDef) return ''

  const headings = extractHeadingsFromMarkdown(markdown)

  if (level === 1) {
    // For level 1: Count only level 1 headings that appear BEFORE the insertion position
    // This ensures inserting at the top gets "A." even if other headings exist below
    const headingsBeforeInsertion = headings.filter(
      (h) => h.level === 1 && h.line < currentLine,
    )
    const nextIndex = headingsBeforeInsertion.length
    const nextValue =
      levelDef.sequence[nextIndex] ||
      levelDef.sequence[levelDef.sequence.length - 1]
    return levelDef.format(nextValue)
  }

  // For levels 2-6: Find the nearest parent heading (lower level) BEFORE the insertion position
  const parentHeading = [...headings]
    .filter((h) => h.level < level && h.line < currentLine)
    .sort((a, b) => b.line - a.line)[0]

  // Count siblings at this level under the same parent, before the insertion position
  let siblingCount = 0
  if (parentHeading) {
    // Count headings at our level that are:
    // 1. After the parent heading
    // 2. Before the insertion position
    // 3. Not separated by another parent-level or higher heading
    const siblingsBeforeInsertion = headings.filter((h) => {
      if (h.level !== level) return false
      if (h.line <= parentHeading.line) return false
      if (h.line >= currentLine) return false

      // Check if there's another parent-level (or higher) heading between this sibling and our parent
      const interveningParent = headings.find(
        (p) =>
          p.level <= parentHeading.level &&
          p.line > parentHeading.line &&
          p.line < h.line,
      )
      return !interveningParent
    })
    siblingCount = siblingsBeforeInsertion.length
  }
  // If no parent found, start at the beginning of the sequence (index 0)

  const nextIndex = siblingCount
  const nextValue =
    levelDef.sequence[nextIndex] ||
    levelDef.sequence[levelDef.sequence.length - 1]

  return levelDef.format(nextValue)
}
