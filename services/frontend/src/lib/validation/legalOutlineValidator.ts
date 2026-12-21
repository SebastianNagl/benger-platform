/**
 * Legal Outline Validator
 *
 * Validates German legal outline heading formats used in Gutachten (legal opinions).
 * Supports the standard hierarchical numbering system used in German legal practice.
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

import { translate } from '@/lib/utils/translate'

export interface LegalHeading {
  level: number
  prefix: string
  text: string
  line: number
  valid: boolean
  error?: string
  /** Markdown heading level (1-6, number of # symbols). Used to preserve formatting during sync. */
  mdLevel?: number
}

export interface ValidationResult {
  valid: boolean
  errors: string[]
  headings: LegalHeading[]
}

/**
 * German legal outline level patterns in hierarchical order.
 * Each level has a regex pattern and description.
 *
 * Levels:
 * 1. A. - Capital letters (excluding Roman numeral letters)
 * 2. I. - Roman numerals
 * 3. 1. - Arabic numerals
 * 4. a) - Lowercase letters
 * 5. aa) - Double lowercase letters
 * 6. (1) - Numbers in parentheses
 */
export const LEGAL_OUTLINE_LEVELS = [
  {
    level: 1,
    pattern: /^[ABEFGHJKNOPQRSTUWYZ]\.$/,
    description: 'A.',
    example: 'A.',
  },
  { level: 2, pattern: /^[IVXLCDM]+\.$/, description: 'I.', example: 'I.' },
  { level: 3, pattern: /^\d+\.$/, description: '1.', example: '1.' },
  { level: 4, pattern: /^[a-z]\)$/, description: 'a)', example: 'a)' },
  { level: 5, pattern: /^[a-z]{2}\)$/, description: 'aa)', example: 'aa)' },
  { level: 6, pattern: /^\(\d+\)$/, description: '(1)', example: '(1)' },
] as const

/**
 * Pattern to extract the prefix from a heading line.
 * Note: Level 1 excludes Roman numeral letters (I, V, X, L, C, D, M) to avoid ambiguity.
 */
const PREFIX_PATTERN =
  /^([ABEFGHJKNOPQRSTUWYZ]\.|[IVXLCDM]+\.|[0-9]+\.|[a-z]\)|[a-z]{2}\)|\(\d+\))\s+/

/**
 * Determines the outline level for a given prefix.
 * Returns -1 if the prefix is not valid.
 */
export function getOutlineLevel(prefix: string): number {
  const trimmed = prefix.trim()
  for (const level of LEGAL_OUTLINE_LEVELS) {
    if (level.pattern.test(trimmed)) {
      return level.level
    }
  }
  return -1
}

/**
 * Extracts the prefix from a heading line.
 * Returns null if no valid prefix is found.
 */
export function extractPrefix(line: string): string | null {
  const match = line.trim().match(PREFIX_PATTERN)
  return match ? match[1] : null
}

/**
 * Extracts all headings from markdown content.
 * Returns an array of LegalHeading objects with validation status.
 */
export function extractHeadings(markdown: string): LegalHeading[] {
  const lines = markdown.split('\n')
  const headings: LegalHeading[] = []

  lines.forEach((line, index) => {
    // Match markdown headings (# to ######)
    const headingMatch = line.match(/^(#{1,6})\s+(.+)$/)
    if (headingMatch) {
      const headingText = headingMatch[2].trim()
      const prefix = extractPrefix(headingText)

      const mdLevel = headingMatch[1].length // Number of # symbols

      if (prefix) {
        const level = getOutlineLevel(prefix)
        headings.push({
          level,
          prefix,
          text: headingText.replace(PREFIX_PATTERN, '').trim(),
          line: index + 1,
          valid: level !== -1,
          error:
            level === -1
              ? `Invalid prefix "${prefix}" at line ${index + 1}`
              : undefined,
          mdLevel,
        })
      } else {
        // Heading without legal outline prefix - still valid as a regular heading
        headings.push({
          level: 0,
          prefix: '',
          text: headingText,
          line: index + 1,
          valid: true, // Non-outline headings are allowed
          mdLevel,
        })
      }
    }
  })

  return headings
}

/**
 * Extracts only headings with valid legal outline prefixes.
 */
export function extractLegalHeadings(markdown: string): LegalHeading[] {
  return extractHeadings(markdown).filter((h) => h.prefix && h.valid)
}

/**
 * Validates the hierarchical structure of legal headings.
 * Ensures proper nesting (e.g., A before I., I. before 1.).
 */
export function validateHierarchy(headings: LegalHeading[]): string[] {
  const errors: string[] = []
  const seenLevels = new Set<number>()

  for (let i = 0; i < headings.length; i++) {
    const heading = headings[i]

    if (!heading.valid || heading.level === 0) {
      continue
    }

    // Check if parent level exists (except for level 1)
    if (heading.level > 1) {
      let hasValidParent = false
      for (
        let parentLevel = heading.level - 1;
        parentLevel >= 1;
        parentLevel--
      ) {
        if (seenLevels.has(parentLevel)) {
          hasValidParent = true
          break
        }
      }

      if (!hasValidParent && seenLevels.size > 0) {
        const expectedLevels = LEGAL_OUTLINE_LEVELS.filter(
          (l) => l.level < heading.level,
        )
          .map((l) => l.description)
          .join(', ')
        errors.push(
          `Line ${heading.line}: "${heading.prefix}" requires a parent level (${expectedLevels})`,
        )
      }
    }

    seenLevels.add(heading.level)
  }

  return errors
}

/**
 * Validates markdown content for proper German legal outline format.
 * Checks both individual headings and hierarchical structure.
 */
export function validateLegalOutline(markdown: string): ValidationResult {
  const headings = extractHeadings(markdown)
  const legalHeadings = headings.filter((h) => h.prefix)
  const errors: string[] = []

  // Collect validation errors from headings
  for (const heading of legalHeadings) {
    if (!heading.valid && heading.error) {
      errors.push(heading.error)
    }
  }

  // Validate hierarchical structure
  const hierarchyErrors = validateHierarchy(legalHeadings)
  errors.push(...hierarchyErrors)

  return {
    valid: errors.length === 0,
    errors,
    headings,
  }
}

/**
 * Gets a human-readable description of all valid outline levels.
 * Useful for displaying help text to users.
 */
export function getOutlineLevelDescriptions(): string[] {
  return LEGAL_OUTLINE_LEVELS.map(
    (level) =>
      `Level ${level.level}: ${level.description} (e.g., ${level.example})`,
  )
}

type TranslateFn = (key: string, vars?: Record<string, unknown>) => string

const INVALID_PREFIX = /^Invalid prefix "(.*)" at line (\d+)$/
const MISSING_PARENT = /^Line (\d+): "(.*)" requires a parent level \((.*)\)$/

/**
 * Formats a validator error for display in the UI. The validator emits stable
 * English messages; the two known shapes map to catalog keys, anything else
 * is shown as is.
 */
export function formatValidationError(
  error: string,
  t: TranslateFn = translate,
): string {
  const invalid = error.match(INVALID_PREFIX)
  if (invalid) {
    return t('annotation.legalOutline.invalidPrefix', {
      prefix: invalid[1],
      line: invalid[2],
    })
  }
  const missing = error.match(MISSING_PARENT)
  if (missing) {
    return t('annotation.legalOutline.missingParent', {
      line: missing[1],
      prefix: missing[2],
      expected: missing[3],
    })
  }
  return error
}
