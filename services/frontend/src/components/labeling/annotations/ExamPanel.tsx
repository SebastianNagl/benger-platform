/**
 * ExamPanel — shared chrome for the modern layout's side panels (Angabe /
 * Notizen / Gliederung panel variants render their editor inside it).
 *
 * Registers the field's bookmark metadata with ExamLayoutContext on mount
 * (the rail renders a tab even while this renders hidden), keeps the panel
 * body mounted once it has been opened (minimize hides, never unmounts — a
 * Milkdown instance survives collapse), and owns the focus-scoped Ctrl/Cmd+S
 * for its field.
 */

'use client'

import { useI18n } from '@/contexts/I18nContext'
import {
  ChevronDoubleLeftIcon,
  ChevronDoubleRightIcon,
} from '@heroicons/react/24/outline'
import React, { useCallback, useEffect, useState } from 'react'

import {
  useExamLayoutSafe,
  type ExamPanelRole,
  type PanelSide,
} from '@/components/labeling/annotations/ExamLayoutContext'
import { BOOKMARK_TAB_CLASSES } from '@/components/labeling/annotations/ExamPanelRail'

/** Static per-role header-dot colors — literal strings only. */
const ROLE_DOT_CLASSES: Record<ExamPanelRole, string> = {
  angabe: 'bg-amber-400',
  notizen: 'bg-sky-400',
  gliederung: 'bg-violet-400',
  tool: 'bg-emerald-400',
}

interface ExamPanelProps {
  name: string
  role: ExamPanelRole
  label: string
  side: PanelSide
  /** Field-scoped explicit save (Ctrl/Cmd+S + footer button). Omit to hide. */
  onSave?: () => void
  /** Runs on every open -> minimized transition (classic close semantics:
   *  validation + annotation republish). */
  onMinimized?: () => void
  headerExtra?: React.ReactNode
  /** Extra buttons in the header row, before minimize (exam tools: the
   *  move controls). */
  headerActions?: React.ReactNode
  /** Exam tools: order among the side's tools and the bookmark icon. */
  order?: number
  icon?: React.ReactNode
  children: React.ReactNode
}

export function ExamPanel({
  name,
  role,
  label,
  side,
  onSave,
  onMinimized,
  headerExtra,
  headerActions,
  order,
  icon,
  children,
}: ExamPanelProps) {
  const { t } = useI18n()
  const layout = useExamLayoutSafe()
  const open = layout?.isOpen(name) ?? false
  // Mount the body on first open only (Milkdown is heavy); keep it mounted
  // afterwards so minimize/reopen never loses editor state.
  const [everOpened, setEverOpened] = useState(open)
  useEffect(() => {
    if (open) setEverOpened(true)
  }, [open])

  // Register the bookmark tab. Depends only on identity fields — the effect
  // must not re-fire per render (registration resets openBySide on cleanup).
  useEffect(() => {
    if (!layout) return
    return layout.registerPanelField({
      name,
      role,
      label,
      side,
      ...(order !== undefined ? { order } : {}),
      ...(icon ? { icon } : {}),
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name, role, label, side, order, layout?.registerPanelField])

  // Blur-on-minimize: every path that collapses the panel (tab click, Esc,
  // side-switch, Alt-nav) runs the field's classic close semantics.
  const prevOpenRef = React.useRef(open)
  useEffect(() => {
    if (prevOpenRef.current && !open) {
      onMinimized?.()
    }
    prevOpenRef.current = open
  }, [open, onMinimized])

  const nodeRef = useCallback(
    (node: HTMLElement | null) => {
      layout?.registerPanelNode(name, node)
    },
    [layout, name],
  )

  if (!layout) return null

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault()
      e.stopPropagation()
      onSave?.()
    }
  }

  const MinimizeIcon =
    side === 'left' ? ChevronDoubleLeftIcon : ChevronDoubleRightIcon

  return (
    <div
      ref={nodeRef}
      data-testid={`exam-panel-${name}`}
      tabIndex={-1}
      onFocusCapture={() => layout.setFocusedField(name)}
      onKeyDown={handleKeyDown}
      className={
        // The rail's drawer container owns the edge border/background; the
        // panel itself is chrome-free so the drawer reads as one surface.
        open ? 'flex h-full w-full flex-col outline-none' : 'hidden'
      }
    >
      <div className="flex items-center justify-between gap-2 border-b border-zinc-200 px-3 py-2 dark:border-zinc-700">
        <div className="flex min-w-0 items-center gap-2">
          <span
            className={`h-2.5 w-2.5 shrink-0 rounded-full ${ROLE_DOT_CLASSES[role]}`}
            aria-hidden="true"
          />
          <span className="truncate text-sm font-medium text-zinc-900 dark:text-zinc-100">
            {label}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {/* Same-side siblings as one-click switcher chips: the open drawer
              covers the edge strip, and a dedicated lane would be dead space
              — the header has the room. Only the OPEN panel renders them:
              minimized panels keep their (display:none) headers in the DOM,
              and chips there would duplicate the bookmark testids/a11y ids. */}
          {open &&
            layout
              .panelFieldsFor(side)
              .filter(
                (field) => field.name !== name && !layout.isOpen(field.name),
              )
              .map((field) => (
                <button
                  key={field.name}
                  type="button"
                  data-testid={`bookmark-tab-${field.name}`}
                  title={t('annotation.examLayout.openPanel', {
                    label: field.label,
                  })}
                  aria-label={t('annotation.examLayout.openPanel', {
                    label: field.label,
                  })}
                  onClick={() => layout.openPanel(field.name)}
                  // eslint-disable-next-line no-restricted-syntax -- miniature of the rail's bookmark tab: its role colour (amber Angabe, sky Notizen, violet Gliederung) names the panel, which no shared pill carries
                  className={`flex h-6 w-6 items-center justify-center rounded-md border text-xs font-semibold transition-colors ${BOOKMARK_TAB_CLASSES[field.role]}`}
                >
                  {field.icon ?? (field.label || '?').charAt(0).toUpperCase()}
                </button>
              ))}
          {headerActions}
          <button
            type="button"
            data-testid={`exam-panel-minimize-${name}`}
            title={t('annotation.examLayout.minimizePanel', { label })}
            aria-label={t('annotation.examLayout.minimizePanel', { label })}
            onClick={() => layout.minimizePanel(name)}
            className="rounded p-1 text-zinc-500 hover:bg-zinc-100 hover:text-zinc-700 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-200"
          >
            <MinimizeIcon className="h-4 w-4" />
          </button>
        </div>
      </div>
      {headerExtra && (
        <div className="border-b border-zinc-200 px-3 py-2 dark:border-zinc-700">
          {headerExtra}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto p-3">
        {everOpened ? children : null}
      </div>
      {onSave && !layout.readOnly && (
        <div className="flex justify-end border-t border-zinc-200 px-3 py-2 dark:border-zinc-700">
          <button
            type="button"
            data-testid={`exam-panel-save-${name}`}
            onClick={onSave}
            className="rounded-full bg-zinc-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-zinc-700 dark:bg-emerald-500 dark:hover:bg-emerald-400"
          >
            {t('annotation.examLayout.saveField')}
            <span className="ml-1.5 text-[10px] opacity-75">Ctrl+S</span>
          </button>
        </div>
      )}
    </div>
  )
}
