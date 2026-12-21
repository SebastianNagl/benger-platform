/**
 * @jest-environment jsdom
 *
 * computeSelectionOffsets — the span offset math shared by AngabeModal and
 * AngabePanel. Offsets persist in annotations, so the guards matter as much
 * as the happy path.
 */

import { computeSelectionOffsets } from '@/components/labeling/annotations/angabeSelection'

function makeContainer(text: string): HTMLElement {
  const el = document.createElement('div')
  el.textContent = text
  document.body.appendChild(el)
  return el
}

function selectIn(el: HTMLElement, start: number, end: number): Selection {
  const range = document.createRange()
  range.setStart(el.firstChild as Text, start)
  range.setEnd(el.firstChild as Text, end)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  return sel
}

describe('computeSelectionOffsets', () => {
  afterEach(() => {
    document.body.innerHTML = ''
    window.getSelection()?.removeAllRanges()
  })

  it('computes offsets relative to the container', () => {
    const el = makeContainer('Hallo Welt Beispiel')
    const sel = selectIn(el, 6, 10)
    expect(computeSelectionOffsets(el, sel)).toEqual({
      start: 6,
      end: 10,
      text: 'Welt',
    })
  })

  it('returns null for a missing or collapsed selection', () => {
    const el = makeContainer('Hallo Welt')
    expect(computeSelectionOffsets(el, null)).toBeNull()
    const sel = selectIn(el, 3, 3) // collapsed
    expect(computeSelectionOffsets(el, sel)).toBeNull()
  })

  it('returns null when the selection lives outside the container', () => {
    const inside = makeContainer('Hallo Welt')
    const outside = makeContainer('Anderswo Text')
    const sel = selectIn(outside, 0, 8)
    expect(computeSelectionOffsets(inside, sel)).toBeNull()
  })

  it('returns null for whitespace-only selections', () => {
    const el = makeContainer('Hallo Welt')
    const sel = selectIn(el, 5, 6) // the space
    expect(computeSelectionOffsets(el, sel)).toBeNull()
  })
})
