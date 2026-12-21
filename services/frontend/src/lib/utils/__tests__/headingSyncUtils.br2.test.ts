/**
 * @jest-environment node
 *
 * Branch coverage: headingSyncUtils.ts — the merge-path insertion helper
 * `findInsertPositionBySourceOrder` (reached only through
 * mergeHeadingsIntoMarkdown). Targets:
 *   - L160: source has the prefix but NO preceding heading exists in target
 *     (sourceIndex > 0 yet none of the earlier prefixes are present) -> the
 *     "insert at first heading / preamble" fallback path.
 *   - L174-175: a heading added at source index 0 (no preceding heading to
 *     anchor against) inserts before the first existing heading.
 *   - L321-323: the sortedAdded comparator ordering two added headings by
 *     their position in sourceHeadings.
 *
 * Runs headlessly against the REAL platform/extended module (no React).
 * Complements headingSyncUtils.test.ts (issue #33 backfill, issue #1041).
 */
import { mergeHeadingsIntoMarkdown } from '@/lib/utils/headingSyncUtils'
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

describe('mergeHeadingsIntoMarkdown — insertion ordering branches', () => {
  it('inserts a heading whose source-preceding heading is absent from target before the first existing heading (L160/174-175)', () => {
    // Target has only B. The source declares A then B, so A is "added" with a
    // source index of 0 (no preceding source heading) — it must land before B,
    // exercising the firstHeadingIndex fallback.
    const target = '# B. Zweiter\n\nB body'
    const source = [h('A.', 'Erster', 1), h('B.', 'Zweiter', 1)]
    const targetHeadings = [h('B.', 'Zweiter', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)

    expect(merged).toContain('# A. Erster')
    expect(merged).toContain('# B. Zweiter')
    expect(merged).toContain('B body') // preserved
    // A must come before B even though B was the only pre-existing section.
    expect(merged.indexOf('# A.')).toBeLessThan(merged.indexOf('# B.'))
  })

  it('inserts an added heading after its nearest present preceding source heading', () => {
    // Source: A, B, C. Target already has A and C. B is added and its nearest
    // preceding present prefix is A -> B inserts right after A's section.
    const target = '# A. Anspruch\n\nA body\n\n# C. Dritter\n\nC body'
    const source = [
      h('A.', 'Anspruch', 1),
      h('B.', 'Zweiter', 1),
      h('C.', 'Dritter', 1),
    ]
    const targetHeadings = [h('A.', 'Anspruch', 1), h('C.', 'Dritter', 1)]

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)

    expect(merged.indexOf('# A.')).toBeLessThan(merged.indexOf('# B.'))
    expect(merged.indexOf('# B.')).toBeLessThan(merged.indexOf('# C.'))
    expect(merged).toContain('A body')
    expect(merged).toContain('C body')
  })

  it('orders multiple added headings by their source position (L321-323 comparator)', () => {
    // Empty-ish target (just a preamble, no headings). Source adds B then A in
    // declared order A, B — the comparator must sort them so A precedes B in
    // the output regardless of diff bucket order.
    const target = 'nur Vorspann ohne Überschrift'
    const source = [h('A.', 'Erster', 1), h('B.', 'Zweiter', 1)]
    const targetHeadings: LegalHeading[] = []

    const merged = mergeHeadingsIntoMarkdown(target, source, targetHeadings)

    expect(merged).toContain('nur Vorspann ohne Überschrift') // preamble kept
    expect(merged.indexOf('# A. Erster')).toBeLessThan(
      merged.indexOf('# B. Zweiter'),
    )
  })
})
