/**
 * ProseMirror commands of MilkdownEditor's rich-text mode (the Lösung):
 * coloured highlight, page break, table insertion. Plain prosemirror-state
 * (no @milkdown imports), so they run headless in jest against a test
 * schema; MilkdownEditor wires them to its command API.
 */

import type { MarkType, Node as ProseNode } from '@milkdown/prose/model'
import {
  Selection,
  type Command,
  type Transaction,
} from '@milkdown/prose/state'

import {
  isHighlightColor,
  type HighlightColor,
} from '@/lib/markdown/remarkHtmlMarks'

/**
 * Highlight the selection in `color`. With no colour, or the colour the
 * whole selection already has, the highlight is removed (toggle).
 */
export const applyHighlight =
  (type: MarkType, color?: HighlightColor | null): Command =>
  (state, dispatch) => {
    const { from, to, empty } = state.selection
    if (empty) return false
    let sameColor = true
    let any = false
    state.doc.nodesBetween(from, to, (node) => {
      if (!node.isText) return
      const mark = type.isInSet(node.marks)
      if (mark) any = true
      if (!mark || mark.attrs.color !== color) sameColor = false
    })
    const tr = state.tr.removeMark(from, to, type)
    if (color && isHighlightColor(color) && !(any && sameColor)) {
      tr.addMark(from, to, type.create({ color }))
    }
    dispatch?.(tr.scrollIntoView())
    return true
  }

/**
 * Insert top-level blocks at the cursor, as a word processor would: in
 * front of the text after the cursor (splitting the paragraph), else after
 * the cursor's top-level block. `trailing` (an empty paragraph to keep
 * writing in) follows only when no paragraph comes next anyway, because an
 * empty paragraph is stored as `<br />` in the markdown. Returns the
 * insert position. Milkdown's own
 * insertHr / insertTable misplace the block when the cursor ends a
 * paragraph (rule at the end of the document, cursor left behind).
 */
function insertTopLevel(
  tr: Transaction,
  nodes: ProseNode[],
  trailing: ProseNode,
): number {
  const $pos = tr.selection.$from
  const withTrailing = (pos: number) => {
    const next = tr.doc.resolve(pos).nodeAfter
    return next?.isTextblock ? nodes : [...nodes, trailing]
  }
  if ($pos.depth === 0) {
    tr.insert($pos.pos, withTrailing($pos.pos))
    return $pos.pos
  }
  if (
    $pos.depth === 1 &&
    $pos.parent.isTextblock &&
    $pos.parentOffset < $pos.parent.content.size
  ) {
    if ($pos.parentOffset > 0) tr.split($pos.pos)
    const start = tr.selection.$from.before(1)
    tr.insert(start, nodes)
    return start
  }
  const after = $pos.after(1)
  tr.insert(after, withTrailing(after))
  return after
}

/** Page break: a horizontal rule; the cursor continues after it. */
export const insertPageBreak: Command = (state, dispatch) => {
  const { hr, paragraph } = state.schema.nodes
  if (!hr || !paragraph) return false
  if (!dispatch) return true
  const tr = state.tr.deleteSelection()
  const pos = insertTopLevel(tr, [hr.create()], paragraph.create())
  const sel = Selection.findFrom(tr.doc.resolve(pos + 1), 1, true)
  if (sel) tr.setSelection(sel)
  dispatch(tr.scrollIntoView())
  return true
}

/** A GFM table of `row` rows (the first is the header) and `col` columns;
 *  the cursor moves into its first cell. */
export const insertTable =
  ({ row = 3, col = 3 }: { row?: number; col?: number } = {}): Command =>
  (state, dispatch) => {
    const {
      table,
      table_header_row: headerRow,
      table_row: bodyRow,
      table_header: headerCell,
      table_cell: bodyCell,
      paragraph,
    } = state.schema.nodes
    if (!table || !headerRow || !bodyRow || !headerCell || !bodyCell) {
      return false
    }
    if (!dispatch) return true
    const cells = (type: typeof bodyCell) =>
      Array.from({ length: Math.max(1, col) }, () => type.createAndFill()!)
    const rows = Array.from({ length: Math.max(1, row) }, (_, i) =>
      i === 0
        ? headerRow.create(null, cells(headerCell))
        : bodyRow.create(null, cells(bodyCell)),
    )
    const tr = state.tr.deleteSelection()
    const pos = insertTopLevel(
      tr,
      [table.create(null, rows)],
      paragraph.create(),
    )
    const sel = Selection.findFrom(tr.doc.resolve(pos), 1, true)
    if (sel) tr.setSelection(sel)
    dispatch(tr.scrollIntoView())
    return true
  }
