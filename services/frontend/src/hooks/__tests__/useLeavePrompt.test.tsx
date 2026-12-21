/**
 * @jest-environment jsdom
 *
 * useLeavePrompt: the browser asks before leaving while an edit is open.
 */
import { renderHook } from '@testing-library/react'

import { useLeavePrompt } from '../useLeavePrompt'

function unload(): Event {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event
}

describe('useLeavePrompt', () => {
  it('asks while active and stops asking once inactive or unmounted', () => {
    const { rerender, unmount } = renderHook(
      ({ active }) => useLeavePrompt(active),
      { initialProps: { active: true } },
    )
    expect(unload().defaultPrevented).toBe(true)
    rerender({ active: false })
    expect(unload().defaultPrevented).toBe(false)
    rerender({ active: true })
    unmount()
    expect(unload().defaultPrevented).toBe(false)
  })
})
