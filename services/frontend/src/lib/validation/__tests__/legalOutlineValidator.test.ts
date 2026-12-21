/**
 * Pure-logic tests for the German legal outline validator
 * (`lib/validation/legalOutlineValidator.ts`, issue #1041).
 *
 * Covers the level-detection patterns (getOutlineLevel),
 * prefix extraction, heading extraction (with + without prefixes, mdLevel
 * capture, invalid-prefix error path), hierarchy nesting validation
 * (missing-parent branch + the seenLevels.size==0 guard), the top-level
 * validateLegalOutline aggregation, the help-text generator, and the
 * formatValidationError catalog mapping.
 *
 * Targets src/lib/validation/legalOutlineValidator.ts
 * (Issue #33 backfill).
 */
import { strict as assert } from 'node:assert'

import {
  extractHeadings,
  extractLegalHeadings,
  extractPrefix,
  formatValidationError,
  getOutlineLevel,
  getOutlineLevelDescriptions,
  LEGAL_OUTLINE_LEVELS,
  validateHierarchy,
  validateLegalOutline,
} from '@/lib/validation/legalOutlineValidator'

describe('getOutlineLevel', () => {
  it('maps each canonical prefix to its hierarchical level', () => {
    assert.equal(getOutlineLevel('A.'), 1)
    assert.equal(getOutlineLevel('I.'), 2)
    assert.equal(getOutlineLevel('1.'), 3)
    assert.equal(getOutlineLevel('a)'), 4)
    assert.equal(getOutlineLevel('aa)'), 5)
    assert.equal(getOutlineLevel('(1)'), 6)
  })

  it('trims surrounding whitespace before matching', () => {
    assert.equal(getOutlineLevel('  B.  '), 1)
  })

  it('returns -1 for a prefix that matches no level', () => {
    assert.equal(getOutlineLevel('z.'), -1)
    assert.equal(getOutlineLevel('foo'), -1)
  })

  it('treats Roman-numeral letters at level 1 as level 2, not level 1', () => {
    // "I." is excluded from the level-1 capital-letter set on purpose so
    // it resolves to the Roman-numeral level.
    assert.equal(getOutlineLevel('I.'), 2)
    assert.equal(getOutlineLevel('V.'), 2)
  })
})

describe('extractPrefix', () => {
  it('pulls the leading legal prefix off a heading line', () => {
    assert.equal(extractPrefix('A. Zulässigkeit'), 'A.')
    assert.equal(extractPrefix('aa) Detail'), 'aa)')
    assert.equal(extractPrefix('(2) Unterpunkt'), '(2)')
  })

  it('trims the line before matching', () => {
    assert.equal(extractPrefix('   1. Anspruch'), '1.')
  })

  it('returns null when the line has no legal prefix', () => {
    assert.equal(extractPrefix('Just a title'), null)
    assert.equal(extractPrefix('A.no-space'), null) // requires whitespace after prefix
  })
})

describe('extractHeadings', () => {
  it('captures md heading level and strips the legal prefix from text', () => {
    const headings = extractHeadings('## A. Zulässigkeit')
    assert.equal(headings.length, 1)
    assert.equal(headings[0].mdLevel, 2)
    assert.equal(headings[0].prefix, 'A.')
    assert.equal(headings[0].level, 1)
    assert.equal(headings[0].text, 'Zulässigkeit')
    assert.equal(headings[0].valid, true)
    assert.equal(headings[0].line, 1)
  })

  it('emits a level-0 valid entry for a heading without a legal prefix', () => {
    const headings = extractHeadings('# Gutachten')
    assert.equal(headings[0].level, 0)
    assert.equal(headings[0].prefix, '')
    assert.equal(headings[0].text, 'Gutachten')
    assert.equal(headings[0].valid, true)
    assert.equal(headings[0].mdLevel, 1)
  })

  it('records the 1-based line number for headings deeper in the document', () => {
    const md = 'intro line\n\n## I. Anspruch'
    const headings = extractHeadings(md)
    assert.equal(headings.length, 1)
    assert.equal(headings[0].line, 3)
    assert.equal(headings[0].level, 2)
  })

  it('ignores non-heading lines entirely', () => {
    const headings = extractHeadings('plain paragraph\nanother line')
    assert.deepEqual(headings, [])
  })
})

describe('extractLegalHeadings', () => {
  it('keeps only headings that carry a valid legal prefix', () => {
    const md = '# Title\n## A. Zulässigkeit\n### 1. Anspruch'
    const legal = extractLegalHeadings(md)
    assert.deepEqual(
      legal.map((h) => h.prefix),
      ['A.', '1.'],
    )
  })
})

describe('validateHierarchy', () => {
  it('returns no errors for a well-nested outline', () => {
    const headings = extractLegalHeadings('# A. Top\n## I. Mid\n### 1. Leaf')
    assert.deepEqual(validateHierarchy(headings), [])
  })

  it('does not flag the very first heading even if it is deep (seenLevels empty)', () => {
    // The guard `seenLevels.size > 0` suppresses the missing-parent error
    // for the first heading seen.
    const headings = extractLegalHeadings('# 1. Orphan first')
    assert.deepEqual(validateHierarchy(headings), [])
  })

  it('flags a heading whose parent level was never opened', () => {
    // The parent search walks ALL THE WAY DOWN to level 1, so an error only
    // fires when every previously-seen level is at or below the current
    // heading (no shallower parent exists anywhere). Open a deep level
    // first, then introduce a shallower one with a true gap above it:
    //   (1) -> level 6 (first, seenLevels empty -> no error)
    //   I.  -> level 2, but only level 6 has been seen -> no level-1 parent
    const headings = extractLegalHeadings('# (1) Deep first\n## I. Mid')
    const errors = validateHierarchy(headings)
    assert.equal(errors.length, 1)
    assert.ok(errors[0].includes('"I."'))
    assert.ok(errors[0].includes('requires a parent level'))
  })

  it('skips invalid or level-0 headings during hierarchy checks', () => {
    const headings = [
      { level: 0, prefix: '', text: 'x', line: 1, valid: true },
      { level: 3, prefix: '1.', text: 'y', line: 2, valid: false },
    ]
    assert.deepEqual(validateHierarchy(headings), [])
  })
})

describe('validateLegalOutline', () => {
  it('reports valid=true with no errors for a correct outline', () => {
    const result = validateLegalOutline('# A. Top\n## I. Mid\n### 1. Leaf')
    assert.equal(result.valid, true)
    assert.deepEqual(result.errors, [])
    assert.equal(result.headings.length, 3)
  })

  it('aggregates hierarchy errors into the result', () => {
    // A deep first heading then a shallower orphan (see validateHierarchy
    // tests) yields exactly one missing-parent error.
    const result = validateLegalOutline('# (1) Deep first\n## I. Mid')
    assert.equal(result.valid, false)
    assert.equal(result.errors.length, 1)
    assert.ok(result.errors[0].includes('requires a parent level'))
  })

  it('includes non-legal headings in result.headings but not in error checks', () => {
    const result = validateLegalOutline('# Plain Title\n## A. Section')
    // Both headings present; only the legal one participates in validation.
    assert.equal(result.headings.length, 2)
    assert.equal(result.valid, true)
  })
})

describe('getOutlineLevelDescriptions', () => {
  it('produces one human-readable line per configured level', () => {
    const lines = getOutlineLevelDescriptions()
    assert.equal(lines.length, LEGAL_OUTLINE_LEVELS.length)
    assert.ok(lines[0].startsWith('Level 1: A.'))
    assert.ok(lines[5].startsWith('Level 6: (1)'))
  })
})

describe('formatValidationError', () => {
  const fakeT = (key: string, vars?: Record<string, unknown>) =>
    `${key} ${JSON.stringify(vars)}`

  it('maps the invalid-prefix message to its catalog key', () => {
    assert.equal(
      formatValidationError('Invalid prefix "z." at line 4', fakeT),
      'annotation.legalOutline.invalidPrefix {"prefix":"z.","line":"4"}',
    )
  })

  it('maps the parent-level message to its catalog key', () => {
    assert.equal(
      formatValidationError('Line 3: "I." requires a parent level (A.)', fakeT),
      'annotation.legalOutline.missingParent {"line":"3","prefix":"I.","expected":"A."}',
    )
  })

  it('returns an unknown message unchanged', () => {
    const msg = 'Some other diagnostic'
    assert.equal(formatValidationError(msg, fakeT), msg)
  })
})
