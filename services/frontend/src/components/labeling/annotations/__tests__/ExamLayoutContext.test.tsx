/**
 * @jest-environment jsdom
 *
 * ExamLayoutContext — panel coordination state machine for the modern exam
 * layout: per-side exclusivity, overlay width state (drag clamping + server
 * persistence), case auto-open, registration lifecycle, and the
 * capture-phase Esc/Alt keyboard routing.
 */

import '@testing-library/jest-dom'
import { act, fireEvent, renderHook } from '@testing-library/react'
import React from 'react'

let mockAuth: any = null
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => mockAuth,
}))

import {
  ExamLayoutProvider,
  useExamLayoutSafe,
  type PanelFieldRegistration,
} from '@/components/labeling/annotations/ExamLayoutContext'

const PREFS = {
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: 'right' as const,
  outline_position: 'right' as const,
}

const FIELD: Record<string, PanelFieldRegistration> = {
  angabe: { name: 'angabe', role: 'angabe', label: 'Angabe', side: 'left' },
  notizen: {
    name: 'notizen',
    role: 'notizen',
    label: 'Notizen',
    side: 'right',
  },
  gliederung: {
    name: 'gliederung',
    role: 'gliederung',
    label: 'Gliederung',
    side: 'right',
  },
}

function setup(prefs = PREFS) {
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <ExamLayoutProvider prefs={prefs}>{children}</ExamLayoutProvider>
  )
  return renderHook(() => useExamLayoutSafe(), { wrapper })
}

describe('ExamLayoutContext', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockAuth = null
  })

  it('returns null outside the provider (classic fallback contract)', () => {
    const { result } = renderHook(() => useExamLayoutSafe())
    expect(result.current).toBeNull()
  })

  it('maps roles to the configured placements', () => {
    const { result } = setup({
      ...PREFS,
      case_position: 'right',
      notes_position: 'none',
    })
    expect(result.current!.placementFor('loesung')).toBe('main')
    expect(result.current!.placementFor('angabe')).toBe('right')
    expect(result.current!.placementFor('notizen')).toBe('none')
    expect(result.current!.placementFor('gliederung')).toBe('right')
  })

  it('auto-opens the case panel once on registration, others stay minimized', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
    })
    expect(result.current!.openBySide).toEqual({ left: 'angabe', right: null })

    // Explicit minimize; a later (re-)registration must NOT re-open it.
    act(() => result.current!.minimizePanel('angabe'))
    let unregister: () => void
    act(() => {
      unregister = result.current!.registerPanelField(FIELD.gliederung)
    })
    expect(result.current!.openBySide).toEqual({ left: null, right: null })
    act(() => unregister!())
  })

  it('keeps at most one open panel per side', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.notizen)
      result.current!.registerPanelField(FIELD.gliederung)
    })
    act(() => result.current!.openPanel('notizen'))
    expect(result.current!.openBySide.right).toBe('notizen')
    act(() => result.current!.openPanel('gliederung'))
    expect(result.current!.openBySide.right).toBe('gliederung')
    expect(result.current!.isOpen('notizen')).toBe(false)
  })

  it('both sides may be open simultaneously (panels overlay the sheet)', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
    })
    act(() => result.current!.openPanel('notizen'))
    expect(result.current!.openBySide).toEqual({
      left: 'angabe',
      right: 'notizen',
    })
  })

  it('toggle opens a minimized panel and minimizes an open one', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.notizen)
    })
    act(() => result.current!.togglePanel('notizen'))
    expect(result.current!.isOpen('notizen')).toBe(true)
    act(() => result.current!.togglePanel('notizen'))
    expect(result.current!.isOpen('notizen')).toBe(false)
  })

  it('unregistering a field clears its open state and tab', () => {
    const { result } = setup()
    let unregister: () => void
    act(() => {
      unregister = result.current!.registerPanelField(FIELD.angabe)
    })
    expect(result.current!.openBySide.left).toBe('angabe')
    act(() => unregister!())
    expect(result.current!.openBySide.left).toBeNull()
    expect(result.current!.panelFieldsFor('left')).toEqual([])
  })

  it('Esc (capture) minimizes the focused open panel and stops propagation', () => {
    const { result } = setup()
    const outsideListener = jest.fn()
    window.addEventListener('keydown', outsideListener) // bubble phase
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.setFocusedField('angabe')
    })
    expect(result.current!.isOpen('angabe')).toBe(true)

    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' })
    })
    expect(result.current!.isOpen('angabe')).toBe(false)
    // stopImmediatePropagation: the (later-registered) bubble listener never
    // saw the handled Escape.
    expect(outsideListener).not.toHaveBeenCalled()

    // No open panel left -> Esc falls through to other listeners.
    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' })
    })
    expect(outsideListener).toHaveBeenCalledTimes(1)
    window.removeEventListener('keydown', outsideListener)
  })

  it('widthFor defaults, honors persisted prefs, and setSideWidth clamps', () => {
    const { result } = setup({ ...PREFS, right_panel_width: 500 } as any)
    expect(result.current!.widthFor('left')).toBe(384) // PANEL_WIDTH_DEFAULT
    expect(result.current!.widthFor('right')).toBe(500) // seeded from prefs

    act(() => result.current!.setSideWidth('left', 10))
    expect(result.current!.widthFor('left')).toBe(260) // PANEL_WIDTH_MIN
    act(() => result.current!.setSideWidth('left', 5000))
    expect(result.current!.widthFor('left')).toBe(720) // PANEL_WIDTH_MAX
    act(() => result.current!.setSideWidth('left', 431.6))
    expect(result.current!.widthFor('left')).toBe(432) // rounded live value
  })

  it('drag clamping keeps a visible sheet column on narrow shells', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerShellNode({
        getBoundingClientRect: () => ({ width: 800 }),
      } as any)
    })
    act(() => result.current!.setSideWidth('left', 700))
    // 800 shell - 320 reserved sheet = 480 max.
    expect(result.current!.widthFor('left')).toBe(480)
  })

  it('keeps fixed columns and the other open drawer beside a side-by-side drawer', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
      // A 1382 px shell (1728 px screen at 125%) with 459 px of own columns.
      result.current!.registerShellNode(
        { getBoundingClientRect: () => ({ width: 1382 }) } as any,
        459,
      )
    })
    act(() => result.current!.openPanel('angabe'))
    act(() => result.current!.setSideWidth('left', 700))
    // 1382 - 320 sheet - 459 columns = 603.
    expect(result.current!.widthFor('left')).toBe(603)

    // Opening the other side takes the narrowest drawer and shrinks the
    // wide left one, so the sheet keeps its 320 px: 603 - 260 = 343.
    act(() => result.current!.openPanel('notizen'))
    expect(result.current!.widthFor('right')).toBe(260)
    expect(result.current!.widthFor('left')).toBe(343)
    expect(result.current!.openBySide).toEqual({
      left: 'angabe',
      right: 'notizen',
    })
    // Dragging either side leaves room for the other open drawer:
    // 1382 - 320 - 459 - 260 = 343.
    act(() => result.current!.setSideWidth('left', 400))
    expect(result.current!.widthFor('left')).toBe(343)
    act(() => result.current!.setSideWidth('right', 700))
    expect(result.current!.widthFor('right')).toBe(260)
    act(() => result.current!.setSideWidth('left', 300))
    act(() => result.current!.setSideWidth('right', 700))
    expect(result.current!.widthFor('right')).toBe(303)
    expect(
      result.current!.widthFor('left') +
        result.current!.widthFor('right') +
        459 +
        320,
    ).toBeLessThanOrEqual(1382)
  })

  it('closes the other drawer when two would not fit beside the columns', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
      // 1250 - 320 sheet - 459 columns = 471 px, less than two 260 px
      // drawers.
      result.current!.registerShellNode(
        { getBoundingClientRect: () => ({ width: 1250 }) } as any,
        459,
      )
    })
    act(() => result.current!.openPanel('angabe'))
    act(() => result.current!.openPanel('notizen'))
    expect(result.current!.openBySide).toEqual({
      left: null,
      right: 'notizen',
    })
    expect(result.current!.widthFor('right') + 459 + 320).toBeLessThanOrEqual(
      1250,
    )
  })

  it('fits open drawers to a narrower shell and keeps the chosen widths', () => {
    mockAuth = {
      apiClient: { setExamLayout: jest.fn().mockResolvedValue({}) },
      updateUser: jest.fn(),
    }
    const { result } = setup()
    let shellWidth = 1728
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
      result.current!.registerShellNode(
        { getBoundingClientRect: () => ({ width: shellWidth }) } as any,
        459,
      )
    })
    act(() => result.current!.openPanel('angabe'))
    act(() => result.current!.setSideWidth('left', 600))
    act(() => result.current!.openPanel('notizen'))
    const sum = () =>
      result.current!.widthFor('left') +
      result.current!.widthFor('right') +
      459 +
      320
    // 1728 px at 100%: 600 + 349 fill the room exactly.
    expect(sum()).toBe(1728)

    // Zoomed to 125%: 1382 CSS px.
    shellWidth = 1382
    act(() => {
      window.dispatchEvent(new Event('resize'))
    })
    expect(result.current!.openBySide).toEqual({
      left: 'angabe',
      right: 'notizen',
    })
    expect(sum()).toBeLessThanOrEqual(1382)
    expect(mockAuth.apiClient.setExamLayout).not.toHaveBeenCalled()

    // Back at 100%: the chosen widths come back.
    shellWidth = 1728
    act(() => {
      window.dispatchEvent(new Event('resize'))
    })
    expect(result.current!.widthFor('left')).toBe(600)
    expect(result.current!.widthFor('right')).toBe(349)

    // Zoomed again, a drag on Notizen persists the chosen 600 px of the
    // Sachverhalt, not the width it was shrunk to.
    shellWidth = 1382
    act(() => {
      window.dispatchEvent(new Event('resize'))
    })
    expect(result.current!.widthFor('left')).toBeLessThan(600)
    act(() => result.current!.setSideWidth('right', 200))
    act(() => result.current!.persistPanelWidths())
    expect(mockAuth.apiClient.setExamLayout).toHaveBeenLastCalledWith(
      expect.objectContaining({
        left_panel_width: 600,
        right_panel_width: 260,
      }),
    )

    // 1100 px leave room for one drawer only: the earlier one closes.
    shellWidth = 1100
    act(() => {
      window.dispatchEvent(new Event('resize'))
    })
    expect(result.current!.openBySide).toEqual({
      left: null,
      right: 'notizen',
    })
    expect(result.current!.widthFor('right') + 459 + 320).toBeLessThanOrEqual(
      1100,
    )
  })

  it('lets overlay drawers ignore the other side without reserved columns', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
      result.current!.registerShellNode({
        getBoundingClientRect: () => ({ width: 1382 }),
      } as any)
    })
    act(() => result.current!.openPanel('angabe'))
    act(() => result.current!.setSideWidth('left', 700))
    act(() => result.current!.openPanel('notizen'))
    act(() => result.current!.setSideWidth('right', 700))
    expect(result.current!.widthFor('left')).toBe(700)
    expect(result.current!.widthFor('right')).toBe(700)
  })

  it('persistPanelWidths PUTs the full prefs + widths and updates the user', async () => {
    const echo = { exam_layout_prefs: { mode: 'modern' } }
    mockAuth = {
      apiClient: { setExamLayout: jest.fn().mockResolvedValue(echo) },
      updateUser: jest.fn(),
    }
    const { result } = setup()
    act(() => result.current!.setSideWidth('right', 512))
    act(() => result.current!.persistPanelWidths())

    expect(mockAuth.apiClient.setExamLayout).toHaveBeenCalledWith({
      ...PREFS,
      right_panel_width: 512,
    })
    await act(async () => {})
    expect(mockAuth.updateUser).toHaveBeenCalledWith({
      exam_layout_prefs: echo.exam_layout_prefs,
    })
  })

  it('persistPanelWidths is a no-op without an auth client (session-only)', () => {
    mockAuth = null
    const { result } = setup()
    act(() => result.current!.setSideWidth('left', 300))
    expect(() => result.current!.persistPanelWidths()).not.toThrow()
  })

  it('Alt-navigation focuses the opened panel node post-commit', () => {
    const { result } = setup()
    const focusSpy = jest.fn()
    act(() => {
      result.current!.registerPanelField(FIELD.notizen)
      result.current!.registerPanelNode('notizen', { focus: focusSpy } as any)
      result.current!.registerMainField('loesung', null)
      result.current!.setFocusedField('loesung')
    })
    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowLeft', altKey: true })
    })
    // Ring [notizen, loesung]: ArrowLeft from loesung -> notizen opens + focuses.
    expect(result.current!.isOpen('notizen')).toBe(true)
    expect(focusSpy).toHaveBeenCalled()
  })

  it('Alt+Arrow cycles the field ring and opens panel targets', () => {
    const { result } = setup()
    act(() => {
      result.current!.registerPanelField(FIELD.angabe)
      result.current!.registerPanelField(FIELD.notizen)
      result.current!.registerMainField('loesung', null)
      result.current!.setFocusedField('loesung')
    })
    // Ring: [angabe, notizen, loesung]; from loesung, ArrowRight wraps to angabe.
    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowRight', altKey: true })
    })
    expect(result.current!.focusedField).toBe('angabe')
    expect(result.current!.isOpen('angabe')).toBe(true)

    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowRight', altKey: true })
    })
    expect(result.current!.focusedField).toBe('notizen')
    expect(result.current!.isOpen('notizen')).toBe(true)
  })
})
