/**
 * ExamPanelRail — one edge of the modern exam layout: a vertical bookmark
 * strip (minimized panels only) plus that side's OVERLAY panel container.
 *
 * Panels float over the full-width Lösung sheet instead of pushing it: the
 * rail's in-flow footprint is just the strip, while the panel container is
 * absolutely positioned beside it, drag-resizable via the handle on its
 * inner edge (width persisted per side in users.exam_layout_prefs), and
 * sticky with the rail so the case stays readable while the sheet scrolls.
 *
 * The children are the RENDERED field nodes for this side (produced by the
 * host's renderComponent). They stay mounted at all times — visibility is
 * purely presentational (display:none), which is what keeps drafts, context
 * registration, and heading sync alive.
 *
 * All classes are static literals (full-literal ternary branches); the
 * dragged width is inherently dynamic and therefore an inline style.
 */

'use client'

import { useI18n } from '@/contexts/I18nContext'
import React, { useCallback, useLayoutEffect, useRef, useState } from 'react'

import {
  useExamLayoutSafe,
  type ExamPanelRole,
  type PanelSide,
} from '@/components/labeling/annotations/ExamLayoutContext'

/** Static per-role tab styling (amber = Angabe, sky = Notizen,
 *  violet = Gliederung). Only minimized panels render tabs, so a single
 *  visual state suffices. Literal strings only — never compose these.
 *  Shared with ExamPanel's header switcher chips. */
export const BOOKMARK_TAB_CLASSES: Record<ExamPanelRole, string> = {
  angabe:
    'bg-amber-100 text-amber-900 border-amber-300 hover:bg-amber-200 dark:bg-amber-900/50 dark:text-amber-100 dark:border-amber-700',
  notizen:
    'bg-sky-100 text-sky-900 border-sky-300 hover:bg-sky-200 dark:bg-sky-900/50 dark:text-sky-100 dark:border-sky-700',
  gliederung:
    'bg-violet-100 text-violet-900 border-violet-300 hover:bg-violet-200 dark:bg-violet-900/50 dark:text-violet-100 dark:border-violet-700',
  tool: 'bg-emerald-100 text-emerald-900 border-emerald-300 hover:bg-emerald-200 dark:bg-emerald-900/50 dark:text-emerald-100 dark:border-emerald-700',
}

interface ExamPanelRailProps {
  side: PanelSide
  children?: React.ReactNode
  /** Bookmark tabs for minimized panels (default). State interfaces open
   *  panels from their own top bar and pass false. */
  showStrip?: boolean
  /** Extra px between the scroll container's top and the drawer (a sticky
   *  bar inside the container that the drawer must not cover). */
  topInset?: number
  /** Open panels sit BESIDE the sheet instead of over it: the rail keeps
   *  an in-flow spacer as wide as the open drawer, so the sheet moves over
   *  (and follows a drag-resize). Default false: the overlay drawer. */
  inline?: boolean
  /** Px between the screen edge and the fixed drawer, for an interface
   *  with a column of its own between the edge and the rail (the rail's
   *  in-flow spacer then lines up with the drawer). Default 0: flush. */
  edgeOffset?: number
}

export function ExamPanelRail({
  side,
  children,
  showStrip = true,
  topInset = 0,
  inline = false,
  edgeOffset = 0,
}: ExamPanelRailProps) {
  const { t } = useI18n()
  const layout = useExamLayoutSafe()
  const rootRef = useRef<HTMLDivElement>(null)
  // Any in-flight drag's window listeners die with the rail: an unmount
  // mid-drag (task switch, layout flip) must not leave stale closures that
  // fire on later pointer traffic and persist garbage widths.
  const dragAbortRef = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => dragAbortRef.current?.abort(), [])
  // The drawers span from the solving area's top edge (the header's grey
  // border) to the viewport bottom — NOT just the sheet's height. Fixed
  // positioning delivers that; the top edge is the nearest scroll
  // container's viewport offset, measured pre-paint and on resize (the two
  // hosts have different header heights).
  const [drawerTop, setDrawerTop] = useState(0)
  useLayoutEffect(() => {
    const measure = () => {
      let el: HTMLElement | null = rootRef.current
      while (el) {
        const overflowY = window.getComputedStyle(el).overflowY
        if (overflowY === 'auto' || overflowY === 'scroll') break
        el = el.parentElement
      }
      setDrawerTop(
        (el ? Math.max(0, Math.round(el.getBoundingClientRect().top)) : 0) +
          topInset,
      )
    }
    measure()
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [topInset])

  // Exam tools placed on this side portal their panels in here (modern
  // ExamToolDock), next to the field panels.
  const registerToolHost = layout?.registerToolHost
  const toolHostRef = useCallback(
    (node: HTMLDivElement | null) => registerToolHost?.(side, node),
    [registerToolHost, side],
  )

  if (!layout) return <>{children}</>

  const fields = layout.panelFieldsFor(side)
  const openName = layout.openBySide[side]
  const hasOpen = !!openName
  const width = layout.widthFor(side)
  // Only MINIMIZED panels earn a bookmark: an open panel carries its own
  // header with title + minimize control, so its tab would just eat width
  // beside it. A side whose every field is open collapses the whole strip.
  const tabFields = fields.filter((field) => !layout.isOpen(field.name))

  const handleResizeStart = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault()
    const startX = event.clientX
    const startWidth = layout.widthFor(side)
    try {
      // Nice-to-have precision: keep events flowing to the handle even when
      // the pointer leaves it. The listeners live on window regardless, so a
      // failed capture (untracked ids, exotic devices, jsdom) still drags.
      event.currentTarget.setPointerCapture(event.pointerId)
    } catch {
      /* capture unavailable — window listeners cover it */
    }
    dragAbortRef.current?.abort()
    const controller = new AbortController()
    dragAbortRef.current = controller
    const onMove = (move: PointerEvent) => {
      const delta =
        side === 'left' ? move.clientX - startX : startX - move.clientX
      layout.setSideWidth(side, startWidth + delta)
    }
    const onUp = () => {
      controller.abort()
      layout.persistPanelWidths()
    }
    const { signal } = controller
    window.addEventListener('pointermove', onMove, { signal })
    window.addEventListener('pointerup', onUp, { signal })
    window.addEventListener('pointercancel', onUp, { signal })
  }

  const strip =
    showStrip && tabFields.length > 0 ? (
      <div
        className="flex w-9 shrink-0 flex-col gap-1.5 pt-2"
        data-testid={`exam-rail-strip-${side}`}
      >
        {tabFields.map((field) => {
          const palette = BOOKMARK_TAB_CLASSES[field.role]
          const shapeClasses =
            side === 'left'
              ? 'rounded-r-lg border border-l-0'
              : 'rounded-l-lg border border-r-0'
          const title = t('annotation.examLayout.openPanel', {
            label: field.label,
          })
          return (
            <button
              key={field.name}
              type="button"
              data-testid={`bookmark-tab-${field.name}`}
              title={title}
              aria-label={title}
              onClick={() => layout.openPanel(field.name)}
              className={`flex h-16 w-9 items-center justify-center text-sm font-semibold transition-colors ${shapeClasses} ${palette}`}
            >
              {field.icon ?? (field.label || '?').charAt(0).toUpperCase()}
            </button>
          )
        })}
      </div>
    ) : null

  // While this side's drawer is open it covers the in-flow strip; the
  // minimized siblings stay reachable as switcher chips in the open panel's
  // HEADER (see ExamPanel) — no dead edge lane inside the drawer.

  // The drawer is FIXED from the header's grey border line down to the
  // viewport bottom — the full height of the solving area, independent of
  // the sheet's height or the body padding. Flush with the screen edge, no
  // shadow, and a single standard grey border on its sheet-facing edge (the
  // same line weight as the rest of the page). It stays mounted while
  // closed (visibility:hidden, translated off-screen) so every panel node
  // keeps living — and so opening slides in from the edge. z-20 floats it
  // above the sheet; popovers/modals live higher. The drag handle sits on
  // the inner (sheet-facing) edge.
  const drawerChrome =
    side === 'left'
      ? 'left-0 border-r border-zinc-200 dark:border-zinc-700'
      : 'right-0 border-l border-zinc-200 dark:border-zinc-700'
  const slideState = hasOpen
    ? 'translate-x-0'
    : side === 'left'
      ? 'invisible -translate-x-full'
      : 'invisible translate-x-full'
  const handleAnchor = side === 'left' ? 'right-0' : 'left-0'

  return (
    <div
      ref={rootRef}
      data-testid={`exam-rail-${side}`}
      className="sticky top-0 z-20 shrink-0 self-start"
    >
      {!hasOpen && strip}
      {inline && hasOpen && (
        <div
          aria-hidden="true"
          data-testid={`exam-rail-spacer-${side}`}
          style={{ width }}
        />
      )}
      <div
        data-testid={`exam-rail-panel-${side}`}
        style={{
          width,
          top: drawerTop,
          ...(edgeOffset ? { [side]: edgeOffset } : {}),
        }}
        className={`fixed bottom-0 bg-white transition-transform duration-200 ease-out dark:bg-zinc-900 ${drawerChrome} ${slideState}`}
      >
        <div className="h-full w-full">
          {children}
          <div
            ref={toolHostRef}
            className="contents"
            data-testid={`exam-rail-tools-${side}`}
          />
        </div>
        <div
          data-testid={`exam-rail-resize-${side}`}
          role="separator"
          aria-orientation="vertical"
          aria-label={t('annotation.examLayout.resizePanel')}
          onPointerDown={handleResizeStart}
          className={`absolute inset-y-0 ${handleAnchor} w-1.5 cursor-col-resize touch-none bg-transparent transition-colors hover:bg-emerald-400/60 active:bg-emerald-500/70`}
        />
      </div>
    </div>
  )
}
