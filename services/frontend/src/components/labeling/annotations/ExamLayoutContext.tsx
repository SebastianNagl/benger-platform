/**
 * Exam Layout Context — modern exam layout panel coordination.
 *
 * Provided by ModernExamLayout for the modern (sheet + side panels) exam
 * interface. The four Klausurlösung inputs read it through useExamLayoutSafe()
 * to pick their render variant: null context -> classic card+modal (labeling
 * page without the modern preference, review surfaces, community edition).
 *
 * Deliberately separate from LegalMarkdownContext: that context's
 * single-valued activeModal + force-close semantics are load-bearing for the
 * classic modal flow and stay untouched. Panel state has a different
 * invariant — at most one OPEN panel per SIDE, and both sides may be open on
 * wide screens.
 *
 * Keyboard ownership (modern mode; yields while an element marked
 * [data-exam-modal] is open):
 *   Esc (capture)      -> minimize the focused/last-opened open panel; falls
 *                         through (e.g. to the student FocusOverlay) when no
 *                         panel is open.
 *   Alt+ArrowLeft/Right (capture) -> cycle the visible field ring
 *                         (panels in registration order + the main sheet).
 *   Ctrl/Cmd+S          -> NOT handled here; each panel/sheet root owns it
 *                         focus-scoped (see ExamPanel / the Lösung sheet).
 *   Ctrl/Cmd+Enter, Ctrl/Cmd+Esc -> untouched window listeners of
 *                         DynamicAnnotationInterface (submit / skip).
 *   Inside a floating exam tool window ([data-exam-tool-window]) the
 *   window owns Escape itself (it closes the window).
 *
 * Exam tools (core 2.50): the modern ExamToolDock registers each tool
 * placed on a rail as a panel field (role 'tool', with an order) and
 * renders its panel through a portal into the rail's tool host node. Tool
 * placements live here too and persist (debounced) with the widths.
 */

'use client'

import { useOptionalAuth } from '@/contexts/AuthContext'
import {
  PANEL_WIDTH_DEFAULT,
  PANEL_WIDTH_MAX,
  PANEL_WIDTH_MIN,
  type ExamLayoutPrefs,
  type ExamToolPlacement,
} from '@/lib/labelConfig/examLayout'
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'

export type ExamFieldRole = 'angabe' | 'notizen' | 'gliederung' | 'loesung'
/** 'tool' = an exam tool placed on a rail (core 2.50). */
export type ExamPanelRole = Exclude<ExamFieldRole, 'loesung'> | 'tool'
export type PanelSide = 'left' | 'right'

export interface PanelFieldRegistration {
  name: string
  role: ExamPanelRole
  label: string
  side: PanelSide
  /** Tools only: position among the side's tools (fields come first). */
  order?: number
  /** Tools only: the bookmark shows this instead of the label's initial. */
  icon?: React.ReactNode
}

export type ToolPlacements = Record<string, ExamToolPlacement>

export interface ToolHosts {
  left: HTMLElement | null
  right: HTMLElement | null
}

/** Delay before placement changes are written (several clicks or a drag
 *  end in a row become one request). */
export const TOOL_PLACEMENT_PERSIST_DELAY_MS = 600

export interface ExamLayoutContextValue {
  /** 'main' for loesung; the user-configured side or 'none' for the rest. */
  placementFor: (role: ExamFieldRole) => 'main' | PanelSide | 'none'
  isOpen: (name: string) => boolean
  openPanel: (name: string) => void
  minimizePanel: (name: string) => void
  togglePanel: (name: string) => void
  /**
   * Panel-variant inputs register their tab metadata on mount so the bookmark
   * rail can render tabs while the panel itself is minimized. Returns the
   * unregister function.
   */
  registerPanelField: (field: PanelFieldRegistration) => () => void
  panelFieldsFor: (side: PanelSide) => PanelFieldRegistration[]
  sideFor: (name: string) => PanelSide | null
  /** Focusable roots for Alt-navigation: panels and the main sheet. */
  registerPanelNode: (name: string, node: HTMLElement | null) => void
  registerMainField: (name: string, node: HTMLElement | null) => void
  /** The modern shell registers its root so drag-resizing can clamp panel
   *  widths against the actually available width. An interface whose
   *  drawers sit beside the sheet passes the width of its own fixed
   *  columns: the drawer open on the other side then counts against the
   *  room as well, so the two never push a column off-screen. */
  registerShellNode: (node: HTMLElement | null, reservedWidth?: number) => void
  /** Current overlay width (px) for a side's panel container. */
  widthFor: (side: PanelSide) => number
  /** Live width update while dragging (clamped to bounds + shell). */
  setSideWidth: (side: PanelSide, width: number) => void
  /** Persist the dragged widths into users.exam_layout_prefs (drag end). */
  persistPanelWidths: () => void
  /** The session's tool placements (seeded from prefs.tool_placements). */
  toolPlacements: ToolPlacements
  /** Change the tool placements; persisted debounced. */
  updateToolPlacements: (
    update: (current: ToolPlacements) => ToolPlacements,
  ) => void
  /** The rails register the node tool panels portal into. Kept outside
   *  React state so a rail mounting never re-renders the whole layout
   *  (the host's renderComponent runs once per node); the dock subscribes. */
  registerToolHost: (side: PanelSide, node: HTMLElement | null) => void
  subscribeToolHosts: (listener: () => void) => () => void
  getToolHosts: () => ToolHosts
  openBySide: { left: string | null; right: string | null }
  focusedField: string | null
  setFocusedField: (name: string | null) => void
  readOnly: boolean
  /** 'state' inside a state-specific interface (its own panel triggers in
   *  the top bar instead of bookmark tabs); 'modern' otherwise. */
  skin: 'modern' | 'state'
}

/** The three dockable fields' sides (the case is never 'none'). */
export type ExamPanelPlacements = Pick<
  ExamLayoutPrefs,
  'case_position' | 'notes_position' | 'outline_position'
>

const ExamLayoutContext = createContext<ExamLayoutContextValue | null>(null)

/** While dragging, never let a panel swallow the sheet entirely: keep at
 *  least this much shell width visible beside the panel + strips. */
const SHEET_MIN_VISIBLE_WIDTH = 320

function clampToMax(width: number, max: number): number {
  return Math.round(
    Math.min(Math.max(width, PANEL_WIDTH_MIN), Math.max(max, PANEL_WIDTH_MIN)),
  )
}

type SideWidths = { left: number; right: number }

/** Shown widths of side-by-side drawers: the chosen widths, shrunk so the
 *  open drawers fit into `room`. The most recently opened side yields
 *  first (down to the minimum), then the other. Never written back. */
function fitDrawerWidths(
  chosen: SideWidths,
  open: { left: boolean; right: boolean },
  room: number,
  first: PanelSide,
): SideWidths {
  if (!open.left || !open.right) {
    const single = (side: PanelSide) =>
      open[side]
        ? clampToMax(chosen[side], Math.min(PANEL_WIDTH_MAX, room))
        : chosen[side]
    return { left: single('left'), right: single('right') }
  }
  const second: PanelSide = first === 'left' ? 'right' : 'left'
  const a = clampToMax(
    chosen[first],
    Math.min(PANEL_WIDTH_MAX, room - chosen[second]),
  )
  const b = clampToMax(chosen[second], Math.min(PANEL_WIDTH_MAX, room - a))
  return first === 'left' ? { left: a, right: b } : { left: b, right: a }
}

interface ExamLayoutProviderProps {
  prefs: ExamLayoutPrefs
  readOnly?: boolean
  /** Fixed placements that win over the user's modern docking (state
   *  interfaces). prefs stay untouched, so persisted widths never overwrite
   *  the modern positions with these. */
  placements?: ExamPanelPlacements
  skin?: 'modern' | 'state'
  /** Whether the case (Angabe) panel slides in on the first mount of a
   *  task. Default true; an interface that opens the case from its own
   *  control and starts with the page alone passes false. */
  caseStartsOpen?: boolean
  children: React.ReactNode
}

export function ExamLayoutProvider({
  prefs,
  readOnly = false,
  placements,
  skin = 'modern',
  caseStartsOpen = true,
  children,
}: ExamLayoutProviderProps) {
  const casePosition = placements?.case_position ?? prefs.case_position
  const notesPosition = placements?.notes_position ?? prefs.notes_position
  const outlinePosition = placements?.outline_position ?? prefs.outline_position
  const [openBySide, setOpenBySide] = useState<{
    left: string | null
    right: string | null
  }>({ left: null, right: null })
  const [panelFields, setPanelFields] = useState<
    Map<string, PanelFieldRegistration>
  >(new Map())
  const [focusedField, setFocusedField] = useState<string | null>(null)
  // Overlay panel widths, seeded from the persisted preference. null = the
  // shared default; state is per-SIDE (one open panel per side at a time).
  const [sideWidths, setSideWidths] = useState<{
    left: number | null
    right: number | null
  }>({
    left: prefs.left_panel_width ?? null,
    right: prefs.right_panel_width ?? null,
  })

  const [toolPlacements, setToolPlacements] = useState<ToolPlacements>(
    () => prefs.tool_placements ?? {},
  )
  const toolHostsRef = useRef<ToolHosts>({ left: null, right: null })
  const toolHostListenersRef = useRef<Set<() => void>>(new Set())

  // Refs so the (once-registered) window listeners and stable callbacks see
  // current values.
  const openBySideRef = useRef(openBySide)
  openBySideRef.current = openBySide
  const panelFieldsRef = useRef(panelFields)
  panelFieldsRef.current = panelFields
  const focusedFieldRef = useRef(focusedField)
  focusedFieldRef.current = focusedField
  const lastOpenedRef = useRef<string | null>(null)
  const panelNodesRef = useRef<Map<string, HTMLElement>>(new Map())
  const mainFieldRef = useRef<{
    name: string
    node: HTMLElement | null
  } | null>(null)
  const shellNodeRef = useRef<HTMLElement | null>(null)
  const shellReservedRef = useRef(0)
  // Shell width for fitting side-by-side drawers (measured on open, drag
  // and resize) and the side opened last, which yields first.
  const [shellWidth, setShellWidth] = useState<number | null>(null)
  const lastSideRef = useRef<PanelSide>('left')
  // Purely imperative mirror of sideWidths (updated in setSideWidth, never on
  // render) so drag-end persistence reads the final value even when React
  // batched the last move's setState past the pointerup.
  const sideWidthsRef = useRef(sideWidths)
  // Imperative mirror of toolPlacements for the (debounced) write.
  const toolPlacementsRef = useRef(toolPlacements)
  const placementTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const prefsRef = useRef(prefs)
  prefsRef.current = prefs
  // Alt-navigation focus target: focused post-commit (after the panel
  // un-hides) instead of via requestAnimationFrame racing the render.
  const pendingFocusRef = useRef<string | null>(null)
  // The case (Angabe) panel auto-opens once per task mount — students read the
  // Sachverhalt first — unless caseStartsOpen is false. Never re-fires after
  // any explicit open/minimize.
  const caseAutoOpenedRef = useRef(!caseStartsOpen)
  // Width persistence rides the auth user's api client; optional so the
  // provider stays mountable in provider-less tests (widths then live for
  // the session only).
  const auth = useOptionalAuth()
  const authRef = useRef(auth)
  authRef.current = auth

  const measureShell = useCallback((): number | null => {
    const width = shellNodeRef.current?.getBoundingClientRect().width
    const measured = width && width > 0 ? width : null
    setShellWidth(measured)
    return measured
  }, [])

  // Px the drawers may take together beside the sheet's minimum and the
  // shell's own columns.
  const roomFor = (width: number): number => {
    const reserved = shellReservedRef.current
    const room = width - SHEET_MIN_VISIBLE_WIDTH - reserved
    return reserved > 0 ? Math.floor(room) : room
  }

  const chosenWidths = (): SideWidths => ({
    left: sideWidthsRef.current.left ?? PANEL_WIDTH_DEFAULT,
    right: sideWidthsRef.current.right ?? PANEL_WIDTH_DEFAULT,
  })

  const fittedWidths = (
    open: { left: string | null; right: string | null },
    width: number | null,
  ): SideWidths | null => {
    if (shellReservedRef.current <= 0 || width === null) return null
    const first =
      open[lastSideRef.current] || !open.right ? lastSideRef.current : 'right'
    return fitDrawerWidths(
      chosenWidths(),
      { left: !!open.left, right: !!open.right },
      roomFor(width),
      first,
    )
  }

  const clampPanelWidth = (width: number, side: PanelSide): number => {
    let max = PANEL_WIDTH_MAX
    const measured = measureShell()
    if (measured !== null) {
      const other = side === 'left' ? 'right' : 'left'
      const fitted = fittedWidths(openBySideRef.current, measured)
      const otherWidth =
        fitted && openBySideRef.current[other] ? fitted[other] : 0
      max = Math.min(max, roomFor(measured) - otherWidth)
    }
    return clampToMax(width, max)
  }

  const storeSideWidth = useCallback((side: PanelSide, width: number) => {
    // Ref updates IMPERATIVELY, not on render: a pointerup in the same
    // task as the last pointermove must persist the final width, not the
    // last committed one (React batches the move's setState past the up).
    sideWidthsRef.current = { ...sideWidthsRef.current, [side]: width }
    setSideWidths((prev) =>
      prev[side] === width ? prev : { ...prev, [side]: width },
    )
  }, [])

  const placementFor = useCallback(
    (role: ExamFieldRole): 'main' | PanelSide | 'none' => {
      switch (role) {
        case 'loesung':
          return 'main'
        case 'angabe':
          return casePosition
        case 'notizen':
          return notesPosition
        case 'gliederung':
          return outlinePosition
        default:
          return 'none'
      }
    },
    [casePosition, notesPosition, outlinePosition],
  )

  const isOpen = useCallback(
    (name: string) =>
      openBySideRef.current.left === name ||
      openBySideRef.current.right === name,
    [],
  )

  // Side-by-side drawers (a shell with reserved columns) shrink to fit
  // (widthFor); when even two narrowest drawers do not fit, the drawer
  // that did not open last closes. Returns that side, if any.
  const sideToClose = useCallback(
    (open: { left: string | null; right: string | null }, keep: PanelSide) => {
      if (shellReservedRef.current <= 0) return null
      const measured = measureShell()
      const other = keep === 'left' ? 'right' : 'left'
      if (measured === null || !open[keep] || !open[other]) return null
      return roomFor(measured) < 2 * PANEL_WIDTH_MIN ? other : null
    },
    [measureShell],
  )

  // Overlay panels never steal sheet width, so both sides may be open on
  // any screen; only per-side exclusivity applies (opening a panel
  // collapses its same-side sibling to its tab). Side-by-side drawers may
  // also close the other side when both do not fit (sideToClose).
  const openPanel = useCallback(
    (name: string) => {
      const field = panelFieldsRef.current.get(name)
      if (!field) return
      lastOpenedRef.current = name
      lastSideRef.current = field.side
      caseAutoOpenedRef.current = true
      const close = sideToClose(
        { ...openBySideRef.current, [field.side]: name },
        field.side,
      )
      setOpenBySide((prev) => ({
        ...prev,
        [field.side]: name,
        ...(close ? { [close]: null } : {}),
      }))
    },
    [sideToClose],
  )

  // A narrower shell (window resize, browser zoom) refits the open
  // side-by-side drawers.
  useEffect(() => {
    const onResize = () => {
      const close = sideToClose(openBySideRef.current, lastSideRef.current)
      if (close) setOpenBySide((prev) => ({ ...prev, [close]: null }))
    }
    onResize()
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [sideToClose])

  const minimizePanel = useCallback((name: string) => {
    caseAutoOpenedRef.current = true
    setOpenBySide((prev) => ({
      left: prev.left === name ? null : prev.left,
      right: prev.right === name ? null : prev.right,
    }))
  }, [])

  const togglePanel = useCallback(
    (name: string) => {
      if (isOpen(name)) {
        minimizePanel(name)
      } else {
        openPanel(name)
      }
    },
    [isOpen, minimizePanel, openPanel],
  )

  const registerPanelField = useCallback((field: PanelFieldRegistration) => {
    setPanelFields((prev) => {
      const next = new Map(prev)
      next.set(field.name, field)
      return next
    })
    // Default open state: the case panel slides in on first mount so the
    // student starts by reading the Sachverhalt; everything else starts
    // minimized on its bookmark.
    if (field.role === 'angabe' && !caseAutoOpenedRef.current) {
      caseAutoOpenedRef.current = true
      lastOpenedRef.current = field.name
      setOpenBySide((prev) => ({ ...prev, [field.side]: field.name }))
    }
    return () => {
      setPanelFields((prev) => {
        const next = new Map(prev)
        next.delete(field.name)
        return next
      })
      setOpenBySide((prev) => ({
        left: prev.left === field.name ? null : prev.left,
        right: prev.right === field.name ? null : prev.right,
      }))
      panelNodesRef.current.delete(field.name)
    }
  }, [])

  // Fields keep their registration order; tools follow, by their order.
  const panelFieldsFor = useCallback(
    (side: PanelSide) =>
      Array.from(panelFieldsRef.current.values())
        .filter((f) => f.side === side)
        .map((field, index) => ({ field, index }))
        .sort((a, b) => {
          const ao = a.field.role === 'tool' ? (a.field.order ?? 0) : -1
          const bo = b.field.role === 'tool' ? (b.field.order ?? 0) : -1
          return ao - bo || a.index - b.index
        })
        .map(({ field }) => field),
    // panelFields in deps so rail consumers re-render on registration.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [panelFields],
  )

  const sideFor = useCallback(
    (name: string) => panelFieldsRef.current.get(name)?.side ?? null,
    [],
  )

  const registerPanelNode = useCallback(
    (name: string, node: HTMLElement | null) => {
      if (node) {
        panelNodesRef.current.set(name, node)
      } else {
        panelNodesRef.current.delete(name)
      }
    },
    [],
  )

  const registerMainField = useCallback(
    (name: string, node: HTMLElement | null) => {
      mainFieldRef.current = { name, node }
    },
    [],
  )

  const registerShellNode = useCallback(
    (node: HTMLElement | null, reservedWidth = 0) => {
      shellNodeRef.current = node
      shellReservedRef.current = reservedWidth
    },
    [],
  )

  const widthFor = useCallback(
    (side: PanelSide): number =>
      fittedWidths(openBySide, shellWidth)?.[side] ??
      sideWidthsRef.current[side] ??
      PANEL_WIDTH_DEFAULT,
    // sideWidths in deps so consumers re-render on live drag updates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sideWidths, openBySide, shellWidth],
  )

  const setSideWidth = useCallback(
    (side: PanelSide, width: number) => {
      if (!Number.isFinite(width)) return
      storeSideWidth(side, clampPanelWidth(width, side))
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [storeSideWidth],
  )

  const persistPanelWidths = useCallback(() => {
    const a = authRef.current
    if (!a?.apiClient?.setExamLayout) return
    const placementsNow = toolPlacementsRef.current
    const payload: ExamLayoutPrefs = {
      ...prefsRef.current,
      ...(sideWidthsRef.current.left != null
        ? { left_panel_width: sideWidthsRef.current.left }
        : {}),
      ...(sideWidthsRef.current.right != null
        ? { right_panel_width: sideWidthsRef.current.right }
        : {}),
      // The session's placements always ride along, so a width write never
      // resets a tool move made in this exam (and vice versa).
      ...(Object.keys(placementsNow).length > 0
        ? { tool_placements: placementsNow }
        : {}),
    }
    a.apiClient
      .setExamLayout(payload)
      .then((updated: { exam_layout_prefs?: ExamLayoutPrefs } | undefined) => {
        a.updateUser?.({
          exam_layout_prefs: updated?.exam_layout_prefs ?? payload,
        })
      })
      .catch((error: unknown) => {
        // Session keeps the dragged width; persistence just didn't stick —
        // never nag mid-exam over a preference write.
        console.warn('Failed to persist exam panel width:', error)
      })
  }, [])

  const updateToolPlacements = useCallback(
    (update: (current: ToolPlacements) => ToolPlacements) => {
      const next = update(toolPlacementsRef.current)
      if (next === toolPlacementsRef.current) return
      toolPlacementsRef.current = next
      setToolPlacements(next)
      if (placementTimerRef.current) clearTimeout(placementTimerRef.current)
      placementTimerRef.current = setTimeout(() => {
        placementTimerRef.current = null
        persistPanelWidths()
      }, TOOL_PLACEMENT_PERSIST_DELAY_MS)
    },
    [persistPanelWidths],
  )

  // A pending placement write still goes out when the layout unmounts
  // (task switch, hand-in).
  useEffect(
    () => () => {
      if (placementTimerRef.current) {
        clearTimeout(placementTimerRef.current)
        placementTimerRef.current = null
        persistPanelWidths()
      }
    },
    [persistPanelWidths],
  )

  const registerToolHost = useCallback(
    (side: PanelSide, node: HTMLElement | null) => {
      if (toolHostsRef.current[side] === node) return
      toolHostsRef.current = { ...toolHostsRef.current, [side]: node }
      toolHostListenersRef.current.forEach((listener) => listener())
    },
    [],
  )

  const subscribeToolHosts = useCallback((listener: () => void) => {
    toolHostListenersRef.current.add(listener)
    return () => {
      toolHostListenersRef.current.delete(listener)
    }
  }, [])

  const getToolHosts = useCallback(() => toolHostsRef.current, [])

  // Deterministic Alt-navigation focus: the target panel is hidden until the
  // openBySide commit lands, so focus AFTER the commit, not on a rAF timer.
  useEffect(() => {
    const name = pendingFocusRef.current
    if (!name) return
    if (openBySide.left === name || openBySide.right === name) {
      pendingFocusRef.current = null
      panelNodesRef.current.get(name)?.focus()
    }
  }, [openBySide])

  // Capture-phase keyboard routing. Capture beats the headlessui Dialog
  // handlers (FocusOverlay) by spec — not by listener-registration luck.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // A modal of the exam interface itself (state interfaces' PDF view and
      // submit confirmation) owns the keyboard while it is open.
      if (document.querySelector('[data-exam-modal]')) return
      // A floating tool window handles its own keys (Escape closes it).
      if (
        e.target instanceof Element &&
        e.target.closest('[data-exam-tool-window]')
      ) {
        return
      }
      if (e.key === 'Escape' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const focused = focusedFieldRef.current
        const candidate =
          focused &&
          (openBySideRef.current.left === focused ||
            openBySideRef.current.right === focused)
            ? focused
            : ([
                lastOpenedRef.current,
                openBySideRef.current.left,
                openBySideRef.current.right,
              ].find(
                (name) =>
                  !!name &&
                  (openBySideRef.current.left === name ||
                    openBySideRef.current.right === name),
              ) ?? null)
        if (candidate) {
          e.preventDefault()
          e.stopImmediatePropagation()
          minimizePanel(candidate)
          mainFieldRef.current?.node?.focus()
          setFocusedField(mainFieldRef.current?.name ?? null)
        }
        return
      }

      if (e.altKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
        const ring = [
          ...Array.from(panelFieldsRef.current.keys()),
          ...(mainFieldRef.current ? [mainFieldRef.current.name] : []),
        ]
        if (ring.length === 0) return
        e.preventDefault()
        e.stopImmediatePropagation()
        const delta = e.key === 'ArrowRight' ? 1 : -1
        const current =
          focusedFieldRef.current ?? mainFieldRef.current?.name ?? ring[0]
        const currentIndex = Math.max(0, ring.indexOf(current))
        const target = ring[(currentIndex + delta + ring.length) % ring.length]
        if (mainFieldRef.current && target === mainFieldRef.current.name) {
          mainFieldRef.current.node?.focus()
        } else {
          // Focus lands post-commit (see the pendingFocusRef effect) — the
          // panel node is display:none until openBySide re-renders.
          pendingFocusRef.current = target
          openPanel(target)
        }
        setFocusedField(target)
      }
    }

    window.addEventListener('keydown', handleKeyDown, true)
    return () => window.removeEventListener('keydown', handleKeyDown, true)
  }, [minimizePanel, openPanel])

  const value = useMemo<ExamLayoutContextValue>(
    () => ({
      placementFor,
      isOpen,
      openPanel,
      minimizePanel,
      togglePanel,
      registerPanelField,
      panelFieldsFor,
      sideFor,
      registerPanelNode,
      registerMainField,
      registerShellNode,
      widthFor,
      setSideWidth,
      persistPanelWidths,
      toolPlacements,
      updateToolPlacements,
      registerToolHost,
      subscribeToolHosts,
      getToolHosts,
      openBySide,
      focusedField,
      setFocusedField,
      readOnly,
      skin,
    }),
    [
      placementFor,
      isOpen,
      openPanel,
      minimizePanel,
      togglePanel,
      registerPanelField,
      panelFieldsFor,
      sideFor,
      registerPanelNode,
      registerMainField,
      registerShellNode,
      widthFor,
      setSideWidth,
      persistPanelWidths,
      toolPlacements,
      updateToolPlacements,
      registerToolHost,
      subscribeToolHosts,
      getToolHosts,
      openBySide,
      focusedField,
      readOnly,
      skin,
    ],
  )

  return (
    <ExamLayoutContext.Provider value={value}>
      {children}
    </ExamLayoutContext.Provider>
  )
}

/**
 * Safe accessor: null outside the modern layout -> the inputs render their
 * classic card+modal variant. Mirrors useLegalMarkdownSafe.
 */
export function useExamLayoutSafe(): ExamLayoutContextValue | null {
  return useContext(ExamLayoutContext)
}
