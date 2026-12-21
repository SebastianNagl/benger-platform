/**
 * remarkUnderline
 *
 * Adds round-trip support for inline `<u>...</u>` HTML in markdown so that
 * Milkdown can treat underline as a first-class mark and react-markdown can
 * render it.
 *
 * On parse: pairs of inline `html` mdast nodes whose values are `<u>` and
 * `</u>` (within the same parent's children) are folded together with their
 * intervening content into a synthetic `{ type: 'underline', children }`
 * mdast node.
 *
 * On stringify: registers a handler with mdast-util-to-markdown so the
 * synthetic node is emitted back as `<u>...</u>` literal HTML.
 *
 * Limitations: stray unmatched `<u>`/`</u>` are left untouched. Nested
 * underline is collapsed greedily on first close — acceptable for a
 * formatting toolbar where users do not intentionally nest underlines.
 */

import type { Html, Parent, Root } from 'mdast'
import type { Plugin } from 'unified'
import { visit } from 'unist-util-visit'

const OPEN_TAG = /^<u\s*>$/i
const CLOSE_TAG = /^<\/u\s*>$/i

const remarkUnderline: Plugin<[], Root> = function () {
  // Stringify handler: emit `<u>...</u>` for the synthetic mdast node.
  const data = this.data() as Record<string, unknown>
  const toMarkdownExtensions =
    (data.toMarkdownExtensions as unknown[] | undefined) ??
    (data.toMarkdownExtensions = [])
  ;(toMarkdownExtensions as unknown[]).push({
    handlers: {
      underline(node: Parent, _: unknown, state: any, info: any) {
        const tracker = state.createTracker(info)
        let value = '<u>'
        value += state.containerPhrasing(node, {
          ...tracker.current(),
          before: value,
          after: '<',
        })
        value += '</u>'
        return value
      },
    },
  })

  // Parse-side transformer: fold `<u>` ... `</u>` html node pairs into a
  // single underline node within each parent's children list.
  return (tree: Root) => {
    visit(tree, (node) => {
      if (!('children' in node) || !Array.isArray((node as Parent).children)) {
        return
      }
      const parent = node as Parent
      const next: Parent['children'] = []
      let i = 0
      while (i < parent.children.length) {
        const child = parent.children[i]
        if (child.type === 'html' && OPEN_TAG.test((child as Html).value)) {
          let close = -1
          for (let j = i + 1; j < parent.children.length; j++) {
            const candidate = parent.children[j]
            if (
              candidate.type === 'html' &&
              CLOSE_TAG.test((candidate as Html).value)
            ) {
              close = j
              break
            }
          }
          if (close > i + 1) {
            const inner = parent.children.slice(i + 1, close)
            next.push({
              type: 'underline',
              children: inner,
            } as unknown as Parent['children'][number])
            i = close + 1
            continue
          }
        }
        next.push(child)
        i++
      }
      parent.children = next
    })
  }
}

export default remarkUnderline
