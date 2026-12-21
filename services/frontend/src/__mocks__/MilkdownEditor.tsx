/**
 * Jest stand-in for MilkdownEditor (wired via moduleNameMapper — the real one
 * pulls @milkdown/* ProseMirror packages that neither resolve nor run in
 * jsdom; it is also excluded from coverage as jsdom-untestable).
 *
 * Renders a plain textarea that mirrors the editor's contract: value in,
 * onChange(markdown) out, readOnly respected. Tests drive it with
 * fireEvent.change.
 */

import React from 'react'

import type { MilkdownEditorApi } from '@/components/labeling/annotations/milkdownEditorApi'

/** No-op command API for custom toolbars (state-specific interfaces). */
export const mockMilkdownEditorApi: MilkdownEditorApi = {
  ready: true,
  getView: () => null,
  run: () => {},
  can: () => true,
  insertText: () => {},
  selectRange: () => {},
}

interface MilkdownEditorMockProps {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  minHeight?: number
  className?: string
  showToolbar?: boolean
  readOnly?: boolean
  toolbar?: React.ReactNode | ((api: MilkdownEditorApi) => React.ReactNode)
  frameStyle?: React.CSSProperties
  richText?: boolean
}

export function MilkdownEditor({
  value,
  onChange,
  placeholder,
  readOnly,
  toolbar,
  frameStyle,
}: MilkdownEditorMockProps) {
  return (
    <>
      {typeof toolbar === 'function' ? toolbar(mockMilkdownEditorApi) : toolbar}
      <textarea
        data-testid="milkdown-editor"
        value={value}
        placeholder={placeholder}
        readOnly={readOnly}
        style={frameStyle}
        onChange={(e) => onChange(e.target.value)}
      />
    </>
  )
}

export default MilkdownEditor

// Named exports some callers pull from the real module; harmless stubs.
export const extractHeadingsFromMarkdown = () => []
export const getNextPrefix = () => ''
export const LEGAL_LEVELS: string[] = []
