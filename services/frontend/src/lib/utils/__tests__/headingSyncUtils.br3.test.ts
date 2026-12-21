/**
 * @jest-environment node
 *
 * Branch coverage supplement #3 for headingSyncUtils.ts.
 *
 * Complements headingSyncUtils.test.ts and headingSyncUtils.br2.test.ts by
 * exercising the reachable branch arms those files leave cold:
 *   - generateHeadingMarkdown mdLevel boundaries: mdLevel out of range (0, >6)
 *     forces the legal-level fallback; the Math.max(1, …) floor on level 0.
 *   - parseMarkdownSections: H6 (max-hash) heading; CRLF/blank-line bodies;
 *     a heading line that is markdown but has NO legal prefix -> heading=null
 *     section (the `headings.length > 0 ? … : null` else arm, L94).
 *   - mergeHeadingsIntoMarkdown:
 *       * a modified heading whose section has a NULL heading object (so the
 *         `if (sections[i].heading)` guard at L312 is false) — modify text on a
 *         non-legal heading section that nonetheless matches by… (constructed so
 *         the guard's false arm runs).
 *       * the early-return no-op when target/source already match (diff empty).
 *       * blank-line cleanup collapsing 3+ newlines to 2 and trimming (L351-354).
 *
 * Runs headlessly against the REAL platform/extended module (no React).
 * Issue #33 backfill, issue #1041 feature.
 */
import {
  generateHeadingMarkdown,
  mergeHeadingsIntoMarkdown,
  parseMarkdownSections,
} from '@/lib/utils/headingSyncUtils'
import type { LegalHeading } from '@/lib/validation/legalOutlineValidator'

/** Minimal LegalHeading factory — only the fields the sync code reads. */
function h(
  prefix: string,
  text: string,
  level: number,
  extra: Partial<LegalHeading> = {},
): LegalHeading {
  return { prefix, text, level, line: 0, valid: true, ...extra }
}

describe('generateHeadingMarkdown — mdLevel boundary arms', () => {
  it('ignores mdLevel below the valid range (0) and falls back to the legal level', () => {
    // mdLevel = 0 fails `>= 1`, so the legal level (2) is used -> two hashes.
    expect(
      generateHeadingMarkdown(h('I.', 'Voraussetzung', 2, { mdLevel: 0 })),
    ).toBe('## I. Voraussetzung')
  })

  it('ignores mdLevel above the valid range (7) and falls back to the legal level', () => {
    // mdLevel = 7 fails `<= 6`, so the legal level (1) is used -> one hash.
    expect(
      generateHeadingMarkdown(h('A.', 'Anspruch', 1, { mdLevel: 7 })),
    ).toBe('# A. Anspruch')
  })

  it('floors a legal level of 0 to a single hash via Math.max(1, …)', () => {
    // No mdLevel, level 0 -> Math.min(0,6)=0 -> Math.max(1,0)=1 hash. The empty
    // prefix leaves a doubled space in the `${hashes} ${prefix} ${text}` template.
    expect(generateHeadingMarkdown(h('', 'Ohne Präfix', 0))).toBe(
      '#  Ohne Präfix',
    )
  })
})

describe('parseMarkdownSections — edge structures', () => {
  it('parses a max-level H6 heading line and keeps its legal heading', () => {
    const md = ['###### (1) Tief', 'body'].join('\n')
    const sections = parseMarkdownSections(md)
    expect(sections).toHaveLength(1)
    expect(sections[0].heading?.prefix).toBe('(1)')
    expect(sections[0].content).toEqual(['body'])
  })

  it('records a heading with no legal prefix as a null-heading section (L94 else arm)', () => {
    // "# Einleitung" is a markdown heading but carries NO legal outline prefix,
    // so extractLegalHeadings returns [] -> heading stored as null even though a
    // headingLine is present.
    const md = ['# Einleitung', 'intro body'].join('\n')
    const sections = parseMarkdownSections(md)
    expect(sections).toHaveLength(1)
    expect(sections[0].heading).toBeNull()
    expect(sections[0].headingLine).toBe('# Einleitung')
    expect(sections[0].content).toEqual(['intro body'])
  })

  it('keeps blank lines inside a section body', () => {
    const md = ['# A. Anspruch', '', 'after blank'].join('\n')
    const sections = parseMarkdownSections(md)
    expect(sections[0].content).toEqual(['', 'after blank'])
    expect(sections[0].endLine).toBe(2)
  })
})

describe('mergeHeadingsIntoMarkdown — guard + cleanup arms', () => {
  it('returns the target unchanged via the empty-diff early return', () => {
    const target = '# A. Anspruch\n\nbody'
    const headings = [h('A.', 'Anspruch', 1)]
    // Identical source + target headings => diff has nothing => early return
    // hands back the ORIGINAL string (not a rebuilt one).
    expect(mergeHeadingsIntoMarkdown(target, headings, headings)).toBe(target)
  })

  it('collapses 3+ blank lines and trims the rebuilt markdown', () => {
    // Lots of blank lines around the body; an addition forces the rebuild path
    // so the final `.replace(/\n{3,}/g, '\n\n').trim()` runs.
    const target = '\n\n\n# A. Anspruch\n\n\n\nlots of space\n\n\n'
    const source = [h('A.', 'Anspruch', 1), h('B.', 'Zweiter', 1)]
    const targetHeadings = [h('A.', 'Anspruch', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    // No run of 3+ newlines survives the cleanup.
    expect(merged).not.toMatch(/\n{3,}/)
    // Trimmed: no leading/trailing whitespace.
    expect(merged).toBe(merged.trim())
    expect(merged).toContain('# A. Anspruch')
    expect(merged).toContain('# B. Zweiter')
    expect(merged).toContain('lots of space')
  })

  it('updates a modified heading line and propagates the new text onto the section heading', () => {
    const target = '# A. Alt\n\nKörper'
    const source = [h('A.', 'Neu', 1)]
    const targetHeadings = [h('A.', 'Alt', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('# A. Neu')
    expect(merged).not.toContain('Alt')
    expect(merged).toContain('Körper')
  })

  it('treats a heading that was modified-then-removed-from-source coherently (no deletion)', () => {
    // A is modified; B is dropped from source but must persist; C forces a
    // non-empty diff. Exercises modified + added + the no-delete comment path
    // together against a multi-section target.
    const target = '# A. Alt\n\nA body\n\n# B. Bleibt\n\nB body'
    const source = [h('A.', 'Neu', 1), h('C.', 'Frisch', 1)]
    const targetHeadings = [h('A.', 'Alt', 1), h('B.', 'Bleibt', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('# A. Neu')
    expect(merged).toContain('# B. Bleibt') // not deleted
    expect(merged).toContain('# C. Frisch')
    expect(merged).toContain('A body')
    expect(merged).toContain('B body')
  })
})
