/**
 * @jest-environment node
 *
 * Pure-logic unit tests for the Gliederung <-> Lösung heading-sync helpers.
 * These run headlessly against the REAL platform module (no React/Milkdown),
 * exercising diff, section parsing, markdown generation and the merge path.
 *
 * Targets src/lib/utils/headingSyncUtils.ts
 * (Issue #33 coverage backfill, issue #1041 feature).
 */
import {
  diffHeadings,
  generateHeadingMarkdown,
  generateMarkdownFromHeadings,
  hasBodyContent,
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

describe('diffHeadings', () => {
  it('classifies added, removed, modified and unchanged by prefix', () => {
    const oldHeadings = [
      h('A.', 'Anspruch', 1),
      h('I.', 'Voraussetzung', 2),
      h('1.', 'gone', 3),
    ]
    const newHeadings = [
      h('A.', 'Anspruch', 1), // unchanged (same text)
      h('I.', 'Geänderte Voraussetzung', 2), // modified (same prefix, new text)
      h('B.', 'Neuer Anspruch', 1), // added (no old prefix)
    ]
    const diff = diffHeadings(oldHeadings, newHeadings)

    expect(diff.unchanged.map((x) => x.prefix)).toEqual(['A.'])
    expect(diff.modified).toHaveLength(1)
    expect(diff.modified[0].old.text).toBe('Voraussetzung')
    expect(diff.modified[0].new.text).toBe('Geänderte Voraussetzung')
    expect(diff.added.map((x) => x.prefix)).toEqual(['B.'])
    expect(diff.removed.map((x) => x.prefix)).toEqual(['1.'])
  })

  it('produces empty buckets for identical arrays', () => {
    const arr = [h('A.', 'same', 1)]
    const diff = diffHeadings(arr, arr)
    expect(diff.added).toEqual([])
    expect(diff.removed).toEqual([])
    expect(diff.modified).toEqual([])
    expect(diff.unchanged.map((x) => x.prefix)).toEqual(['A.'])
  })
})

describe('parseMarkdownSections', () => {
  it('captures preamble content before the first heading as a null-heading section', () => {
    const md = ['preamble one', 'preamble two', '# A. Anspruch', 'body'].join(
      '\n',
    )
    const sections = parseMarkdownSections(md)
    expect(sections).toHaveLength(2)
    expect(sections[0].heading).toBeNull()
    expect(sections[0].content).toEqual(['preamble one', 'preamble two'])
    expect(sections[1].heading?.prefix).toBe('A.')
    expect(sections[1].content).toEqual(['body'])
  })

  it('splits multiple headings into sections with their trailing content', () => {
    const md = ['# A. First', 'a-body', '# B. Second', 'b-body'].join('\n')
    const sections = parseMarkdownSections(md)
    expect(sections.map((s) => s.heading?.prefix)).toEqual(['A.', 'B.'])
    expect(sections[0].content).toEqual(['a-body'])
    expect(sections[1].endLine).toBe(3) // last line index
  })

  it('returns a single null-heading section for headingless content', () => {
    const sections = parseMarkdownSections('just text\nmore text')
    expect(sections).toHaveLength(1)
    expect(sections[0].heading).toBeNull()
    expect(sections[0].content).toEqual(['just text', 'more text'])
  })

  it('takes a line as a heading only when the marker starts it', () => {
    const sections = parseMarkdownSections('Vorwort ## A. kein Titel\nweiter')
    expect(sections).toHaveLength(1)
    expect(sections[0].heading).toBeNull()
    expect(sections[0].headingLine).toBe('')
    expect(sections[0].content).toEqual(['Vorwort ## A. kein Titel', 'weiter'])
  })
})

describe('generateHeadingMarkdown', () => {
  it('honours a preserved markdown level when present and in range', () => {
    expect(
      generateHeadingMarkdown(h('1.', 'Tatbestand', 3, { mdLevel: 3 })),
    ).toBe('### 1. Tatbestand')
  })

  it('falls back to the legal level (capped at 6) when mdLevel is absent', () => {
    expect(generateHeadingMarkdown(h('A.', 'Anspruch', 1))).toBe(
      '# A. Anspruch',
    )
    // level beyond 6 is clamped to six hashes
    expect(generateHeadingMarkdown(h('(1)', 'tief', 9))).toBe('###### (1) tief')
  })
})

describe('mergeHeadingsIntoMarkdown', () => {
  it('returns the target unchanged when source and target headings already match', () => {
    const target = '# A. Anspruch\n\nbody text'
    const headings = [h('A.', 'Anspruch', 1)]
    expect(mergeHeadingsIntoMarkdown(target, headings, headings)).toBe(target)
  })

  it('inserts a heading added in the source while preserving existing content', () => {
    const target = '# A. Anspruch\n\nexisting work'
    const source = [h('A.', 'Anspruch', 1), h('B.', 'Zweiter Anspruch', 1)]
    const targetHeadings = [h('A.', 'Anspruch', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('# A. Anspruch')
    expect(merged).toContain('existing work') // user content kept
    expect(merged).toContain('# B. Zweiter Anspruch') // new heading appended after A
    // B is inserted AFTER A's section (source order)
    expect(merged.indexOf('# A.')).toBeLessThan(merged.indexOf('# B.'))
  })

  it('updates a modified heading text but keeps its section content', () => {
    const target = '# A. Old title\n\npreserved body'
    const source = [h('A.', 'New title', 1)]
    const targetHeadings = [h('A.', 'Old title', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('# A. New title')
    expect(merged).not.toContain('Old title')
    expect(merged).toContain('preserved body')
  })

  it('does NOT delete target headings that disappear from the source', () => {
    const target = '# A. Keep me\n\nbody\n\n# B. Also keep'
    // Source only has A — B was "removed" but must survive the merge, plus a
    // genuine addition C forces the change path (non-empty diff).
    const source = [h('A.', 'Keep me', 1), h('Z.', 'Brand new', 1)]
    const targetHeadings = [h('A.', 'Keep me', 1), h('B.', 'Also keep', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('# A. Keep me')
    expect(merged).toContain('# B. Also keep') // preserved despite source removal
    expect(merged).toContain('# Z. Brand new')
  })
})

describe('generateMarkdownFromHeadings', () => {
  it('joins generated heading markdown with blank-line separators', () => {
    const md = generateMarkdownFromHeadings([
      h('A.', 'Anspruch', 1),
      h('I.', 'Voraussetzung', 2),
    ])
    expect(md).toBe('# A. Anspruch\n\n## I. Voraussetzung')
  })

  it('produces an empty string for no headings', () => {
    expect(generateMarkdownFromHeadings([])).toBe('')
  })
})

describe('hasBodyContent', () => {
  it('is false for empty / whitespace-only / headings-only markdown', () => {
    expect(hasBodyContent('')).toBe(false)
    expect(hasBodyContent('   \n\n  ')).toBe(false)
    // A headings-only skeleton (the data-loss symptom) has no body.
    expect(
      hasBodyContent('# A. Diebstahl\n\n## I. Tatbestand\n\n### 1. Sache'),
    ).toBe(false)
  })

  it('ignores bare <br /> spacers (Milkdown emits these between blocks)', () => {
    expect(hasBodyContent('# A. Diebstahl\n\n<br />\n\n## I. Tatbestand')).toBe(
      false,
    )
  })

  it('is true once any prose line sits between the headings', () => {
    expect(
      hasBodyContent('# A. Diebstahl\n\nA hat die fremde Sache weggenommen.'),
    ).toBe(true)
    // Prose before any heading also counts.
    expect(hasBodyContent('Vorbemerkung.\n\n# A. Diebstahl')).toBe(true)
  })
})
