/**
 * @jest-environment jsdom
 *
 * ExamLayoutContext, exam tools (core 2.50): tools register as rail panels
 * after the fields, sorted by their order; placements persist debounced
 * together with the widths; Escape inside a floating tool window is left
 * to the window.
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
  TOOL_PLACEMENT_PERSIST_DELAY_MS,
  useExamLayoutSafe,
} from '@/components/labeling/annotations/ExamLayoutContext'

const PREFS = {
  mode: 'modern' as const,
  case_position: 'left' as const,
  notes_position: 'right' as const,
  outline_position: 'right' as const,
  left_panel_width: 300,
  tool_placements: { notes: { zone: 'left' as const, order: 1 } },
}

function setup() {
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <ExamLayoutProvider prefs={PREFS}>{children}</ExamLayoutProvider>
  )
  return renderHook(() => useExamLayoutSafe()!, { wrapper })
}

beforeEach(() => {
  mockAuth = {
    apiClient: { setExamLayout: jest.fn().mockResolvedValue(undefined) },
    updateUser: jest.fn(),
  }
})

afterEach(() => jest.useRealTimers())

it('sorts tools after the fields, by order', () => {
  const { result } = setup()
  act(() => {
    result.current.registerPanelField({
      name: 'tool-b',
      role: 'tool',
      label: 'B',
      side: 'right',
      order: 5,
    })
    result.current.registerPanelField({
      name: 'tool-a',
      role: 'tool',
      label: 'A',
      side: 'right',
      order: 1,
    })
    result.current.registerPanelField({
      name: 'notizen',
      role: 'notizen',
      label: 'Notizen',
      side: 'right',
    })
  })
  expect(result.current.panelFieldsFor('right').map((f) => f.name)).toEqual([
    'notizen',
    'tool-a',
    'tool-b',
  ])
})

it('seeds the placements from prefs and persists changes debounced', async () => {
  jest.useFakeTimers()
  const { result, unmount } = setup()
  expect(result.current.toolPlacements).toEqual(PREFS.tool_placements)
  act(() => {
    result.current.updateToolPlacements((current) => ({
      ...current,
      calculator: { zone: 'right', order: 2 },
    }))
  })
  act(() => {
    result.current.updateToolPlacements((current) => ({
      ...current,
      calendar: { zone: 'hidden' },
    }))
  })
  // Unchanged updates are ignored.
  act(() => {
    result.current.updateToolPlacements((current) => current)
  })
  expect(result.current.toolPlacements.calendar).toEqual({ zone: 'hidden' })
  expect(mockAuth.apiClient.setExamLayout).not.toHaveBeenCalled()
  await act(async () => {
    jest.advanceTimersByTime(TOOL_PLACEMENT_PERSIST_DELAY_MS)
  })
  expect(mockAuth.apiClient.setExamLayout).toHaveBeenCalledTimes(1)
  expect(mockAuth.apiClient.setExamLayout.mock.calls[0][0]).toEqual({
    ...PREFS,
    tool_placements: {
      notes: { zone: 'left', order: 1 },
      calculator: { zone: 'right', order: 2 },
      calendar: { zone: 'hidden' },
    },
  })
  // A width write keeps the placements.
  act(() => result.current.persistPanelWidths())
  expect(
    mockAuth.apiClient.setExamLayout.mock.calls[1][0].tool_placements.calendar,
  ).toEqual({ zone: 'hidden' })

  // A pending write still goes out on unmount.
  act(() => {
    result.current.updateToolPlacements((current) => ({
      ...current,
      notes: { zone: 'float' },
    }))
  })
  unmount()
  expect(mockAuth.apiClient.setExamLayout).toHaveBeenCalledTimes(3)
})

it('tool hosts register per side and notify subscribers', () => {
  const { result } = setup()
  const listener = jest.fn()
  const unsubscribe = result.current.subscribeToolHosts(listener)
  const node = document.createElement('div')
  result.current.registerToolHost('left', node)
  expect(result.current.getToolHosts()).toEqual({ left: node, right: null })
  expect(listener).toHaveBeenCalledTimes(1)
  // Same node again: no change, no notification.
  result.current.registerToolHost('left', node)
  expect(listener).toHaveBeenCalledTimes(1)
  unsubscribe()
  result.current.registerToolHost('left', null)
  expect(listener).toHaveBeenCalledTimes(1)
  expect(result.current.getToolHosts().left).toBeNull()
})

it('leaves Escape inside a floating tool window to the window', () => {
  const { result } = setup()
  act(() => {
    result.current.registerPanelField({
      name: 'tool-a',
      role: 'tool',
      label: 'A',
      side: 'right',
      order: 1,
    })
  })
  act(() => result.current.openPanel('tool-a'))
  expect(result.current.isOpen('tool-a')).toBe(true)
  const win = document.createElement('div')
  win.setAttribute('data-exam-tool-window', '')
  const inner = document.createElement('button')
  win.appendChild(inner)
  document.body.appendChild(win)
  fireEvent.keyDown(inner, { key: 'Escape' })
  expect(result.current.isOpen('tool-a')).toBe(true)
  fireEvent.keyDown(document.body, { key: 'Escape' })
  expect(result.current.isOpen('tool-a')).toBe(false)
  win.remove()
})
