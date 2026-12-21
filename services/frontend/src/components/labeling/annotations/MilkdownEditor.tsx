/**
 * MilkdownEditor Component
 *
 * WYSIWYG markdown editor using Milkdown with custom Tailwind styling.
 * Renders styled markdown as you type (true WYSIWYG experience).
 *
 * Issue #1041: Gliederung and Loesung annotation fields
 */

'use client'

import { useI18n } from '@/contexts/I18nContext'
import { ChevronDownIcon, ChevronUpIcon } from '@heroicons/react/20/solid'
import {
  defaultValueCtx,
  Editor,
  editorViewCtx,
  editorViewOptionsCtx,
  remarkPluginsCtx,
  remarkStringifyOptionsCtx,
  rootCtx,
  serializerCtx,
} from '@milkdown/core'
import { history, redoCommand, undoCommand } from '@milkdown/plugin-history'
import {
  commonmark,
  liftListItemCommand,
  sinkListItemCommand,
  toggleEmphasisCommand,
  toggleStrongCommand,
  wrapInBulletListCommand,
  wrapInHeadingCommand,
  wrapInOrderedListCommand,
} from '@milkdown/preset-commonmark'
import { gfm } from '@milkdown/preset-gfm'
import { redo, undo } from '@milkdown/prose/history'
import { liftListItem, sinkListItem } from '@milkdown/prose/schema-list'
import type { Command, EditorState } from '@milkdown/prose/state'
import {
  addColumnAfter,
  addRowAfter,
  deleteColumn,
  deleteRow,
  deleteTable,
  isInTable,
} from '@milkdown/prose/tables'
import {
  Milkdown,
  MilkdownProvider,
  useEditor,
  useInstance,
} from '@milkdown/react'
import { $prose, callCommand, replaceAll } from '@milkdown/utils'
import { TextSelection } from 'prosemirror-state'
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  type CSSProperties,
  type ReactNode,
} from 'react'

import { markdownChangePlugin } from '@/components/labeling/annotations/markdownChangePlugin'
import type {
  MilkdownEditorApi,
  MilkdownEditorCommand,
} from '@/components/labeling/annotations/milkdownEditorApi'
import { editorStyles } from '@/components/labeling/annotations/milkdownEditorStyles'
import {
  highlightSchema,
  setHighlightCommand,
  superscriptSchema,
  toggleSuperscriptCommand,
} from '@/components/labeling/annotations/milkdownRichMarksPlugin'
import {
  toggleUnderlineCommand,
  underlineKeymap,
  underlineSchema,
} from '@/components/labeling/annotations/milkdownUnderlinePlugin'
import { keepPastedListLabels } from '@/components/labeling/annotations/pastedListLabels'
import {
  insertPageBreak,
  insertTable,
} from '@/components/labeling/annotations/richTextCommands'
import remarkDoubleAngles, {
  doubleAngleTextHandler,
} from '@/lib/markdown/remarkDoubleAngles'
import remarkHtmlMarks from '@/lib/markdown/remarkHtmlMarks'
import remarkUnderline from '@/lib/markdown/remarkUnderline'
import {
  extractHeadingsFromMarkdown,
  getNextPrefix,
  LEGAL_LEVELS,
} from '@/lib/utils/legalHeadingUtils'

interface MilkdownEditorProps {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  minHeight?: number
  className?: string
  showToolbar?: boolean
  readOnly?: boolean
  /** Replaces the built-in toolbar (state-specific interfaces). A function
   *  receives the editor's command API. */
  toolbar?: ReactNode | ((api: MilkdownEditorApi) => ReactNode)
  /** Drop the default bordered card chrome around the editor. */
  bare?: boolean
  /** Optional frame around the editable area (e.g. a page sheet). */
  frameClassName?: string
  frameStyle?: CSSProperties
  /** Rich-text mode for the Lösung (every Lösung editor sets it, so text
   *  written in one exam interface survives editing in another): GFM
   *  tables, highlight and superscript marks, page breaks. Off by default,
   *  so other fields parse and serialize exactly as before. */
  richText?: boolean
}

interface EditorComponentProps {
  value: string
  onChange: (value: string) => void
  showToolbar?: boolean
  readOnly?: boolean
  toolbar?: ReactNode | ((api: MilkdownEditorApi) => ReactNode)
  frameClassName?: string
  frameStyle?: CSSProperties
  richText?: boolean
}

const COMMAND_KEYS: Partial<Record<MilkdownEditorCommand, { key: any }>> = {
  undo: undoCommand,
  redo: redoCommand,
  bold: toggleStrongCommand,
  italic: toggleEmphasisCommand,
  underline: toggleUnderlineCommand,
  bulletList: wrapInBulletListCommand,
  orderedList: wrapInOrderedListCommand,
  heading: wrapInHeadingCommand,
  superscript: toggleSuperscriptCommand,
  highlight: setHighlightCommand,
  indent: sinkListItemCommand,
  outdent: liftListItemCommand,
}

/** Table editing and page breaks run ProseMirror commands on the view. */
const PROSE_COMMANDS: Partial<
  Record<MilkdownEditorCommand, (payload?: any) => Command>
> = {
  pageBreak: () => insertPageBreak,
  insertTable: (payload) => insertTable(payload),
  addTableRow: () => addRowAfter,
  addTableColumn: () => addColumnAfter,
  deleteTableRow: () => deleteRow,
  deleteTableColumn: () => deleteColumn,
  deleteTable: () => deleteTable,
}

const listItem = (state: EditorState) => state.schema.nodes.list_item
/** Dry runs for MilkdownEditorApi.can (no dispatch). */
const CAN_RUN: Partial<
  Record<MilkdownEditorCommand, (state: EditorState) => boolean>
> = {
  undo: (state) => undo(state),
  redo: (state) => redo(state),
  indent: (state) => !!listItem(state) && sinkListItem(listItem(state))(state),
  outdent: (state) => !!listItem(state) && liftListItem(listItem(state))(state),
  addTableRow: isInTable,
  addTableColumn: isInTable,
  deleteTableRow: isInTable,
  deleteTableColumn: isInTable,
  deleteTable: isInTable,
}

// Toolbar component that uses the editor instance
interface EditorToolbarProps {
  onInsertHeading: (mdLevel: number, prefix: string, text: string) => void
  onPromote: () => void
  onDemote: () => void
  onBulletList: () => void
  onOrderedList: () => void
}

function EditorToolbar({
  onInsertHeading,
  onPromote,
  onDemote,
  onBulletList,
  onOrderedList,
}: EditorToolbarProps) {
  const { t } = useI18n()
  const [loading, getEditor] = useInstance()

  const handleLegalLevel = useCallback(
    (legalLevel: number) => {
      if (loading) return
      const editor = getEditor()
      if (!editor) return

      const view = editor.ctx.get(editorViewCtx)

      // CRITICAL: Get fresh markdown directly from the editor, not from React state
      // React state can be stale during rapid button clicks
      const serializer = editor.ctx.get(serializerCtx)
      const freshMarkdown = serializer(view.state.doc)

      const levelDef = LEGAL_LEVELS.find((l) => l.level === legalLevel)
      if (!levelDef) return

      // Since we always append at the end, the insertion line is AFTER all existing content
      // Count the lines in the markdown to determine the insertion position
      const lines = freshMarkdown.split('\n')
      const insertionLine = lines.length // Insert after all existing lines

      const prefix = getNextPrefix(legalLevel, freshMarkdown, insertionLine)
      onInsertHeading(levelDef.mdLevel, prefix, '')
    },
    [loading, getEditor, onInsertHeading],
  )

  const handleBold = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (editor) {
      editor.action(callCommand(toggleStrongCommand.key))
      editor.ctx.get(editorViewCtx).focus()
    }
  }, [loading, getEditor])

  const handleItalic = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (editor) {
      editor.action(callCommand(toggleEmphasisCommand.key))
      editor.ctx.get(editorViewCtx).focus()
    }
  }, [loading, getEditor])

  const handleUnderline = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (editor) {
      editor.action(callCommand(toggleUnderlineCommand.key))
      editor.ctx.get(editorViewCtx).focus()
    }
  }, [loading, getEditor])

  return (
    <div className="flex shrink-0 flex-wrap items-center gap-1 border-b border-zinc-200 bg-zinc-50 px-2 py-1.5 dark:border-zinc-700 dark:bg-zinc-800">
      {/* Legal outline level buttons */}
      <div className="flex items-center gap-0.5 border-r border-zinc-300 pr-2 dark:border-zinc-600">
        {LEGAL_LEVELS.map((level) => (
          <button
            key={level.level}
            type="button"
            onClick={() => handleLegalLevel(level.level)}
            className="rounded px-1.5 py-1 text-xs font-medium text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
            title={`${t('labeling.milkdown.level')} ${level.level}: ${level.prefix}`}
          >
            {level.prefix}
          </button>
        ))}
      </div>

      {/* Promote/Demote buttons */}
      <div className="flex items-center gap-0.5 border-r border-zinc-300 pr-2 dark:border-zinc-600">
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={onPromote}
          className="flex items-center rounded px-1.5 py-1 text-xs text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.promoteLevel')}
        >
          <ChevronUpIcon className="h-4 w-4" />
        </button>
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={onDemote}
          className="flex items-center rounded px-1.5 py-1 text-xs text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.demoteLevel')}
        >
          <ChevronDownIcon className="h-4 w-4" />
        </button>
      </div>

      {/* Text formatting */}
      <div className="flex items-center gap-0.5 border-r border-zinc-300 pr-2 dark:border-zinc-600">
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={handleBold}
          className="rounded px-2 py-1 text-sm font-bold text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.bold')}
        >
          B
        </button>
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={handleItalic}
          className="rounded px-2 py-1 text-sm text-zinc-600 italic hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.italic')}
        >
          I
        </button>
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={handleUnderline}
          className="rounded px-2 py-1 text-sm text-zinc-600 underline hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.underline')}
        >
          U
        </button>
      </div>

      {/* List formatting */}
      <div className="flex items-center gap-0.5">
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={onBulletList}
          className="rounded px-1.5 py-1 text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.bulletList')}
        >
          <svg
            className="h-4 w-4"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
          >
            <line x1="9" y1="6" x2="20" y2="6" />
            <line x1="9" y1="12" x2="20" y2="12" />
            <line x1="9" y1="18" x2="20" y2="18" />
            <circle cx="5" cy="6" r="1.5" fill="currentColor" stroke="none" />
            <circle cx="5" cy="12" r="1.5" fill="currentColor" stroke="none" />
            <circle cx="5" cy="18" r="1.5" fill="currentColor" stroke="none" />
          </svg>
        </button>
        <button
          type="button"
          onMouseDown={(e) => e.preventDefault()}
          onClick={onOrderedList}
          className="rounded px-1.5 py-1 text-zinc-600 hover:bg-zinc-200 dark:text-zinc-400 dark:hover:bg-zinc-700"
          title={t('labeling.milkdown.orderedList')}
        >
          <svg
            className="h-4 w-4"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
          >
            <line x1="10" y1="6" x2="20" y2="6" />
            <line x1="10" y1="12" x2="20" y2="12" />
            <line x1="10" y1="18" x2="20" y2="18" />
            <text
              x="4"
              y="8"
              fontSize="7"
              fill="currentColor"
              stroke="none"
              fontFamily="sans-serif"
            >
              1
            </text>
            <text
              x="4"
              y="14"
              fontSize="7"
              fill="currentColor"
              stroke="none"
              fontFamily="sans-serif"
            >
              2
            </text>
            <text
              x="4"
              y="20"
              fontSize="7"
              fill="currentColor"
              stroke="none"
              fontFamily="sans-serif"
            >
              3
            </text>
          </svg>
        </button>
      </div>
    </div>
  )
}

function EditorComponent({
  value,
  onChange,
  showToolbar,
  readOnly,
  toolbar,
  frameClassName,
  frameStyle,
  richText = false,
}: EditorComponentProps) {
  const { t } = useI18n()
  const onChangeRef = useRef(onChange)

  // Keep ref in sync with prop
  useEffect(() => {
    onChangeRef.current = onChange
  }, [onChange])

  // Store the initial value in a ref to prevent useEditor from recreating on every keystroke
  const initialValueRef = useRef(value)
  const [loading, getEditor] = useInstance()

  // Track whether a value change originated from inside the editor (typing, toolbar)
  const isFromEditorRef = useRef(false)
  // Track the last value we emitted to parent, to detect external changes
  const lastEmittedValueRef = useRef(value)
  // Store external values that arrive before editor is ready
  const pendingExternalValueRef = useRef<string | null>(null)

  useEditor(
    (root) => {
      const editor = Editor.make()
        .config((ctx) => {
          ctx.set(rootCtx, root)
          ctx.set(defaultValueCtx, initialValueRef.current)
          ctx.update(editorViewOptionsCtx, (prev) => ({
            ...prev,
            transformPastedHTML: keepPastedListLabels,
            ...(readOnly ? { editable: () => false } : {}),
          }))

          // Milkdown supplies its own text handler, which takes precedence
          // over remark extensions. Preserve its whitespace behavior too.
          ctx.update(remarkStringifyOptionsCtx, (prev) => ({
            ...prev,
            handlers: {
              ...prev.handlers,
              text: doubleAngleTextHandler(prev.handlers?.text),
            },
          }))
          ctx.update(remarkPluginsCtx, (prev) => [
            ...prev,
            { plugin: remarkDoubleAngles, options: {} },
            { plugin: remarkUnderline, options: {} },
            ...(richText ? [{ plugin: remarkHtmlMarks, options: {} }] : []),
          ])
        })
        .use(commonmark)
        .use(underlineSchema)
        .use(toggleUnderlineCommand)
        .use(underlineKeymap)
        .use(history as any)
        .use(
          $prose((ctx) =>
            markdownChangePlugin(
              (doc) => ctx.get(serializerCtx)(doc),
              (markdown) => {
                isFromEditorRef.current = true
                lastEmittedValueRef.current = markdown
                onChangeRef.current(markdown)
              },
            ),
          ),
        )
      if (richText) {
        editor
          .use(gfm)
          .use(highlightSchema)
          .use(setHighlightCommand)
          .use(superscriptSchema)
          .use(toggleSuperscriptCommand)
      }
      return editor
    },
    [], // Empty deps - only create editor once per mount
  )

  // Handle external value changes (e.g., heading sync from another field) via replaceAll
  // instead of destroying and recreating the editor
  useEffect(() => {
    // Skip changes that originated from our own editor
    if (isFromEditorRef.current) {
      isFromEditorRef.current = false
      return
    }

    // Use trimEnd() normalization because Milkdown's serializer may add/remove trailing whitespace
    if (value.trimEnd() !== lastEmittedValueRef.current.trimEnd()) {
      if (loading) {
        // Editor not ready yet - store for later
        pendingExternalValueRef.current = value
        return
      }
      const editor = getEditor()
      if (editor) {
        lastEmittedValueRef.current = value
        editor.action(replaceAll(value))
      }
    }
  }, [value, loading, getEditor])

  // Apply pending external value once editor is ready
  useEffect(() => {
    if (!loading && pendingExternalValueRef.current !== null) {
      const editor = getEditor()
      if (editor) {
        const pending = pendingExternalValueRef.current
        pendingExternalValueRef.current = null
        lastEmittedValueRef.current = pending
        editor.action(replaceAll(pending))
      }
    }
  }, [loading, getEditor])

  // The editor is created once, so a later readOnly change (a state
  // interface's pause, for one) is applied to the live view.
  useEffect(() => {
    if (loading) return
    try {
      getEditor()
        ?.ctx.get(editorViewCtx)
        .setProps({ editable: () => !readOnly })
    } catch {
      /* editor torn down */
    }
  }, [loading, getEditor, readOnly])

  // Insert a heading at the current cursor position or convert selected text
  const handleInsertHeading = useCallback(
    (mdLevel: number, prefix: string, text: string) => {
      if (loading) return
      const editor = getEditor()
      if (!editor) return

      const view = editor.ctx.get(editorViewCtx)
      const { from, to } = view.state.selection
      const hasSelection = from !== to

      // Get selected text if any
      const selectedText = hasSelection
        ? view.state.doc.textBetween(from, to, ' ')
        : ''

      // Use selected text or default placeholder
      const headingTitle =
        selectedText.trim() || text || t('labeling.milkdown.heading')

      // Create the heading markdown
      const hashes = '#'.repeat(mdLevel)
      const headingText = `${hashes} ${prefix} ${headingTitle}`

      // CRITICAL: Get fresh markdown directly from the editor, not from React state
      // React state can be stale during rapid operations
      const serializer = editor.ctx.get(serializerCtx)
      const freshMarkdown = serializer(view.state.doc)

      let newMarkdown: string

      if (freshMarkdown.trim() === '') {
        // Empty document - just set the heading
        newMarkdown = headingText + '\n'
      } else if (hasSelection) {
        // With selection - replace selected content with heading
        // Work with the fresh markdown string directly
        const lines = freshMarkdown.split('\n')

        // Find which line contains the selection start by mapping position
        // For simplicity with selection, just replace at the beginning
        const selectedContent = selectedText.trim() || headingTitle
        newMarkdown = `${hashes} ${prefix} ${selectedContent}\n\n${freshMarkdown}`
      } else {
        // No selection - ALWAYS append new heading at the end
        // This is the most intuitive behavior when clicking toolbar buttons
        // The prefix is already calculated based on ALL existing headings
        const trimmed = freshMarkdown.trimEnd()
        newMarkdown = trimmed + '\n\n' + headingText + '\n'
      }

      // Update markdown using replaceAll to avoid full remount
      isFromEditorRef.current = true
      lastEmittedValueRef.current = newMarkdown
      onChangeRef.current(newMarkdown)
      editor.action(replaceAll(newMarkdown))

      // Position cursor at the END of the document after insertion
      // This ensures that subsequent heading additions are always appended
      // Using ProseMirror's position system (not markdown character positions)
      setTimeout(() => {
        try {
          const newView = editor.ctx.get(editorViewCtx)
          // Position at the end of the last block node
          const endPos = newView.state.doc.content.size - 1
          const tr = newView.state.tr.setSelection(
            TextSelection.create(newView.state.doc, Math.max(1, endPos)),
          )
          newView.dispatch(tr)
          newView.focus()
        } catch (e) {
          // Cursor restoration failed, not critical
        }
      }, 50)
    },
    [loading, getEditor, t],
  )

  // Promote current heading (move up one level)
  const handlePromote = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (!editor) return

    const view = editor.ctx.get(editorViewCtx)
    const { from } = view.state.selection

    // CRITICAL: Get fresh markdown directly from the editor, not from React state
    const serializer = editor.ctx.get(serializerCtx)
    const freshMarkdown = serializer(view.state.doc)

    // Find which heading the cursor is in by counting nodes in ProseMirror
    let currentLineIndex = -1
    let nodeIndex = 0
    view.state.doc.descendants((node, pos) => {
      if (node.type.name === 'heading') {
        if (pos <= from && from <= pos + node.nodeSize) {
          currentLineIndex = nodeIndex
          return false // stop iteration
        }
        nodeIndex++
      }
      return true
    })

    // If not found in a heading, try to find by line in markdown
    const lines = freshMarkdown.split('\n')
    if (currentLineIndex === -1) {
      // Fallback: find first heading line
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].match(/^#{1,6}\s+/)) {
          currentLineIndex = i
          break
        }
      }
    } else {
      // Convert node index to line index (headings may not be contiguous lines)
      let headingCount = 0
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].match(/^#{1,6}\s+/)) {
          if (headingCount === currentLineIndex) {
            currentLineIndex = i
            break
          }
          headingCount++
        }
      }
    }

    if (currentLineIndex < 0 || currentLineIndex >= lines.length) return

    const currentLine = lines[currentLineIndex]
    const headingMatch = currentLine.match(/^(#{1,6})\s+(.+)$/)

    if (headingMatch) {
      const content = headingMatch[2]

      // Find the current legal level from the prefix
      const prefixMatch = content.match(
        /^([ABCDEFGHJKLMNOPQRSTUWYZ]\.|[IVXLCDM]+\.|[0-9]+\.|[a-z]\)|[a-z]{2}\)|\(\d+\))\s*/,
      )

      if (prefixMatch) {
        const oldPrefix = prefixMatch[1]
        const textAfterPrefix = content.slice(prefixMatch[0].length)

        // Find current level
        let currentLegalLevel = 0
        if (oldPrefix.match(/^[ABCDEFGHJKLMNOPQRSTUWYZ]\.$/))
          currentLegalLevel = 1
        else if (oldPrefix.match(/^[IVXLCDM]+\.$/)) currentLegalLevel = 2
        else if (oldPrefix.match(/^[0-9]+\.$/)) currentLegalLevel = 3
        else if (
          oldPrefix.match(/^[a-z]\)$/) &&
          !oldPrefix.match(/^[a-z]{2}\)$/)
        )
          currentLegalLevel = 4
        else if (oldPrefix.match(/^[a-z]{2}\)$/)) currentLegalLevel = 5
        else if (oldPrefix.match(/^\(\d+\)$/)) currentLegalLevel = 6

        if (currentLegalLevel > 1) {
          const newLegalLevel = currentLegalLevel - 1
          const newLevelDef = LEGAL_LEVELS.find(
            (l) => l.level === newLegalLevel,
          )

          if (newLevelDef) {
            const newPrefix = getNextPrefix(
              newLegalLevel,
              freshMarkdown,
              currentLineIndex,
            )
            const newHashes = '#'.repeat(newLevelDef.mdLevel)
            lines[currentLineIndex] =
              `${newHashes} ${newPrefix} ${textAfterPrefix}`

            const newMarkdown = lines.join('\n')
            isFromEditorRef.current = true
            lastEmittedValueRef.current = newMarkdown
            onChangeRef.current(newMarkdown)
            editor.action(replaceAll(newMarkdown))
          }
        }
      }
    }
    // Restore focus after toolbar action
    view.focus()
  }, [loading, getEditor])

  // Demote current heading (move down one level)
  const handleDemote = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (!editor) return

    const view = editor.ctx.get(editorViewCtx)
    const { from } = view.state.selection

    // CRITICAL: Get fresh markdown directly from the editor, not from React state
    const serializer = editor.ctx.get(serializerCtx)
    const freshMarkdown = serializer(view.state.doc)

    // Find which heading the cursor is in by counting nodes in ProseMirror
    let currentLineIndex = -1
    let nodeIndex = 0
    view.state.doc.descendants((node, pos) => {
      if (node.type.name === 'heading') {
        if (pos <= from && from <= pos + node.nodeSize) {
          currentLineIndex = nodeIndex
          return false // stop iteration
        }
        nodeIndex++
      }
      return true
    })

    // If not found in a heading, try to find by line in markdown
    const lines = freshMarkdown.split('\n')
    if (currentLineIndex === -1) {
      // Fallback: find first heading line
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].match(/^#{1,6}\s+/)) {
          currentLineIndex = i
          break
        }
      }
    } else {
      // Convert node index to line index (headings may not be contiguous lines)
      let headingCount = 0
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].match(/^#{1,6}\s+/)) {
          if (headingCount === currentLineIndex) {
            currentLineIndex = i
            break
          }
          headingCount++
        }
      }
    }

    if (currentLineIndex < 0 || currentLineIndex >= lines.length) return

    const currentLine = lines[currentLineIndex]
    const headingMatch = currentLine.match(/^(#{1,6})\s+(.+)$/)

    if (headingMatch) {
      const content = headingMatch[2]

      // Find the current legal level from the prefix
      const prefixMatch = content.match(
        /^([ABCDEFGHJKLMNOPQRSTUWYZ]\.|[IVXLCDM]+\.|[0-9]+\.|[a-z]\)|[a-z]{2}\)|\(\d+\))\s*/,
      )

      if (prefixMatch) {
        const oldPrefix = prefixMatch[1]
        const textAfterPrefix = content.slice(prefixMatch[0].length)

        // Find current level
        let currentLegalLevel = 0
        if (oldPrefix.match(/^[ABCDEFGHJKLMNOPQRSTUWYZ]\.$/))
          currentLegalLevel = 1
        else if (oldPrefix.match(/^[IVXLCDM]+\.$/)) currentLegalLevel = 2
        else if (oldPrefix.match(/^[0-9]+\.$/)) currentLegalLevel = 3
        else if (
          oldPrefix.match(/^[a-z]\)$/) &&
          !oldPrefix.match(/^[a-z]{2}\)$/)
        )
          currentLegalLevel = 4
        else if (oldPrefix.match(/^[a-z]{2}\)$/)) currentLegalLevel = 5
        else if (oldPrefix.match(/^\(\d+\)$/)) currentLegalLevel = 6

        if (currentLegalLevel > 0 && currentLegalLevel < 6) {
          const newLegalLevel = currentLegalLevel + 1
          const newLevelDef = LEGAL_LEVELS.find(
            (l) => l.level === newLegalLevel,
          )

          if (newLevelDef) {
            const newPrefix = getNextPrefix(
              newLegalLevel,
              freshMarkdown,
              currentLineIndex,
            )
            const newHashes = '#'.repeat(newLevelDef.mdLevel)
            lines[currentLineIndex] =
              `${newHashes} ${newPrefix} ${textAfterPrefix}`

            const newMarkdown = lines.join('\n')
            isFromEditorRef.current = true
            lastEmittedValueRef.current = newMarkdown
            onChangeRef.current(newMarkdown)
            editor.action(replaceAll(newMarkdown))
          }
        }
      }
    }
    // Restore focus after toolbar action
    view.focus()
  }, [loading, getEditor])

  // Convert current line to bullet list
  const handleBulletList = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (!editor) return

    const view = editor.ctx.get(editorViewCtx)
    const { from } = view.state.selection

    // Check if we're in a heading by looking at the current line in markdown
    const lines = editor.ctx.get(serializerCtx)(view.state.doc).split('\n')
    let charCount = 0
    let currentLineIndex = 0

    for (let i = 0; i < lines.length; i++) {
      if (charCount + lines[i].length >= from) {
        currentLineIndex = i
        break
      }
      charCount += lines[i].length + 1
    }

    const currentLine = lines[currentLineIndex]
    const headingMatch = currentLine.match(/^#{1,6}\s+(.+)$/)

    if (headingMatch) {
      // Current line is a heading - convert it to a bullet list item
      const headingContent = headingMatch[1]
      lines[currentLineIndex] = `- ${headingContent}`
      const newMarkdown = lines.join('\n')
      isFromEditorRef.current = true
      lastEmittedValueRef.current = newMarkdown
      onChangeRef.current(newMarkdown)
      editor.action(replaceAll(newMarkdown))
    } else {
      // Not a heading - use standard command
      editor.action(callCommand(wrapInBulletListCommand.key))
    }
    view.focus()
  }, [loading, getEditor])

  // Convert current line to ordered list
  const handleOrderedList = useCallback(() => {
    if (loading) return
    const editor = getEditor()
    if (!editor) return

    const view = editor.ctx.get(editorViewCtx)
    const { from } = view.state.selection

    // Check if we're in a heading by looking at the current line in markdown
    const lines = editor.ctx.get(serializerCtx)(view.state.doc).split('\n')
    let charCount = 0
    let currentLineIndex = 0

    for (let i = 0; i < lines.length; i++) {
      if (charCount + lines[i].length >= from) {
        currentLineIndex = i
        break
      }
      charCount += lines[i].length + 1
    }

    const currentLine = lines[currentLineIndex]
    const headingMatch = currentLine.match(/^#{1,6}\s+(.+)$/)

    if (headingMatch) {
      // Current line is a heading - convert it to a numbered list item
      const headingContent = headingMatch[1]
      lines[currentLineIndex] = `1. ${headingContent}`
      const newMarkdown = lines.join('\n')
      isFromEditorRef.current = true
      lastEmittedValueRef.current = newMarkdown
      onChangeRef.current(newMarkdown)
      editor.action(replaceAll(newMarkdown))
    } else {
      // Not a heading - use standard command
      editor.action(callCommand(wrapInOrderedListCommand.key))
    }
    view.focus()
  }, [loading, getEditor])

  const editorApi = useMemo<MilkdownEditorApi>(() => {
    const getView = () => {
      if (loading) return null
      try {
        return getEditor()?.ctx.get(editorViewCtx) ?? null
      } catch {
        return null
      }
    }
    return {
      ready: !loading,
      getView,
      run: (command, payload) => {
        if (loading || readOnly) return
        const editor = getEditor()
        if (!editor) return
        try {
          const prose = PROSE_COMMANDS[command]
          const view = getView()
          if (prose) {
            if (view) prose(payload)(view.state, view.dispatch)
          } else if (COMMAND_KEYS[command]) {
            editor.action(callCommand(COMMAND_KEYS[command].key, payload))
          }
        } catch {
          // Rich-text commands are not registered outside richText mode.
        }
        getView()?.focus()
      },
      can: (command) => {
        const view = getView()
        if (!view) return false
        const check = CAN_RUN[command]
        try {
          return check ? check(view.state) : true
        } catch {
          return false
        }
      },
      insertText: (text) => {
        const view = getView()
        if (!view || readOnly || !text) return
        view.dispatch(view.state.tr.insertText(text).scrollIntoView())
        view.focus()
      },
      selectRange: (from, to) => {
        const view = getView()
        if (!view) return
        try {
          view.dispatch(
            view.state.tr
              .setSelection(TextSelection.create(view.state.doc, from, to))
              .scrollIntoView(),
          )
        } catch {
          /* stale range after an edit */
        }
      },
    }
  }, [loading, getEditor, readOnly])

  if (toolbar !== undefined || frameClassName || frameStyle) {
    return (
      <>
        {typeof toolbar === 'function' ? toolbar(editorApi) : toolbar}
        <div className={frameClassName} style={frameStyle}>
          <Milkdown />
        </div>
      </>
    )
  }

  return (
    <>
      {showToolbar && (
        <EditorToolbar
          onInsertHeading={handleInsertHeading}
          onPromote={handlePromote}
          onDemote={handleDemote}
          onBulletList={handleBulletList}
          onOrderedList={handleOrderedList}
        />
      )}
      <Milkdown />
    </>
  )
}

export function MilkdownEditor({
  value,
  onChange,
  placeholder,
  minHeight = 200,
  className = '',
  showToolbar = false,
  readOnly = false,
  toolbar,
  bare = false,
  frameClassName,
  frameStyle,
  richText = false,
}: MilkdownEditorProps) {
  return (
    <div
      className={
        bare
          ? `milkdown-wrapper flex flex-col ${className}`
          : // eslint-disable-next-line no-restricted-syntax -- frame of the rich text editor surface, with the editor's focus ring
            `milkdown-wrapper flex flex-col overflow-hidden rounded-lg border border-zinc-200 bg-white focus-within:ring-2 focus-within:ring-emerald-500 focus-within:ring-offset-1 dark:border-zinc-700 dark:bg-zinc-900 dark:focus-within:ring-offset-zinc-900 ${className}`
      }
      style={{ '--editor-min-height': `${minHeight}px` } as React.CSSProperties}
    >
      <style>{editorStyles}</style>
      <MilkdownProvider>
        <EditorComponent
          value={value}
          onChange={onChange}
          showToolbar={showToolbar && !readOnly}
          readOnly={readOnly}
          toolbar={toolbar}
          frameClassName={frameClassName}
          frameStyle={frameStyle}
          richText={richText}
        />
      </MilkdownProvider>
    </div>
  )
}

export default MilkdownEditor

// Export utility functions for testing
export { extractHeadingsFromMarkdown, getNextPrefix, LEGAL_LEVELS }
