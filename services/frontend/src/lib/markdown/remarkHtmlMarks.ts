/**
 * remarkHtmlMarks
 *
 * Round-trip support for two more inline HTML marks the rich-text sheet
 * (state-specific exam interfaces) writes into the Lösung markdown,
 * following the same pattern as remarkUnderline:
 *
 *   - `<sup>...</sup>`                      -> `superscript` mdast node
 *   - `<mark data-color="green">...</mark>` -> `highlight` mdast node with
 *     `color` (one of HIGHLIGHT_COLORS; a bare `<mark>` is yellow)
 *
 * On parse, pairs of inline `html` nodes within one parent's children are
 * folded with their content into the synthetic node. On stringify the
 * synthetic nodes are emitted back as literal HTML. Stray or unknown tags
 * stay untouched, so ReactMarkdown (rehype-raw + sanitize) still renders
 * them.
 */

import type { Html, Parent, Root } from 'mdast'
import type { Plugin } from 'unified'
import { visit } from 'unist-util-visit'

export const HIGHLIGHT_COLORS = ['yellow', 'green', 'blue', 'pink'] as const
export type HighlightColor = (typeof HIGHLIGHT_COLORS)[number]
export const DEFAULT_HIGHLIGHT_COLOR: HighlightColor = 'yellow'

export function isHighlightColor(value: unknown): value is HighlightColor {
  return (HIGHLIGHT_COLORS as readonly unknown[]).includes(value)
}

interface MarkSpec {
  type: 'superscript' | 'highlight'
  /** Returns the node props for an opening tag, or null if not ours. */
  open: (html: string) => Record<string, unknown> | null
  close: RegExp
  /** Opening tag for the node's props. */
  openTag: (node: Record<string, unknown>) => string
  closeTag: string
}

const MARK_OPEN = /^<mark(?:\s+data-color\s*=\s*"([a-z]+)")?\s*>$/i

const SPECS: MarkSpec[] = [
  {
    type: 'superscript',
    open: (html) => (/^<sup\s*>$/i.test(html) ? {} : null),
    close: /^<\/sup\s*>$/i,
    openTag: () => '<sup>',
    closeTag: '</sup>',
  },
  {
    type: 'highlight',
    open: (html) => {
      const match = MARK_OPEN.exec(html)
      if (!match) return null
      const color = match[1]?.toLowerCase()
      if (color !== undefined && !isHighlightColor(color)) return null
      return { color: color ?? DEFAULT_HIGHLIGHT_COLOR }
    },
    close: /^<\/mark\s*>$/i,
    openTag: (node) => {
      const color = isHighlightColor(node.color)
        ? node.color
        : DEFAULT_HIGHLIGHT_COLOR
      return `<mark data-color="${color}">`
    },
    closeTag: '</mark>',
  },
]

const remarkHtmlMarks: Plugin<[], Root> = function () {
  const data = this.data() as Record<string, unknown>
  const toMarkdownExtensions =
    (data.toMarkdownExtensions as unknown[] | undefined) ??
    (data.toMarkdownExtensions = [])

  const handlers: Record<string, unknown> = {}
  for (const spec of SPECS) {
    handlers[spec.type] = (
      node: Parent & Record<string, unknown>,
      _: unknown,
      state: any,
      info: any,
    ) => {
      const tracker = state.createTracker(info)
      let value = spec.openTag(node)
      value += state.containerPhrasing(node, {
        ...tracker.current(),
        before: value,
        after: '<',
      })
      value += spec.closeTag
      return value
    }
  }
  ;(toMarkdownExtensions as unknown[]).push({ handlers })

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
        if (child.type === 'html') {
          const html = (child as Html).value
          let folded = false
          for (const spec of SPECS) {
            const props = spec.open(html)
            if (!props) continue
            let close = -1
            for (let j = i + 1; j < parent.children.length; j++) {
              const candidate = parent.children[j]
              if (
                candidate.type === 'html' &&
                spec.close.test((candidate as Html).value)
              ) {
                close = j
                break
              }
            }
            if (close > i + 1) {
              next.push({
                type: spec.type,
                ...props,
                children: parent.children.slice(i + 1, close),
              } as unknown as Parent['children'][number])
              i = close + 1
              folded = true
            }
            break
          }
          if (folded) continue
        }
        next.push(child)
        i++
      }
      parent.children = next
    })
  }
}

export default remarkHtmlMarks
