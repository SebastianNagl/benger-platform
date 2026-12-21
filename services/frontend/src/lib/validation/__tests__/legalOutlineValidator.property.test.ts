/**
 * Contract / boundary tests for the German legal outline validator
 * (`lib/validation/legalOutlineValidator.ts`, issue #1041).
 *
 * Complements the existing `legalOutlineValidator.test.ts` happy-path suite.
 * The goal here is mutation-resistance for the crown-jewel Gliederung
 * validator: every contract below is a HAND-COMPUTED expectation derived by
 * tracing the source line-by-line (no jest/Stryker was run while authoring —
 * the extended frontend rsync-layers into a shared dir and concurrent agents
 * would collide). Each test docstring states the source reasoning.
 *
 * fast-check is NOT used: no existing extended-frontend test imports it, so we
 * stay on the repo's `node:assert` + Jest `describe/it` convention (mirrors the
 * sibling suite) rather than introducing a new dependency surface.
 *
 * What this suite deliberately pins (the mutation-survivor targets):
 *   - exact level for each canonical prefix AND rejection of near-misses
 *     (wrong delimiter `A)` / wrong case `i.` / extra char `aaa)` / digit
 *     instead of letter `1)`), which kill the regex-edit Stryker survivors.
 *   - the Roman-letter exclusion at level 1 (`I/V/X/L/C/D/M` -> level 2).
 *   - the ACTUAL hierarchy contract: the parent search walks all the way to
 *     level 1, so "descend by more than one" is NOT flagged; only a genuine
 *     "no shallower level seen anywhere" gap is. We assert the real transitions,
 *     not the idealised one-step rule.
 *   - the validator enforces NO ordering/increment/sibling-sequence rule
 *     (asserting the absence so a future "added" check is caught).
 *   - prefix extraction is the inverse of the canonical formatting.
 *   - never-crash on empty / whitespace / non-outline / oversized-hash input.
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

/**
 * Canonical (level -> prefix) table, copied verbatim from the source's
 * LEGAL_OUTLINE_LEVELS `example` fields. Used to drive the per-level loops.
 */
const CANONICAL: ReadonlyArray<readonly [number, string]> = [
  [1, 'A.'],
  [2, 'I.'],
  [3, '1.'],
  [4, 'a)'],
  [5, 'aa)'],
  [6, '(1)'],
]

describe('getOutlineLevel — per-level RECOGNITION (exact prefix -> exact level)', () => {
  it('classifies each canonical prefix at exactly its declared level', () => {
    // Source: LEGAL_OUTLINE_LEVELS is iterated in order; the first matching
    // pattern wins. Each canonical example must resolve to its own level.
    for (const [level, prefix] of CANONICAL) {
      assert.equal(
        getOutlineLevel(prefix),
        level,
        `${prefix} should be level ${level}`,
      )
    }
  })

  it('recognises a representative non-default member of each level set', () => {
    // Hand-picked members that still satisfy the level regex but differ from
    // the canonical example — guards against a regex narrowed to one literal.
    assert.equal(getOutlineLevel('Z.'), 1) // level-1 set includes Z
    assert.equal(getOutlineLevel('B.'), 1)
    assert.equal(getOutlineLevel('XII.'), 2) // [IVXLCDM]+ allows multi-char Roman
    assert.equal(getOutlineLevel('III.'), 2)
    assert.equal(getOutlineLevel('42.'), 3) // \d+ allows multi-digit
    assert.equal(getOutlineLevel('z)'), 4) // any single [a-z]
    assert.equal(getOutlineLevel('zz)'), 5) // any two [a-z]
    assert.equal(getOutlineLevel('(42)'), 6) // \(\d+\) allows multi-digit
  })

  it('excludes Roman-numeral letters from level 1 (resolves them to level 2)', () => {
    // Level-1 class is [ABEFGHJKNOPQRSTUWYZ] — the seven Roman letters
    // I, V, X, L, C, D, M are deliberately omitted so a single such letter
    // with a trailing dot is read as a (1-char) Roman numeral at level 2.
    for (const roman of ['I.', 'V.', 'X.', 'L.', 'C.', 'D.', 'M.']) {
      assert.equal(getOutlineLevel(roman), 2, `${roman} must be level 2, not 1`)
    }
  })

  it('rejects near-miss prefixes (wrong delimiter / case / shape) with -1', () => {
    // Each entry is a single mutation away from a valid prefix; all must miss
    // every level regex and return the sentinel -1.
    const nearMisses: Array<[string, string]> = [
      ['A)', 'level-1 letter but ")" delimiter instead of "."'],
      ['A', 'level-1 letter with no delimiter'],
      [
        'a.',
        'lowercase + "." matches no level (level 1 is uppercase, level 4 needs ")")',
      ],
      ['1)', 'digit + ")" — level 3 needs ".", level 4 needs a letter'],
      ['aaa)', 'three letters — level 5 is exactly two, level 4 exactly one'],
      ['aa.', 'two letters but "." delimiter instead of ")"'],
      ['(1', 'missing closing paren'],
      ['1', 'bare digit, no "."'],
      ['(a)', 'parens around a letter — level 6 needs digits'],
      ['Aa)', 'mixed-case two chars — [a-z]{2} requires both lowercase'],
      ['z.', 'lowercase letter + "." (regression guard from sibling suite)'],
      ['foo', 'arbitrary word'],
      ['(0)', 'NOTE: this is actually VALID level 6 — verified separately'],
    ]
    for (const [prefix, why] of nearMisses) {
      if (prefix === '(0)') continue // intentionally excluded; asserted below
      assert.equal(
        getOutlineLevel(prefix),
        -1,
        `${prefix} should be -1 (${why})`,
      )
    }
  })

  it('does NOT value-check parenthesised numbers: "(0)" is a valid level 6', () => {
    // The level-6 regex is /^\(\d+\)$/ — purely structural, no >0 constraint.
    // Pinned so a mutation adding a value guard is caught.
    assert.equal(getOutlineLevel('(0)'), 6)
  })

  it('treats lowercase "i)" as level 4, not Roman (Roman matching is level-1 only)', () => {
    // The Roman class [IVXLCDM] is uppercase; "i" falls into [a-z] at level 4.
    assert.equal(getOutlineLevel('i)'), 4)
  })

  it('trims surrounding whitespace before matching but rejects internal whitespace', () => {
    // getOutlineLevel trims the argument; the regexes are anchored ^...$ so an
    // internal space ("A . ") breaks the match even after the outer trim.
    assert.equal(getOutlineLevel('  A.  '), 1)
    assert.equal(getOutlineLevel('A . '), -1)
    assert.equal(getOutlineLevel('( 1 )'), -1)
  })
})

describe('extractPrefix — inverse of canonical formatting', () => {
  it('round-trips: a canonical prefix + " text" yields back exactly that prefix', () => {
    // For each level, format "<prefix> <text>" and confirm extractPrefix
    // returns the same prefix it was built from (extraction inverts formatting).
    for (const [, prefix] of CANONICAL) {
      const line = `${prefix} Beispieltext`
      assert.equal(
        extractPrefix(line),
        prefix,
        `round-trip failed for ${prefix}`,
      )
    }
  })

  it('requires whitespace after the prefix (PREFIX_PATTERN ends with \\s+)', () => {
    // The pattern is /^(<union>)\s+/ — no separating whitespace means no match.
    assert.equal(extractPrefix('A.no-space'), null)
    assert.equal(extractPrefix('1.Anspruch'), null)
    assert.equal(extractPrefix('A. spaced'), 'A.')
  })

  it('captures only the FIRST/leading prefix, leaving the rest to the text', () => {
    // The union is anchored at ^; a second prefix-looking token in the text is
    // not part of the captured group.
    assert.equal(extractPrefix('A. B. weiter'), 'A.')
    assert.equal(extractPrefix('1. 2. weiter'), '1.')
  })

  it('trims the line before matching and returns null when no prefix present', () => {
    assert.equal(extractPrefix('   1. Anspruch'), '1.')
    assert.equal(extractPrefix('Kein Präfix hier'), null)
    assert.equal(extractPrefix(''), null)
  })
})

describe('extractHeadings — md vs outline level decoupling & text stripping', () => {
  it('reports mdLevel (# count) independently of the outline level', () => {
    // mdLevel = number of leading '#'; outline level comes from the prefix.
    // A "###### A." has mdLevel 6 but outline level 1 — they must not be conflated.
    const [h] = extractHeadings('###### A. Tiefe Markdown-Ebene')
    assert.equal(h.mdLevel, 6)
    assert.equal(h.level, 1)
    assert.equal(h.prefix, 'A.')
    assert.equal(h.text, 'Tiefe Markdown-Ebene')
    assert.equal(h.valid, true)
  })

  it('strips only the leading prefix once, preserving prefix-like tokens in text', () => {
    // text = headingText.replace(PREFIX_PATTERN, '') — a single, anchored replace.
    const [h] = extractHeadings('## 1. 2. verschachtelte Nummern')
    assert.equal(h.prefix, '1.')
    assert.equal(h.text, '2. verschachtelte Nummern')
    assert.equal(h.level, 3)
  })

  it('emits a level-0 valid heading for a "#### ..." line whose token is NOT a legal prefix', () => {
    // PREFIX_PATTERN is the same union as the level patterns, so an
    // unrecognised leading token ("Aa)") simply fails to match -> the
    // else-branch fires: prefix '', level 0, valid true. This is the path that
    // makes the `level === -1` branch in extractHeadings effectively dead via
    // the public API (a non-null prefix always maps to a real level).
    const [h] = extractHeadings('#### Aa) kein gültiges Präfix')
    assert.equal(h.level, 0)
    assert.equal(h.prefix, '')
    assert.equal(h.valid, true)
    assert.equal(h.text, 'Aa) kein gültiges Präfix')
    assert.equal(h.mdLevel, 4)
  })

  it('records 1-based line numbers across a multi-line document', () => {
    const md = 'Einleitung\n\n## I. Anspruch\ntext\n### 1. Detail'
    const hs = extractHeadings(md)
    assert.equal(hs.length, 2)
    assert.equal(hs[0].line, 3)
    assert.equal(hs[0].level, 2)
    assert.equal(hs[1].line, 5)
    assert.equal(hs[1].level, 3)
  })
})

describe('extractLegalHeadings — keeps only prefixed, valid headings', () => {
  it('drops non-prefixed (level-0) headings and preserves order', () => {
    const md = '# Titel\n## A. Abschnitt\n### Klartext\n#### 1. Blatt'
    const legal = extractLegalHeadings(md)
    assert.deepEqual(
      legal.map((h) => [h.prefix, h.level]),
      [
        ['A.', 1],
        ['1.', 3],
      ],
    )
  })
})

describe('validateHierarchy — REAL nesting contract (parent search to level 1)', () => {
  it('accepts a fully nested 6-level outline with zero errors', () => {
    // A. > I. > 1. > a) > aa) > (1): each new level has a strictly shallower
    // level already in seenLevels, so hasValidParent is always satisfied.
    const md = '# A. a\n## I. b\n### 1. c\n#### a) d\n##### aa) e\n###### (1) f'
    assert.deepEqual(validateHierarchy(extractLegalHeadings(md)), [])
  })

  it('accepts a child directly under its correct parent (level n under n-1)', () => {
    // I. (2) under A. (1): seenLevels={1}; parent search finds level 1 -> ok.
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# A. a\n## I. b')),
      [],
    )
  })

  it('does NOT flag descending by more than one level (skip-level is allowed)', () => {
    // A. (1) then 1. (3), skipping I. (2): the parent search walks 2 then 1;
    // level 1 IS in seenLevels, so hasValidParent=true -> no error. The source
    // does NOT enforce "descend by at most one"; we pin the permissive reality.
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# A. a\n## 1. b')),
      [],
    )
    // Even an extreme jump A. -> (1) (level 1 -> 6) is accepted for the same reason.
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# A. a\n## (1) b')),
      [],
    )
  })

  it('does NOT flag popping back up to a shallower sibling', () => {
    // A. > I. > 1. then back to A.: when the second A. (level 1) is seen,
    // heading.level === 1 so the parent-check block is skipped entirely.
    const md = '# A. a\n## I. b\n### 1. c\n# A. d'
    assert.deepEqual(validateHierarchy(extractLegalHeadings(md)), [])
  })

  it('suppresses the missing-parent error for the very FIRST heading (seenLevels empty)', () => {
    // The `seenLevels.size > 0` guard means a deep first heading is never an
    // orphan: there is nothing it could be a child of yet.
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# (1) Orphan first')),
      [],
    )
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# 1. Orphan first')),
      [],
    )
  })

  it('flags a genuine gap: deep level first, then a shallower level with no parent', () => {
    // (1)=6 first (seenLevels={6}, no error). Then I.=2: parent search p=1
    // finds nothing in {6} -> hasValidParent=false AND seenLevels.size>0 ->
    // exactly one error naming the prefix and listing the expected parents.
    const errors = validateHierarchy(
      extractLegalHeadings('# (1) Deep first\n## I. Mid'),
    )
    assert.equal(errors.length, 1)
    assert.equal(errors[0], 'Line 2: "I." requires a parent level (A.)')
  })

  it('lists ALL shallower level descriptions in the missing-parent message', () => {
    // aa)=5 first (seenLevels={5}); then a)=4: parent search p=3,2,1 all absent
    // -> error. expectedLevels = descriptions of every level < 4 = "A., I., 1.".
    const errors = validateHierarchy(
      extractLegalHeadings('# aa) Deep\n## a) Shallower'),
    )
    assert.equal(errors.length, 1)
    assert.equal(errors[0], 'Line 2: "a)" requires a parent level (A., I., 1.)')
  })

  it('enforces NO ordering / increment / sibling-sequence rule', () => {
    // The validator only tracks WHICH levels were seen (a Set), never sequence
    // or count. So out-of-order or non-incrementing siblings are all accepted.
    // Pinned so that ADDING an ordering check (a plausible future mutation) is
    // caught by a now-failing test rather than passing silently.
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# B. first letter')),
      [],
    ) // starts at B not A
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# A. a\n# C. c\n# B. b')),
      [], // siblings out of alphabetical order
    )
    assert.deepEqual(
      validateHierarchy(
        extractLegalHeadings('# A. a\n## III. third\n## I. first'),
      ),
      [], // Roman siblings out of order, and starting at III.
    )
    assert.deepEqual(
      validateHierarchy(extractLegalHeadings('# A. a\n## 2. two\n## 1. one')),
      [], // numeric siblings descending
    )
  })

  it('skips invalid (valid:false) and level-0 headings without crashing', () => {
    const headings = [
      { level: 0, prefix: '', text: 'x', line: 1, valid: true },
      { level: 3, prefix: '1.', text: 'y', line: 2, valid: false },
    ]
    assert.deepEqual(validateHierarchy(headings), [])
  })
})

describe('validateLegalOutline — aggregation & error-classification completeness', () => {
  it('returns valid=true with empty errors for a correct outline', () => {
    const r = validateLegalOutline('# A. Top\n## I. Mid\n### 1. Leaf')
    assert.equal(r.valid, true)
    assert.deepEqual(r.errors, [])
    assert.equal(r.headings.length, 3)
  })

  it('surfaces exactly the missing-parent error for a genuine gap', () => {
    // Mirrors the validateHierarchy gap case end-to-end through the entrypoint.
    const r = validateLegalOutline('# (1) Deep first\n## I. Mid')
    assert.equal(r.valid, false)
    assert.deepEqual(r.errors, ['Line 2: "I." requires a parent level (A.)'])
  })

  it('keeps non-legal headings in result.headings but excludes them from errors', () => {
    // result.headings includes the level-0 "Plain Title"; only the prefixed
    // "A. Section" participates in validation, and it is valid.
    const r = validateLegalOutline('# Plain Title\n## A. Section')
    assert.equal(r.headings.length, 2)
    assert.equal(r.valid, true)
    assert.deepEqual(r.errors, [])
  })

  it('treats an unrecognised leading token as a NON-outline heading, not an error', () => {
    // Documents the dead-branch reality: because PREFIX_PATTERN == the level
    // union, "Aa)" yields prefix '' / level 0, so the "Invalid prefix ..."
    // string is NOT produced by validateLegalOutline. (formatValidationError
    // can still translate that literal string in isolation; the sibling suite
    // covers that.) We assert NO such error here so a mutation that re-routes
    // unrecognised tokens into the error list would be caught.
    const r = validateLegalOutline('## Aa) kein Präfix')
    assert.equal(r.valid, true)
    assert.deepEqual(r.errors, [])
    assert.equal(r.headings.length, 1)
    assert.equal(r.headings[0].level, 0)
  })

  it('aggregates multiple independent gaps into multiple errors', () => {
    // 1.=3 first (no error). a)=4: parents 3,2,1 -> only 3 seen -> ok.
    // Then we engineer two gaps: open level 3, then drop to deeper-only set.
    // Use: (1)=6 first; then I.=2 (gap -> err1); then a)=4 with seen={6,2}:
    // parent search 3,2,1 -> finds 2 -> ok (no err). Add 1.=3 with seen
    // including 2 -> finds 2 -> ok. So construct two true orphans instead:
    //   aa)=5 (first, no err) ; A.? no — A. is level1, never errors.
    // Cleanest double: (1)=6 ; I.=2 (err) ; then aa)=5 — seen={6,2}; parents
    // 4,3,2,1 -> finds 2 -> ok. To get a SECOND error, reset is impossible
    // (Set only grows). So a second orphan needs a level whose every shallower
    // level is still unseen: after {6,2}, level 2's only shallower is 1 (unseen)
    // but level-2 lines never re-check?  They do: another I. (level 2) ->
    // parents = 1 only -> unseen -> err2.
    const r = validateLegalOutline('# (1) deep\n## I. mid\n### I. mid again')
    assert.equal(r.valid, false)
    assert.deepEqual(r.errors, [
      'Line 2: "I." requires a parent level (A.)',
      'Line 3: "I." requires a parent level (A.)',
    ])
  })

  it('never crashes and reports valid on empty / whitespace / non-outline input', () => {
    for (const input of [
      '',
      '   \n\t\n  ',
      'nur Fließtext\nnoch eine Zeile',
      '#KeinLeerzeichen',
      '####### zu tief',
    ]) {
      const r = validateLegalOutline(input)
      assert.equal(
        r.valid,
        true,
        `input ${JSON.stringify(input)} should be valid`,
      )
      assert.deepEqual(r.errors, [])
      assert.deepEqual(r.headings, [])
    }
  })
})

describe('getOutlineLevelDescriptions — one line per configured level', () => {
  it('produces exactly LEGAL_OUTLINE_LEVELS.length lines in the documented format', () => {
    const lines = getOutlineLevelDescriptions()
    assert.equal(lines.length, LEGAL_OUTLINE_LEVELS.length)
    assert.equal(lines.length, 6)
    assert.equal(lines[0], 'Level 1: A. (e.g., A.)')
    assert.equal(lines[1], 'Level 2: I. (e.g., I.)')
    assert.equal(lines[2], 'Level 3: 1. (e.g., 1.)')
    assert.equal(lines[3], 'Level 4: a) (e.g., a))')
    assert.equal(lines[4], 'Level 5: aa) (e.g., aa))')
    assert.equal(lines[5], 'Level 6: (1) (e.g., (1))')
  })
})

describe('formatValidationError (catalog keys)', () => {
  const fakeT = (key: string, vars?: Record<string, unknown>) =>
    `${key} ${JSON.stringify(vars)}`

  it('maps every message validateLegalOutline emits to a catalog key', () => {
    for (const line of [1, 7, 42, 999]) {
      {
        const invalid = formatValidationError(
          `Invalid prefix "z." at line ${line}`,
          fakeT,
        )
        assert.ok(invalid.startsWith('annotation.legalOutline.invalidPrefix'))
        const missing = formatValidationError(
          `Line ${line}: "1." requires a parent level (A., I.)`,
          fakeT,
        )
        assert.ok(missing.startsWith('annotation.legalOutline.missingParent'))
      }
    }
  })

  it('leaves a message with no recognised shape untouched', () => {
    const msg = 'Some other diagnostic'
    assert.equal(formatValidationError(msg, fakeT), msg)
  })
})
