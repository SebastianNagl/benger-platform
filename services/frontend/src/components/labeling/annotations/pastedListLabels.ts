/**
 * Markdown ordered lists only know "N." labels, so a pasted
 * `<ol style="list-style-type: upper-roman">` or a Word "%1)" list (Word for
 * the web, Google Docs, LibreOffice) would be saved as "1.", "2.", ... and
 * lose the outline labels students wrote (I., A), 1), (a)). Such lists are
 * turned into paragraphs that start with the label as literal text. Lists
 * labelled "1.", "2.", ... stay Markdown lists.
 * Word desktop already pastes its labels as text and needs nothing here.
 */

function roman(n: number): string {
  const digits: [number, string][] = [
    [1000, 'M'],
    [900, 'CM'],
    [500, 'D'],
    [400, 'CD'],
    [100, 'C'],
    [90, 'XC'],
    [50, 'L'],
    [40, 'XL'],
    [10, 'X'],
    [9, 'IX'],
    [5, 'V'],
    [4, 'IV'],
    [1, 'I'],
  ]
  let out = ''
  for (const [value, symbol] of digits) {
    while (n >= value) {
      out += symbol
      n -= value
    }
  }
  return out
}

function alpha(n: number): string {
  let out = ''
  while (n > 0) {
    out = String.fromCharCode(65 + ((n - 1) % 26)) + out
    n = Math.floor((n - 1) / 26)
  }
  return out
}

const COUNTERS: Record<string, (n: number) => string> = {
  'upper-roman': roman,
  'lower-roman': (n) => roman(n).toLowerCase(),
  'upper-alpha': alpha,
  'upper-latin': alpha,
  'lower-alpha': (n) => alpha(n).toLowerCase(),
  'lower-latin': (n) => alpha(n).toLowerCase(),
}

const TYPE_ATTRIBUTE: Record<string, string> = {
  I: 'upper-roman',
  i: 'lower-roman',
  A: 'upper-alpha',
  a: 'lower-alpha',
}

function counterOf(list: HTMLOListElement, item: HTMLLIElement) {
  const style =
    item.style.listStyleType ||
    list.style.listStyleType ||
    TYPE_ATTRIBUTE[list.getAttribute('type') ?? '']
  return COUNTERS[style]
}

/**
 * Word for the web stores each item's label pattern, e.g. "%2)" or "%1.%2.",
 * where %k is the current number of level k of the same list, written in
 * that level's format. `levels` holds those numbers per list id; a level
 * that was not pasted counts as 1.
 */
function labelOf(
  item: HTMLLIElement,
  counter: string,
  levels: Map<string, string[]>,
): string {
  const pattern = item.getAttribute('data-leveltext')
  if (!pattern || !/%\d/.test(pattern)) return `${counter}.`
  const id = item.getAttribute('data-listid') ?? ''
  const level = Number(item.getAttribute('data-aria-level')) || 1
  const numbers = levels.get(id) ?? []
  numbers.length = level
  numbers[level - 1] = counter
  levels.set(id, numbers)
  return pattern.replace(
    /%(\d)/g,
    (_, k: string) => numbers[Number(k) - 1] ?? '1',
  )
}

export function keepPastedListLabels(html: string): string {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const levels = new Map<string, string[]>()
  let changed = false
  for (const list of Array.from(doc.querySelectorAll('ol'))) {
    const items = Array.from(list.children).filter(
      (child): child is HTMLLIElement => child.tagName === 'LI',
    )
    const numbers: number[] = []
    for (const item of items) {
      const previous = numbers.at(-1) ?? list.start - 1
      numbers.push(item.hasAttribute('value') ? item.value : previous + 1)
    }
    const labels = items.map((item, index) =>
      labelOf(item, (counterOf(list, item) ?? String)(numbers[index]), levels),
    )
    if (labels.every((label, index) => label === `${numbers[index]}.`)) continue

    const blocks = items.map((item, index) => {
      const block = doc.createElement('div')
      block.append(...Array.from(item.childNodes))
      while (
        block.firstChild?.nodeType === 3 &&
        !block.firstChild.textContent?.trim()
      ) {
        block.firstChild.remove()
      }
      const target =
        block.firstChild?.nodeName === 'P'
          ? (block.firstChild as Element)
          : block
      target.prepend(`${labels[index]} `)
      return block
    })
    list.replaceWith(...blocks)
    changed = true
  }
  return changed ? doc.body.innerHTML : html
}
