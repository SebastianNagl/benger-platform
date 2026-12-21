/**
 * @jest-environment node
 */

/**
 * e2e/overlayTags.js: one Playwright tag per extension overlay, and the
 * grepInvert playwright.config.ts applies for E2E_OVERLAYS.
 */

// eslint-disable-next-line @typescript-eslint/no-require-imports
const tags = require('../../e2e/overlayTags.js') as {
  OVERLAY_TAGS: Record<string, string>
  overlayGrepInvert: (raw: string | undefined) => RegExp | undefined
  parseOverlays: (raw: string | undefined) => string[]
}

const runs = (invert: RegExp | undefined, title: string) =>
  invert === undefined || !invert.test(title)

describe('e2e overlay tags', () => {
  test('one tag per overlay of the manifest', () => {
    expect(tags.OVERLAY_TAGS).toEqual({
      rubric: '@rubric',
      extended: '@extended',
      compliance: '@compliance',
    })
  })

  test('unset E2E_OVERLAYS filters nothing', () => {
    expect(tags.overlayGrepInvert(undefined)).toBeUndefined()
  })

  test('the community stack skips every overlay spec', () => {
    const invert = tags.overlayGrepInvert('')
    expect(runs(invert, 'login works')).toBe(true)
    expect(runs(invert, 'sheet check @rubric')).toBe(false)
    expect(runs(invert, 'exam @extended')).toBe(false)
    expect(runs(invert, 'suite @compliance')).toBe(false)
  })

  test('a rubric stack runs the platform and @rubric specs only', () => {
    const invert = tags.overlayGrepInvert(' rubric , ')
    expect(runs(invert, 'login works')).toBe(true)
    expect(runs(invert, 'sheet check @rubric')).toBe(true)
    expect(runs(invert, 'exam @extended')).toBe(false)
    expect(runs(invert, 'grading @rubric @extended')).toBe(false)
  })

  test('a stack with every overlay filters nothing', () => {
    expect(tags.overlayGrepInvert('rubric,extended,compliance')).toBeUndefined()
  })

  test('a tag only matches as a whole word', () => {
    const invert = tags.overlayGrepInvert('extended')
    expect(runs(invert, 'mentions @rubrics in prose')).toBe(true)
  })

  test('an unknown overlay name is an error, not a silent skip', () => {
    expect(() => tags.overlayGrepInvert('rubrik')).toThrow(
      /unknown overlays: rubrik/,
    )
  })

  test('parseOverlays trims and drops blanks', () => {
    expect(tags.parseOverlays(' a, ,b ')).toEqual(['a', 'b'])
    expect(tags.parseOverlays(undefined)).toEqual([])
  })
})
