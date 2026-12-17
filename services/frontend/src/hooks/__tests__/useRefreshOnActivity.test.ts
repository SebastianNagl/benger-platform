/**
 * @jest-environment jsdom
 */

import { act, renderHook } from '@testing-library/react'
import {
  announceNotification,
  NOTIFICATION_EVENT,
  useRefreshOnActivity,
} from '../useRefreshOnActivity'

describe('useRefreshOnActivity', () => {
  beforeEach(() => {
    jest.useFakeTimers()
    jest.setSystemTime(new Date('2026-12-17T10:00:00Z'))
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  const focus = () => act(() => void window.dispatchEvent(new Event('focus')))

  it('refreshes on focus, at most once per interval', () => {
    const refresh = jest.fn()
    renderHook(() => useRefreshOnActivity(refresh, { minIntervalMs: 10_000 }))
    // Just loaded: an immediate focus does nothing.
    focus()
    expect(refresh).not.toHaveBeenCalled()
    jest.advanceTimersByTime(10_000)
    focus()
    expect(refresh).toHaveBeenCalledTimes(1)
    focus()
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('refreshes when the tab becomes visible, not when it is hidden', () => {
    const refresh = jest.fn()
    renderHook(() => useRefreshOnActivity(refresh, { minIntervalMs: 0 }))
    const visibility = jest.spyOn(document, 'visibilityState', 'get')
    visibility.mockReturnValue('hidden')
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(refresh).not.toHaveBeenCalled()
    visibility.mockReturnValue('visible')
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(refresh).toHaveBeenCalledTimes(1)
    visibility.mockRestore()
  })

  it('refreshes once shortly after matching notifications', () => {
    const refresh = jest.fn()
    renderHook(() =>
      useRefreshOnActivity(refresh, { notificationTypes: ['joined'] }),
    )
    act(() => {
      announceNotification({ type: 'joined' })
      announceNotification({ type: 'joined' })
      announceNotification({ type: 'other' })
    })
    expect(refresh).not.toHaveBeenCalled()
    act(() => jest.advanceTimersByTime(600))
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('ignores notifications without a type and other types', () => {
    const refresh = jest.fn()
    renderHook(() =>
      useRefreshOnActivity(refresh, { notificationTypes: ['joined'] }),
    )
    act(() => {
      window.dispatchEvent(new CustomEvent(NOTIFICATION_EVENT, { detail: {} }))
      announceNotification({ type: 'other' })
      jest.advanceTimersByTime(1000)
    })
    expect(refresh).not.toHaveBeenCalled()
  })

  it('does nothing while disabled and stops after unmount', () => {
    const refresh = jest.fn()
    const { rerender, unmount } = renderHook(
      ({ enabled }) =>
        useRefreshOnActivity(refresh, {
          enabled,
          minIntervalMs: 0,
          notificationTypes: ['joined'],
        }),
      { initialProps: { enabled: false } },
    )
    focus()
    expect(refresh).not.toHaveBeenCalled()
    rerender({ enabled: true })
    focus()
    expect(refresh).toHaveBeenCalledTimes(1)
    act(() => announceNotification({ type: 'joined' }))
    unmount()
    act(() => jest.advanceTimersByTime(1000))
    focus()
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('calls the latest refresh function', () => {
    const first = jest.fn()
    const second = jest.fn()
    const { rerender } = renderHook(
      ({ fn }) => useRefreshOnActivity(fn, { minIntervalMs: 0 }),
      { initialProps: { fn: first } },
    )
    rerender({ fn: second })
    focus()
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledTimes(1)
  })
})
