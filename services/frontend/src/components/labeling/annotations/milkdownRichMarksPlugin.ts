/**
 * Highlight and superscript marks for MilkdownEditor's rich-text mode
 * (the Lösung). Like underline they have no CommonMark syntax and
 * round-trip as inline HTML through remarkHtmlMarks:
 * `<mark data-color="...">` and `<sup>`. Milkdown glue only; the
 * ProseMirror commands live in richTextCommands.ts.
 */

import { toggleMark } from '@milkdown/prose/commands'
import { $command, $markSchema } from '@milkdown/utils'

import { applyHighlight } from '@/components/labeling/annotations/richTextCommands'
import {
  DEFAULT_HIGHLIGHT_COLOR,
  isHighlightColor,
  type HighlightColor,
} from '@/lib/markdown/remarkHtmlMarks'

export const highlightSchema = $markSchema('highlight', () => ({
  attrs: { color: { default: DEFAULT_HIGHLIGHT_COLOR } },
  parseDOM: [
    {
      tag: 'mark',
      getAttrs: (dom) => {
        const color = (dom as HTMLElement).getAttribute('data-color')
        return {
          color: isHighlightColor(color) ? color : DEFAULT_HIGHLIGHT_COLOR,
        }
      },
    },
  ],
  toDOM: (mark) => ['mark', { 'data-color': mark.attrs.color }, 0],
  parseMarkdown: {
    match: (node) => node.type === 'highlight',
    runner: (state, node, markType) => {
      state.openMark(markType, {
        color: isHighlightColor(node.color)
          ? node.color
          : DEFAULT_HIGHLIGHT_COLOR,
      })
      state.next(node.children)
      state.closeMark(markType)
    },
  },
  toMarkdown: {
    match: (mark) => mark.type.name === 'highlight',
    runner: (state, mark) => {
      state.withMark(mark, 'highlight', undefined, { color: mark.attrs.color })
    },
  },
}))

/** Highlight the selection in a colour, or remove it (see applyHighlight). */
export const setHighlightCommand = $command(
  'SetHighlight',
  (ctx) => (color?: HighlightColor | null) =>
    applyHighlight(highlightSchema.type(ctx), color),
)

export const superscriptSchema = $markSchema('superscript', () => ({
  parseDOM: [{ tag: 'sup' }],
  toDOM: () => ['sup', 0],
  parseMarkdown: {
    match: (node) => node.type === 'superscript',
    runner: (state, node, markType) => {
      state.openMark(markType)
      state.next(node.children)
      state.closeMark(markType)
    },
  },
  toMarkdown: {
    match: (mark) => mark.type.name === 'superscript',
    runner: (state, mark) => {
      state.withMark(mark, 'superscript')
    },
  },
}))

export const toggleSuperscriptCommand = $command(
  'ToggleSuperscript',
  (ctx) => () => toggleMark(superscriptSchema.type(ctx)),
)
