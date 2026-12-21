/**
 * @jest-environment node
 *
 * Pure-logic unit tests for the legal-heading numbering helpers
 * (`extractHeadingsFromMarkdown`, `getNextPrefix`). No React/Milkdown
 * dependencies — these run headlessly against the real platform module
 * via the `@/` resolution layered into the platform tree.
 *
 * Targets src/lib/utils/legalHeadingUtils.ts
 * (Issue #33 coverage backfill).
 */
import {
  LEGAL_LEVELS,
  extractHeadingsFromMarkdown,
  getNextPrefix,
} from '@/lib/utils/legalHeadingUtils'

describe('LEGAL_LEVELS catalog', () => {
  it('declares six levels with ascending markdown levels and formatters', () => {
    expect(LEGAL_LEVELS).toHaveLength(6)
    expect(LEGAL_LEVELS.map((l) => l.level)).toEqual([1, 2, 3, 4, 5, 6])
    // Each level's formatter wraps the sequence value in its punctuation.
    expect(LEGAL_LEVELS[0].format('A')).toBe('A.')
    expect(LEGAL_LEVELS[1].format('II')).toBe('II.')
    expect(LEGAL_LEVELS[3].format('a')).toBe('a)')
    expect(LEGAL_LEVELS[5].format('1')).toBe('(1)')
  })
})

describe('extractHeadingsFromMarkdown', () => {
  it('returns an empty array when there are no markdown headings', () => {
    expect(
      extractHeadingsFromMarkdown('just a paragraph\nand another'),
    ).toEqual([])
  })

  it('extracts the prefix, stripped text, level and 0-based line index', () => {
    const md = ['intro line', '# A. Anspruch entstanden', 'body'].join('\n')
    const headings = extractHeadingsFromMarkdown(md)
    expect(headings).toHaveLength(1)
    expect(headings[0]).toEqual({
      level: 1,
      prefix: 'A.',
      text: 'Anspruch entstanden',
      line: 1,
    })
  })

  it('classifies all six legal levels from their distinct prefix shapes', () => {
    const md = [
      '# A. Erstens', // level 1 (capital letter + dot)
      '## II. Zweitens', // level 2 (roman numeral + dot)
      '### 3. Drittens', // level 3 (arabic + dot)
      '#### a) Viertens', // level 4 (single lower + paren)
      '##### aa) Fünftens', // level 5 (double lower + paren)
      '###### (1) Sechstens', // level 6 (parenthesised number)
    ].join('\n')
    const headings = extractHeadingsFromMarkdown(md)
    expect(headings.map((h) => h.level)).toEqual([1, 2, 3, 4, 5, 6])
    expect(headings.map((h) => h.prefix)).toEqual([
      'A.',
      'II.',
      '3.',
      'a)',
      'aa)',
      '(1)',
    ])
  })

  it('ignores markdown headings whose text carries no legal prefix', () => {
    const md = '# Plain heading without a prefix\n## 1. Numbered'
    const headings = extractHeadingsFromMarkdown(md)
    // Only the prefixed one survives.
    expect(headings).toHaveLength(1)
    expect(headings[0].prefix).toBe('1.')
  })
})

describe('getNextPrefix', () => {
  it('returns an empty string for an unknown level', () => {
    expect(getNextPrefix(99, '# A. Foo', 10)).toBe('')
  })

  it('starts a fresh level-1 document at "A."', () => {
    expect(getNextPrefix(1, '', 0)).toBe('A.')
  })

  it('counts only level-1 headings BEFORE the insertion line for level 1', () => {
    const md = ['# A. First', '# B. Second'].join('\n')
    // Inserting at the very top (line 0) sees zero preceding level-1 headings.
    expect(getNextPrefix(1, md, 0)).toBe('A.')
    // Inserting after both (line 5) sees two -> the third letter is "C".
    expect(getNextPrefix(1, md, 5)).toBe('C.')
  })

  it('seeds a sub-level at the sequence start under a fresh parent', () => {
    const md = ['# A. Parent', '## I. existing child'].join('\n')
    // Asking for the next level-2 prefix at a point with no level-2 sibling
    // yet between the parent and the cursor -> "I.".
    expect(getNextPrefix(2, '# A. Parent', 5)).toBe('I.')
    // With one existing sibling before the cursor -> "II.".
    expect(getNextPrefix(2, md, 5)).toBe('II.')
  })

  it('resets sub-level numbering under a NEW parent (issue #1082)', () => {
    const md = [
      '# A. First parent', // line 0
      '## I. child of A', // line 1
      '## II. child of A', // line 2
      '# B. Second parent', // line 3
    ].join('\n')
    // Inserting a level-2 heading just after the SECOND parent (line 4):
    // the nearest parent is B (line 3); no level-2 siblings sit between B and
    // the cursor, so numbering restarts at "I." rather than continuing "III.".
    expect(getNextPrefix(2, md, 4)).toBe('I.')
  })

  it('does not count siblings separated by an intervening parent-level heading', () => {
    const md = [
      '# A. parent A', // 0
      '## I. under A', // 1
      '# B. parent B', // 2
      '## I. under B', // 3
    ].join('\n')
    // From a cursor after the last line, nearest parent is B (line 2). The
    // "I. under A" sibling is excluded because parent B intervenes, so the
    // count under B is 1 -> next is "II.".
    expect(getNextPrefix(2, md, 5)).toBe('II.')
  })

  it('numbers the arabic and doubled-letter levels under their parents', () => {
    const md = [
      '# A. Zulaessigkeit', // 0
      '## I. Zustaendigkeit', // 1
      '### 1. sachlich', // 2
      '### 2. oertlich', // 3
      '#### a) Wohnsitz', // 4
      '##### aa) Begriff', // 5
      '##### bb) Ausnahmen', // 6
    ].join('\n')
    // Level 3 continues "1., 2." under "I." with "3.".
    expect(getNextPrefix(3, md, 4)).toBe('3.')
    // Level 5 continues "aa), bb)" under "a)" with "cc)".
    expect(getNextPrefix(5, md, 7)).toBe('cc)')
    // Directly under the "a)" heading, before its children, it starts at "aa)".
    expect(getNextPrefix(5, md, 5)).toBe('aa)')
    // A fresh level 3 under a new level-2 parent restarts at "1.".
    expect(getNextPrefix(3, `${md}\n## II. Frist`, 8)).toBe('1.')
  })

  it('clamps to the last sequence value when the index overflows', () => {
    // Build a level-1 document using every valid level-1 letter as its own
    // heading. Counting all of them as preceding siblings overshoots the
    // sequence, so the next prefix clamps to the final letter "Z.".
    const seq = LEGAL_LEVELS[0].sequence
    const md = seq.map((letter) => `# ${letter}. heading`).join('\n')
    const last = seq[seq.length - 1]
    // Cursor far past the end sees all `seq.length` siblings -> index overflows.
    expect(getNextPrefix(1, md, 10000)).toBe(`${last}.`)
  })
})
