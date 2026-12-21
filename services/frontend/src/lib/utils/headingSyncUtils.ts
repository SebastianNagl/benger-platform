/**
 * Heading Sync Utilities
 *
 * Utilities for synchronizing legal headings between Gliederung and Lösung fields.
 * Supports bidirectional sync with content preservation.
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

import {
  extractLegalHeadings,
  LegalHeading,
} from '@/lib/validation/legalOutlineValidator'

export interface HeadingDiff {
  added: LegalHeading[]
  removed: LegalHeading[]
  modified: Array<{ old: LegalHeading; new: LegalHeading }>
  unchanged: LegalHeading[]
}

export interface MarkdownSection {
  heading: LegalHeading | null
  headingLine: string
  content: string[]
  startLine: number
  endLine: number
}

/**
 * Compare two heading arrays and return the differences.
 * Headings are matched by their prefix (A, I., 1., etc.).
 */
export function diffHeadings(
  oldHeadings: LegalHeading[],
  newHeadings: LegalHeading[],
): HeadingDiff {
  const diff: HeadingDiff = {
    added: [],
    removed: [],
    modified: [],
    unchanged: [],
  }

  const oldByPrefix = new Map(oldHeadings.map((h) => [h.prefix, h]))
  const newByPrefix = new Map(newHeadings.map((h) => [h.prefix, h]))

  // Find added and modified headings
  for (const newHeading of newHeadings) {
    const oldHeading = oldByPrefix.get(newHeading.prefix)
    if (!oldHeading) {
      diff.added.push(newHeading)
    } else if (oldHeading.text !== newHeading.text) {
      diff.modified.push({ old: oldHeading, new: newHeading })
    } else {
      diff.unchanged.push(newHeading)
    }
  }

  // Find removed headings
  for (const oldHeading of oldHeadings) {
    if (!newByPrefix.has(oldHeading.prefix)) {
      diff.removed.push(oldHeading)
    }
  }

  return diff
}

/**
 * Parse markdown into sections, each containing a heading and its content.
 */
export function parseMarkdownSections(markdown: string): MarkdownSection[] {
  const lines = markdown.split('\n')
  const sections: MarkdownSection[] = []
  let currentSection: MarkdownSection | null = null

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const headingMatch = line.match(/^(#{1,6})\s+(.+)$/)

    if (headingMatch) {
      // Save previous section if exists
      if (currentSection) {
        currentSection.endLine = i - 1
        sections.push(currentSection)
      }

      // Extract heading info
      const headingText = headingMatch[2].trim()
      const headings = extractLegalHeadings(line)
      const heading = headings.length > 0 ? headings[0] : null

      currentSection = {
        heading,
        headingLine: line,
        content: [],
        startLine: i,
        endLine: i,
      }
    } else if (currentSection) {
      currentSection.content.push(line)
    } else {
      // Content before any heading - create a null heading section
      if (!currentSection) {
        currentSection = {
          heading: null,
          headingLine: '',
          content: [line],
          startLine: i,
          endLine: i,
        }
      }
    }
  }

  // Save last section
  if (currentSection) {
    currentSection.endLine = lines.length - 1
    sections.push(currentSection)
  }

  return sections
}

/**
 * Generate markdown for a legal heading.
 * Each legal level maps to a distinct markdown heading level (H1-H6).
 */
export function generateHeadingMarkdown(heading: LegalHeading): string {
  // Use preserved markdown level if available, otherwise use legal level directly
  // Legal levels 1-6 map directly to markdown heading levels 1-6
  let mdLevel: number
  if (heading.mdLevel && heading.mdLevel >= 1 && heading.mdLevel <= 6) {
    mdLevel = heading.mdLevel
  } else {
    // Direct mapping: legal level = markdown level
    mdLevel = Math.min(heading.level, 6)
  }
  const hashes = '#'.repeat(Math.max(1, mdLevel))
  return `${hashes} ${heading.prefix} ${heading.text}`
}

/**
 * Find the correct position to insert a heading based on its position in the source.
 * Uses the preceding heading in sourceHeadings to find where to insert in target.
 * Returns the index in the sections array where the heading should be inserted.
 */
function findInsertPositionBySourceOrder(
  sections: MarkdownSection[],
  heading: LegalHeading,
  sourceHeadings: LegalHeading[],
): number {
  // Find the position of this heading in source
  const sourceIndex = sourceHeadings.findIndex(
    (h) => h.prefix === heading.prefix,
  )
  if (sourceIndex === -1) {
    // Fallback to end if not found
    return sections.length
  }

  // Find the preceding heading in source that exists in target sections
  for (let i = sourceIndex - 1; i >= 0; i--) {
    const precedingPrefix = sourceHeadings[i].prefix
    const sectionIndex = sections.findIndex(
      (s) => s.heading?.prefix === precedingPrefix,
    )
    if (sectionIndex !== -1) {
      // Insert after this section
      return sectionIndex + 1
    }
  }

  // No preceding heading found - insert at the beginning (after any preamble)
  const firstHeadingIndex = sections.findIndex((s) => s.heading !== null)
  return firstHeadingIndex === -1 ? sections.length : firstHeadingIndex
}

/**
 * Merge headings from source into target markdown.
 * Preserves existing content under headings in the target.
 *
 * @param targetMarkdown - The markdown content to merge into
 * @param sourceHeadings - Headings from the source field
 * @param targetHeadings - Current headings in the target field
 * @returns Updated markdown with merged headings
 */
export function mergeHeadingsIntoMarkdown(
  targetMarkdown: string,
  sourceHeadings: LegalHeading[],
  targetHeadings: LegalHeading[],
): string {
  const diff = diffHeadings(targetHeadings, sourceHeadings)

  // If no changes, return as-is
  if (
    diff.added.length === 0 &&
    diff.removed.length === 0 &&
    diff.modified.length === 0
  ) {
    return targetMarkdown
  }

  const sections = parseMarkdownSections(targetMarkdown)

  // Handle modified headings (update text but keep content)
  for (const mod of diff.modified) {
    const sectionIndex = sections.findIndex(
      (s) => s.heading?.prefix === mod.old.prefix,
    )
    if (sectionIndex !== -1) {
      sections[sectionIndex].headingLine = generateHeadingMarkdown(mod.new)
      if (sections[sectionIndex].heading) {
        sections[sectionIndex].heading!.text = mod.new.text
      }
    }
  }

  // Handle added headings (insert at correct position based on source order)
  // Sort added headings by their position in sourceHeadings to insert in correct order
  const sortedAdded = [...diff.added].sort((a, b) => {
    const indexA = sourceHeadings.findIndex((h) => h.prefix === a.prefix)
    const indexB = sourceHeadings.findIndex((h) => h.prefix === b.prefix)
    return indexA - indexB
  })

  for (const added of sortedAdded) {
    const insertPos = findInsertPositionBySourceOrder(
      sections,
      added,
      sourceHeadings,
    )
    const newSection: MarkdownSection = {
      heading: added,
      headingLine: generateHeadingMarkdown(added),
      content: [''], // Empty content placeholder
      startLine: 0,
      endLine: 0,
    }
    sections.splice(insertPos, 0, newSection)
  }

  // Note: We don't remove headings from target when they're removed from source
  // This preserves user's work. If needed, this can be made configurable.

  // Rebuild markdown from sections
  const lines: string[] = []
  for (const section of sections) {
    if (section.headingLine) {
      lines.push(section.headingLine)
    }
    lines.push(...section.content)
  }

  // Clean up excessive blank lines
  return lines
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

/**
 * Create initial markdown content from a list of headings.
 * Useful for populating an empty Lösung field from Gliederung.
 */
export function generateMarkdownFromHeadings(headings: LegalHeading[]): string {
  return headings.map((h) => generateHeadingMarkdown(h)).join('\n\n')
}

/**
 * Determine whether a markdown string contains body prose, i.e. any non-blank
 * line that is not itself a heading (and not a bare `<br />` spacer).
 *
 * Used to protect a field that already holds written prose from being
 * regenerated into a headings-only skeleton during heading sync (the Klausur
 * data-loss bug, where navigating the linked Gliederung/Lösung editor replaced
 * a full Lösung with just its outline).
 */
export function hasBodyContent(markdown: string): boolean {
  if (!markdown) return false
  return markdown.split('\n').some((line) => {
    const trimmed = line.trim()
    if (trimmed === '' || trimmed === '<br />') return false
    return !/^#{1,6}\s/.test(trimmed)
  })
}
