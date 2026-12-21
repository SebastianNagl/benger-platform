/**
 * @jest-environment node
 *
 * Property / invariant + hand-computed edge layer for the Gliederung <-> Lösung
 * heading-sync helpers (headingSyncUtils.ts). The example-based suites
 * (headingSyncUtils.test.ts, .br2, .br3) pin concrete cases and branch arms;
 * this file adds the algebraic contracts and the content-preservation
 * invariants those files lack — the place where a silent off-by-one in the
 * section parser or the insert-position finder would drop or duplicate a
 * legal answer's section.
 *
 * Where the existing suites use bespoke literals, the properties below run
 * fast-check over generated heading sets / markdown so that a mutation
 * (flipped diff bucket, off-by-one in parse `endLine`, wrong splice index)
 * is caught by at least one invariant across the sample.
 *
 * Runs headlessly against the REAL platform/extended module (no React/Milkdown).
 * Issue #33 coverage backfill, issue #1041 feature.
 */
import fc from 'fast-check'

import {
  diffHeadings,
  generateHeadingMarkdown,
  generateMarkdownFromHeadings,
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

// --- Arbitraries ----------------------------------------------------------

// A small pool of REAL legal prefixes spanning all six outline levels. Using a
// closed pool means generated heading sets actually collide across the two
// sides of a diff (so added/removed/modified/unchanged all fire), and every
// prefix round-trips through extractLegalHeadings (the parser only keeps
// prefixes its regex recognises). prefix -> its canonical markdown #-depth.
const PREFIX_POOL: Array<{ prefix: string; level: number; md: number }> = [
  { prefix: 'A.', level: 1, md: 1 },
  { prefix: 'B.', level: 1, md: 1 },
  { prefix: 'I.', level: 2, md: 2 },
  { prefix: 'II.', level: 2, md: 2 },
  { prefix: '1.', level: 3, md: 3 },
  { prefix: '2.', level: 3, md: 3 },
  { prefix: 'a)', level: 4, md: 4 },
  { prefix: 'b)', level: 4, md: 4 },
  { prefix: 'aa)', level: 5, md: 5 },
  { prefix: '(1)', level: 6, md: 6 },
]

// `text` deliberately avoids '\n' and the markdown heading marker so a heading
// rendered by generateHeadingMarkdown parses back as exactly one heading line.
const textArb = fc
  .string({ minLength: 1, maxLength: 20 })
  .map((s) => s.replace(/[\n\r#]/g, ' ').trim())
  .filter((s) => s.length > 0)

/**
 * A set of LegalHeadings with DISTINCT prefixes (the diff/merge code keys on
 * prefix, so distinct prefixes give a clean, dedup-free model). The mdLevel is
 * pinned to the prefix's canonical depth so generate->parse round-trips.
 */
const headingSetArb: fc.Arbitrary<LegalHeading[]> = fc
  .uniqueArray(fc.constantFrom(...PREFIX_POOL), {
    selector: (p) => p.prefix,
    maxLength: 6,
  })
  .chain((picks) =>
    fc
      .tuple(...picks.map(() => textArb))
      .map((texts) =>
        picks.map((p, i) =>
          h(p.prefix, texts[i] ?? 'Text', p.level, { mdLevel: p.md }),
        ),
      ),
  )

const prefixesOf = (hs: LegalHeading[]) => new Set(hs.map((x) => x.prefix))

// --- diffHeadings: algebraic contracts ------------------------------------

describe('diffHeadings — properties', () => {
  it('reflexivity: diff(x, x) has empty added/removed/modified for any heading set', () => {
    // Source reasoning: every prefix of x is in oldByPrefix with identical
    // text, so each newHeading hits the `oldHeading.text === newHeading.text`
    // arm -> unchanged. Nothing can land in added/removed/modified.
    fc.assert(
      fc.property(headingSetArb, (xs) => {
        const d = diffHeadings(xs, xs)
        expect(d.added).toEqual([])
        expect(d.removed).toEqual([])
        expect(d.modified).toEqual([])
        // Every (distinct-prefix) heading is accounted as unchanged.
        expect(prefixesOf(d.unchanged)).toEqual(prefixesOf(xs))
      }),
    )
  })

  it('antisymmetry: prefixes added A->B equal prefixes removed B->A (and vice versa)', () => {
    // Source reasoning: diff(A,B).added = {p in B : p not in A}; reversing the
    // roles, diff(B,A).removed iterates B and keeps {p in B : p not in A} — the
    // SAME prefix set. Symmetrically for removed<->added.
    fc.assert(
      fc.property(headingSetArb, headingSetArb, (a, b) => {
        const ab = diffHeadings(a, b)
        const ba = diffHeadings(b, a)
        expect(prefixesOf(ab.added)).toEqual(prefixesOf(ba.removed))
        expect(prefixesOf(ab.removed)).toEqual(prefixesOf(ba.added))
        // modified/unchanged live over the shared prefixes -> same set both ways.
        expect(prefixesOf(ab.modified)).toEqual(prefixesOf(ba.modified))
        expect(prefixesOf(ab.unchanged)).toEqual(prefixesOf(ba.unchanged))
      }),
    )
  })

  it('partition: the four buckets exactly cover the union of prefixes, no overlaps', () => {
    // Source reasoning: every newHeading goes to exactly one of
    // added/modified/unchanged; every oldHeading-only prefix goes to removed.
    // Union of all four bucket prefix-sets == union(oldPrefixes, newPrefixes),
    // and the buckets are pairwise disjoint by construction.
    fc.assert(
      fc.property(headingSetArb, headingSetArb, (a, b) => {
        const d = diffHeadings(a, b)
        const added = prefixesOf(d.added)
        const removed = prefixesOf(d.removed)
        const modified = new Set(d.modified.map((m) => m.new.prefix))
        const unchanged = prefixesOf(d.unchanged)

        const all = [added, removed, modified, unchanged]
        // pairwise disjoint
        for (let i = 0; i < all.length; i++) {
          for (let j = i + 1; j < all.length; j++) {
            for (const p of all[i]) expect(all[j].has(p)).toBe(false)
          }
        }
        // cover exactly the union
        const union = new Set([...prefixesOf(a), ...prefixesOf(b)])
        const covered = new Set([
          ...added,
          ...removed,
          ...modified,
          ...unchanged,
        ])
        expect(covered).toEqual(union)
        // each new-side prefix is in exactly one of added/modified/unchanged
        expect(added.size + modified.size + unchanged.size).toBe(
          prefixesOf(b).size,
        )
        // removed are exactly old-only prefixes
        for (const p of removed) {
          expect(prefixesOf(a).has(p)).toBe(true)
          expect(prefixesOf(b).has(p)).toBe(false)
        }
      }),
    )
  })

  it('modified is precisely shared-prefix + changed text (hand check)', () => {
    // Hand-computed: A unchanged (same text), I modified (text differs),
    // 1. removed (old-only), B added (new-only).
    const oldH = [h('A.', 'gleich', 1), h('I.', 'alt', 2), h('1.', 'weg', 3)]
    const newH = [h('A.', 'gleich', 1), h('I.', 'neu', 2), h('B.', 'frisch', 1)]
    const d = diffHeadings(oldH, newH)
    expect(d.modified).toHaveLength(1)
    expect(d.modified[0].old.text).toBe('alt')
    expect(d.modified[0].new.text).toBe('neu')
    expect(prefixesOf(d.added)).toEqual(new Set(['B.']))
    expect(prefixesOf(d.removed)).toEqual(new Set(['1.']))
    expect(prefixesOf(d.unchanged)).toEqual(new Set(['A.']))
  })
})

// --- parseMarkdownSections: round-trip + line-accounting ------------------

describe('parseMarkdownSections — round-trip & line accounting', () => {
  it('round-trip: parse(generateMarkdownFromHeadings(xs)) recovers prefix+text+md depth', () => {
    // Source reasoning: generateMarkdownFromHeadings joins one heading line per
    // heading with blank-line separators. parseMarkdownSections splits on each
    // heading line, so #sections === #headings (every heading carries a legal
    // prefix from the pool -> heading object is non-null). The blank separator
    // becomes the leading content line of the FOLLOWING section.
    fc.assert(
      fc.property(
        headingSetArb.filter((xs) => xs.length > 0),
        (xs) => {
          const md = generateMarkdownFromHeadings(xs)
          const sections = parseMarkdownSections(md)
          expect(sections).toHaveLength(xs.length)
          sections.forEach((s, i) => {
            expect(s.heading).not.toBeNull()
            expect(s.heading!.prefix).toBe(xs[i].prefix)
            expect(s.heading!.text).toBe(xs[i].text)
            // # depth recovered from the literal markers matches what we emitted.
            expect(s.heading!.mdLevel).toBe(xs[i].mdLevel)
          })
        },
      ),
    )
  })

  it('contiguity: section line ranges tile [0, lineCount) with no gap or overlap', () => {
    // Source reasoning: section 0 starts at 0; each section's endLine is the
    // line just before the next heading (i-1), and the final section ends at
    // lines.length-1. So endLine[k] + 1 === startLine[k+1] and the last endLine
    // is the last line index. A +/-1 slip in the `endLine = i - 1` assignment
    // breaks this tiling — the exact off-by-one that would mis-slice content.
    fc.assert(
      fc.property(
        fc.array(fc.constantFrom(...PREFIX_POOL), { maxLength: 6 }),
        fc.array(textArb, { maxLength: 8 }),
        (picks, bodies) => {
          // Build markdown: optional preamble bodies, then heading+body pairs.
          const lines: string[] = []
          // a little preamble so the null-heading branch is exercised sometimes
          if (
            bodies.length > 0 &&
            picks.length > 0 &&
            bodies[0].length % 2 === 0
          ) {
            lines.push('Vorspann')
          }
          picks.forEach((p, i) => {
            lines.push(`${'#'.repeat(p.md)} ${p.prefix} ${bodies[i] ?? 'T'}`)
            lines.push(`Körper ${i}`)
          })
          const md = lines.join('\n')
          if (md.length === 0) return // empty handled elsewhere
          const totalLines = md.split('\n').length
          const sections = parseMarkdownSections(md)
          expect(sections.length).toBeGreaterThan(0)
          expect(sections[0].startLine).toBe(0)
          expect(sections[sections.length - 1].endLine).toBe(totalLines - 1)
          for (let k = 0; k < sections.length - 1; k++) {
            expect(sections[k].endLine + 1).toBe(sections[k + 1].startLine)
            expect(sections[k].endLine).toBeGreaterThanOrEqual(
              sections[k].startLine,
            )
          }
        },
      ),
    )
  })

  it('every content line is exactly one section body line (no line lost or duplicated)', () => {
    // Source reasoning: the parser routes each input line into exactly one
    // section — heading lines become a section's headingLine, all other lines
    // become content of the current (or preamble) section. Therefore the
    // concatenation of all headingLine+content across sections is a permutation
    // (in fact, in order) of the original lines. We check the multiset of
    // non-heading lines equals the original non-heading lines.
    fc.assert(
      fc.property(
        fc.array(fc.constantFrom(...PREFIX_POOL), {
          minLength: 1,
          maxLength: 5,
        }),
        (picks) => {
          const lines: string[] = ['preamble']
          picks.forEach((p, i) => {
            lines.push(`${'#'.repeat(p.md)} ${p.prefix} H${i}`)
            lines.push(`body-${i}-a`)
            lines.push(`body-${i}-b`)
          })
          const md = lines.join('\n')
          const sections = parseMarkdownSections(md)
          // Reassemble: each section contributes its (possibly empty) headingLine
          // marker line followed by its content lines, in order.
          const reassembled: string[] = []
          for (const s of sections) {
            if (s.headingLine) reassembled.push(s.headingLine)
            reassembled.push(...s.content)
          }
          expect(reassembled).toEqual(lines)
        },
      ),
    )
  })

  it('hand check: empty string yields a single empty null section', () => {
    // Source reasoning: ''.split('\n') === ['']. That single '' is not a heading
    // and currentSection is null, so the preamble branch creates a null-heading
    // section with content ['']; the final save sets endLine = 0.
    const sections = parseMarkdownSections('')
    expect(sections).toHaveLength(1)
    expect(sections[0].heading).toBeNull()
    expect(sections[0].headingLine).toBe('')
    expect(sections[0].content).toEqual([''])
    expect(sections[0].startLine).toBe(0)
    expect(sections[0].endLine).toBe(0)
  })

  it('hand check: a heading as the very first and only line has empty content', () => {
    // Source reasoning: single line is a heading -> opens currentSection with
    // content []. Loop ends, final save sets endLine = 0. No body lines.
    const sections = parseMarkdownSections('# A. Anspruch')
    expect(sections).toHaveLength(1)
    expect(sections[0].heading?.prefix).toBe('A.')
    expect(sections[0].content).toEqual([])
    expect(sections[0].startLine).toBe(0)
    expect(sections[0].endLine).toBe(0)
  })
})

// --- generateHeadingMarkdown / generateMarkdownFromHeadings ---------------

describe('generateHeadingMarkdown — depth contract', () => {
  it('emits exactly mdLevel hashes when mdLevel in 1..6, else min(level,6) (>=1)', () => {
    // Source reasoning: branch picks heading.mdLevel iff 1<=mdLevel<=6, else
    // Math.min(level,6); the count is then Math.max(1, that). We count the
    // leading '#'s of the output and compare to the hand-derived expectation.
    fc.assert(
      fc.property(
        fc.constantFrom(...PREFIX_POOL),
        textArb,
        fc.integer({ min: -3, max: 9 }), // mdLevel sweep incl. out-of-range
        fc.integer({ min: 0, max: 9 }), // legal level sweep
        (p, text, mdLevel, level) => {
          const out = generateHeadingMarkdown(
            h(p.prefix, text, level, { mdLevel }),
          )
          const hashes = (out.match(/^#+/)?.[0] ?? '').length
          const expected =
            mdLevel >= 1 && mdLevel <= 6
              ? mdLevel
              : Math.max(1, Math.min(level, 6))
          expect(hashes).toBe(expected)
          // The body after the hashes always carries prefix then text.
          expect(out).toBe(`${'#'.repeat(expected)} ${p.prefix} ${text}`)
        },
      ),
    )
  })
})

// --- mergeHeadingsIntoMarkdown: content preservation + idempotence --------

describe('mergeHeadingsIntoMarkdown — content preservation', () => {
  it('preserves every existing target body line verbatim after a merge that adds headings', () => {
    // Source reasoning: the merge only splices NEW sections (with placeholder
    // content ['']) and rewrites modified heading LINES — it never touches the
    // `content` arrays of existing sections. So after a merge whose source adds
    // headings, every body line that was present must still be present. We make
    // each body line a unique sentinel so a drop OR a duplicate is detectable.
    fc.assert(
      fc.property(
        fc
          .uniqueArray(fc.constantFrom(...PREFIX_POOL), {
            selector: (p) => p.prefix,
            minLength: 1,
            maxLength: 4,
          })
          // split the pool into target-present (first k) and added (rest)
          .chain((picks) =>
            fc.integer({ min: 1, max: picks.length }).map((k) => ({
              present: picks.slice(0, k),
              added: picks.slice(k),
            })),
          ),
        ({ present, added }) => {
          // Build a target containing the `present` headings with a UNIQUE
          // sentinel body line under each.
          const lines: string[] = []
          present.forEach((p, i) => {
            lines.push(`${'#'.repeat(p.md)} ${p.prefix} H${i}`)
            lines.push(`SENTINEL_${p.prefix}`)
          })
          const target = lines.join('\n')
          const targetHeadings = present.map((p, i) =>
            h(p.prefix, `H${i}`, p.level, { mdLevel: p.md }),
          )
          // Source = present + added (all in declared order).
          const source = [...present, ...added].map((p, i) =>
            h(p.prefix, `H${i}`, p.level, { mdLevel: p.md }),
          )

          const merged = mergeHeadingsIntoMarkdown(
            target,
            source,
            targetHeadings,
          )

          // Each sentinel survives EXACTLY once — none lost, none duplicated.
          for (const p of present) {
            const token = `SENTINEL_${p.prefix}`
            const count = merged.split(token).length - 1
            expect(count).toBe(1)
          }
          // Every present heading still rendered.
          for (let i = 0; i < present.length; i++) {
            expect(merged).toContain(`${present[i].prefix} H${i}`)
          }
        },
      ),
    )
  })

  it('idempotence: merging the same source twice equals merging once (no duplicate sections)', () => {
    // Source reasoning: after the first merge, every source prefix is present in
    // the target. A second merge with the SAME source recomputes a diff whose
    // added/removed/modified are all empty (texts already match) -> early return
    // hands back the string unchanged. So merge(merge(x)) === merge(x): no
    // section is inserted twice.
    fc.assert(
      fc.property(
        fc.uniqueArray(fc.constantFrom(...PREFIX_POOL), {
          selector: (p) => p.prefix,
          minLength: 1,
          maxLength: 5,
        }),
        (picks) => {
          // Start from an EMPTY-ish target so the first merge inserts everything.
          const target = ''
          const source = picks.map((p, i) =>
            h(p.prefix, `T${i}`, p.level, { mdLevel: p.md }),
          )
          // After the first merge we must report the resulting heading set as the
          // new targetHeadings; re-derive it from the source (all now present).
          const once = mergeHeadingsIntoMarkdown(target, source, [])
          // targetHeadings now equals source (same prefixes+texts).
          const twice = mergeHeadingsIntoMarkdown(once, source, source)
          expect(twice).toBe(once)
        },
      ),
    )
  })

  it('insert ordering (all-added into empty target): rendered order matches source order', () => {
    // Source reasoning: with an EMPTY target every source heading is "added".
    // sortedAdded sorts diff.added by index in sourceHeadings, and
    // findInsertPositionBySourceOrder anchors each new heading after its nearest
    // ALREADY-PLACED source-preceding prefix (or at the front when none). Because
    // headings are placed in source order and each anchors after the previously
    // placed one, the rendered order equals the source order in THIS empty-target
    // case. (Note: this is NOT a general guarantee when the target already holds
    // headings in a different arrangement — the anchor is relative, not absolute.)
    //
    // We probe positions via a UNIQUE per-heading token embedded in the text
    // (`TOKEN${i}`), NOT via the prefix: prefixes like 'I.' are substrings of
    // 'II.', so an indexOf on the prefix would collide. The token is collision-free.
    fc.assert(
      fc.property(
        fc.uniqueArray(fc.constantFrom(...PREFIX_POOL), {
          selector: (p) => p.prefix,
          minLength: 2,
          maxLength: 6,
        }),
        (picks) => {
          const source = picks.map((p, i) =>
            h(p.prefix, `TOKEN${i}zz`, p.level, { mdLevel: p.md }),
          )
          // Empty target -> all are added, exercising the full insert path.
          const merged = mergeHeadingsIntoMarkdown('', source, [])
          const positions = picks.map((_, i) => merged.indexOf(`TOKEN${i}zz`))
          // every token present exactly once
          for (let i = 0; i < positions.length; i++) {
            expect(positions[i]).toBeGreaterThanOrEqual(0)
            expect(merged.split(`TOKEN${i}zz`).length - 1).toBe(1)
          }
          // strictly increasing -> source order preserved in the empty-target case
          for (let i = 1; i < positions.length; i++) {
            expect(positions[i - 1]).toBeLessThan(positions[i])
          }
        },
      ),
    )
  })

  it('hand check: insert BETWEEN two existing siblings does not dup or drop their bodies', () => {
    // The off-by-one trap: B is inserted between A and C. A naive splice index
    // could land B's section on top of C's content or duplicate A's. Target has
    // A (body aBODY) then C (body cBODY); source declares A, B, C. B must land
    // after A and before C with BOTH original bodies intact exactly once.
    const target = ['# A. Anspruch', 'aBODY', '# C. Dritter', 'cBODY'].join(
      '\n',
    )
    const source = [
      h('A.', 'Anspruch', 1, { mdLevel: 1 }),
      h('B.', 'Zweiter', 1, { mdLevel: 1 }),
      h('C.', 'Dritter', 1, { mdLevel: 1 }),
    ]
    const targetHeadings = [
      h('A.', 'Anspruch', 1, { mdLevel: 1 }),
      h('C.', 'Dritter', 1, { mdLevel: 1 }),
    ]
    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)

    // Order A < B < C.
    expect(merged.indexOf('# A.')).toBeLessThan(merged.indexOf('# B.'))
    expect(merged.indexOf('# B.')).toBeLessThan(merged.indexOf('# C.'))
    // Each body present exactly once.
    expect(merged.split('aBODY').length - 1).toBe(1)
    expect(merged.split('cBODY').length - 1).toBe(1)
    // B's section heading is rendered.
    expect(merged).toContain('# B. Zweiter')
    // aBODY belongs to A (before B's heading); cBODY belongs to C (after B).
    expect(merged.indexOf('aBODY')).toBeLessThan(merged.indexOf('# B.'))
    expect(merged.indexOf('cBODY')).toBeGreaterThan(merged.indexOf('# B.'))
  })

  it('hand check: insert at START (source index 0, no preceding) lands before existing first heading', () => {
    // Source reasoning: A added at source index 0 has no preceding source
    // heading present in target, so findInsertPositionBySourceOrder falls to
    // firstHeadingIndex (the index of B's section) -> A splices before B. B's
    // body survives once.
    const target = ['# B. Zweiter', 'bBODY'].join('\n')
    const source = [
      h('A.', 'Erster', 1, { mdLevel: 1 }),
      h('B.', 'Zweiter', 1, { mdLevel: 1 }),
    ]
    const targetHeadings = [h('B.', 'Zweiter', 1, { mdLevel: 1 })]
    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged.indexOf('# A.')).toBeLessThan(merged.indexOf('# B.'))
    expect(merged.split('bBODY').length - 1).toBe(1)
    expect(merged).toContain('# A. Erster')
  })

  it('hand check: a preamble (null-heading) section is preserved ahead of an inserted-at-start heading', () => {
    // Source reasoning: a target with leading non-heading text yields a
    // null-heading preamble section at index 0. firstHeadingIndex skips it (it
    // looks for s.heading !== null), so a START insertion lands AFTER the
    // preamble but BEFORE the first real heading — the preamble text is kept.
    const target = ['Vorbemerkung', '# B. Zweiter', 'bBODY'].join('\n')
    const source = [
      h('A.', 'Erster', 1, { mdLevel: 1 }),
      h('B.', 'Zweiter', 1, { mdLevel: 1 }),
    ]
    const targetHeadings = [h('B.', 'Zweiter', 1, { mdLevel: 1 })]
    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('Vorbemerkung')
    expect(merged.indexOf('Vorbemerkung')).toBeLessThan(merged.indexOf('# A.'))
    expect(merged.indexOf('# A.')).toBeLessThan(merged.indexOf('# B.'))
    expect(merged.split('bBODY').length - 1).toBe(1)
  })

  it('hand check: a modified heading rewrites only the marker line, body untouched & not duplicated', () => {
    // Source reasoning: diff.modified rewrites sections[i].headingLine via
    // generateHeadingMarkdown(mod.new) and sets heading.text; content array is
    // never read/written. So old title vanishes, new title appears, body once.
    const target = ['# A. Alt', 'KORPUS', 'mehr KORPUS-Zeile'].join('\n')
    const source = [h('A.', 'Neu', 1, { mdLevel: 1 })]
    const targetHeadings = [h('A.', 'Alt', 1, { mdLevel: 1 })]
    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)
    expect(merged).toContain('# A. Neu')
    expect(merged).not.toContain('Alt')
    expect(merged.split('KORPUS').length - 1).toBe(2) // both KORPUS occurrences kept
  })
})

// --- never-crash fuzz over arbitrary markdown-ish strings -----------------

describe('headingSyncUtils — never-crash fuzz', () => {
  // A generator of markdown-ish lines: empty, plain text, heading-marker lines
  // with and without legal prefixes, deeply nested, duplicate headings.
  const lineArb = fc.oneof(
    fc.constant(''),
    fc.string({ maxLength: 30 }),
    fc.constant('# A. dup'),
    fc.constant('# A. dup'), // duplicate heading lines on purpose
    fc.constant('###### (1) tief'),
    fc.constant('####### too many hashes'), // 7 hashes -> NOT a heading (regex caps at 6)
    fc.constant('#nospace'),
    fc.constant('## Einleitung'), // heading without a legal prefix
    fc.constant('   '),
    fc.string({ maxLength: 5 }).map((s) => `#${s}`),
  )
  const markdownArb = fc
    .array(lineArb, { maxLength: 40 })
    .map((ls) => ls.join('\n'))

  it('parseMarkdownSections never throws and always covers all input lines', () => {
    fc.assert(
      fc.property(markdownArb, (md) => {
        let sections: ReturnType<typeof parseMarkdownSections>
        expect(() => {
          sections = parseMarkdownSections(md)
        }).not.toThrow()
        // Invariant that must hold for ANY input: the reassembled line list
        // equals the original split — no line dropped or duplicated.
        const original = md.split('\n')
        const reassembled: string[] = []
        for (const s of sections!) {
          if (s.headingLine) reassembled.push(s.headingLine)
          reassembled.push(...s.content)
        }
        expect(reassembled).toEqual(original)
      }),
    )
  })

  it('mergeHeadingsIntoMarkdown never throws on arbitrary markdown + arbitrary heading sets', () => {
    fc.assert(
      fc.property(markdownArb, headingSetArb, headingSetArb, (md, src, tgt) => {
        expect(() => mergeHeadingsIntoMarkdown(md, src, tgt)).not.toThrow()
      }),
    )
  })

  it('diffHeadings & generateMarkdownFromHeadings never throw on arbitrary heading sets', () => {
    // Looser arbitrary: arbitrary prefixes/texts/levels, possibly duplicate
    // prefixes and out-of-range levels.
    const looseHeadingArb = fc.record({
      prefix: fc.string({ maxLength: 6 }),
      text: fc.string({ maxLength: 20 }),
      level: fc.integer({ min: -2, max: 12 }),
      line: fc.constant(0),
      valid: fc.boolean(),
      mdLevel: fc.option(fc.integer({ min: -2, max: 12 }), { nil: undefined }),
    })
    const looseSetArb = fc.array(looseHeadingArb, { maxLength: 10 })
    fc.assert(
      fc.property(looseSetArb, looseSetArb, (a, b) => {
        expect(() =>
          diffHeadings(a as LegalHeading[], b as LegalHeading[]),
        ).not.toThrow()
        expect(() =>
          generateMarkdownFromHeadings(a as LegalHeading[]),
        ).not.toThrow()
      }),
    )
  })
})
