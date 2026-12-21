/**
 * Command surface MilkdownEditor hands to a custom toolbar (the `toolbar`
 * render prop). Kept free of @milkdown imports so toolbars stay testable
 * in jsdom, where the editor itself is replaced by a textarea stand-in.
 */

import type { EditorView } from '@milkdown/prose/view'

export type MilkdownEditorCommand =
  | 'undo'
  | 'redo'
  | 'bold'
  | 'italic'
  | 'underline'
  | 'bulletList'
  | 'orderedList'
  | 'heading' // payload: level 1-6, or 0 to turn the block back into text
  // Rich-text mode only (MilkdownEditor `richText`); no-ops elsewhere.
  | 'superscript'
  | 'highlight' // payload: HighlightColor, or null to remove
  | 'indent' // list item one level deeper
  | 'outdent'
  | 'pageBreak' // horizontal rule, shown as a page break
  | 'insertTable' // payload: { row, col }
  | 'addTableRow'
  | 'addTableColumn'
  | 'deleteTableRow'
  | 'deleteTableColumn'
  | 'deleteTable'

export interface MilkdownEditorApi {
  /** False until the editor instance exists. */
  ready: boolean
  /** The ProseMirror view, or null while loading. */
  getView: () => EditorView | null
  /** Run a formatting/history command and return focus to the editor. */
  run: (command: MilkdownEditorCommand, payload?: unknown) => void
  /** Whether the command would apply at the current selection (undo
   *  depth, list nesting, cursor inside a table). True when unknown. */
  can: (command: MilkdownEditorCommand) => boolean
  /** Insert plain text at the cursor (special characters). */
  insertText: (text: string) => void
  /** Select [from, to) and scroll it into view (search navigation). */
  selectRange: (from: number, to: number) => void
}
