/**
 * @jest-environment jsdom
 *
 * Branch coverage for the SSE reconnection / error-recovery logic in
 * useNotifications, plus a few remaining guard branches the existing suites
 * leave uncovered:
 *
 *  - onerror with readyState===2: schedules a reconnect, the reconnect
 *    timeout firing and creating a fresh EventSource, and the
 *    pause-after-MAX_RECONNECT_ATTEMPTS path.
 *  - A browser-like EventSource (native reconnect every 3 s with readyState
 *    0, or a refused stream with readyState 2): the hook closes it, backs
 *    off and after the cap checks the session: an ended session runs the
 *    app's auth-failure path and stops the stream for good, a live one
 *    reconnects after a pause that doubles up to five minutes.
 *  - markAsRead's map keeps non-matching notifications untouched (ternary
 *    false branch, line 94).
 *  - fetchPreferences error path returns {} (lines 146-147).
 *
 * Mirrors the MockEventSource / mockApiClient idiom from
 * useNotifications.branch.test.tsx.
 */

import { useAuth } from '@/contexts/AuthContext'
import { act, renderHook, waitFor } from '@testing-library/react'
import React from 'react'
import { useNotifications } from '../useNotifications'

// Toast mocking is handled by setupTests.ts.

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    locale: 'en',
    isReady: true,
  }),
}))

jest.mock('@/lib/notificationTranslation', () => ({
  getTranslatedNotification: jest.fn((_t: any, notification: any) => ({
    title: notification.title || 'Translated Title',
    message: notification.message || 'Translated Message',
  })),
}))

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: jest.fn(),
}))

class MockEventSource {
  url: string
  withCredentials: boolean
  readyState: number = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null

  constructor(url: string, options?: { withCredentials?: boolean }) {
    this.url = url
    this.withCredentials = options?.withCredentials || false
    Promise.resolve().then(() => {
      this.readyState = 1
      if (this.onopen) this.onopen(new Event('open'))
    })
  }

  close() {
    this.readyState = 2
  }

  simulateMessage(data: any) {
    if (this.onmessage) {
      this.onmessage(
        new MessageEvent('message', { data: JSON.stringify(data) }),
      )
    }
  }

  // Simulate the browser closing the stream then firing onerror.
  simulateClosedError() {
    this.readyState = 2
    if (this.onerror) this.onerror(new Event('error'))
  }

  // Simulate a dropped stream the browser is about to reconnect by itself.
  simulateTransientError() {
    this.readyState = 0
    if (this.onerror) this.onerror(new Event('error'))
  }
}

// @ts-ignore
global.EventSource = MockEventSource

const mockApiClient = {
  getNotifications: jest.fn(),
  getUnreadNotificationCount: jest.fn(),
  markNotificationAsRead: jest.fn(),
  markAllNotificationsAsRead: jest.fn(),
  getNotificationPreferences: jest.fn(),
  updateNotificationPreferences: jest.fn(),
  createNotificationStream: jest.fn(),
}

const mockUser = { id: '1', username: 'testuser', email: 'test@example.com' }

const wrapper = ({ children }: { children: React.ReactNode }) => <>{children}</>

const flushMicrotasks = async () => {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
  })
}

beforeEach(() => {
  jest.clearAllMocks()
  jest.useFakeTimers()
  ;(useAuth as jest.Mock).mockReturnValue({
    user: mockUser,
    apiClient: mockApiClient as any,
  })
  mockApiClient.getNotifications.mockResolvedValue([])
  mockApiClient.getUnreadNotificationCount.mockResolvedValue({ count: 0 })
  mockApiClient.getNotificationPreferences.mockResolvedValue({})
  mockApiClient.createNotificationStream.mockImplementation(
    () => new MockEventSource('/api/notifications/stream'),
  )
})

afterEach(() => {
  jest.useRealTimers()
})

describe('useNotifications - SSE reconnection branches', () => {
  it('schedules a reconnect when the stream errors after closing (readyState 2)', async () => {
    renderHook(() => useNotifications(), { wrapper })

    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })
    const first = mockApiClient.createNotificationStream.mock.results[0]
      .value as MockEventSource
    await flushMicrotasks()

    act(() => {
      first.simulateClosedError()
    })

    // First backoff delay is 1000ms (1000 * attempt 1). Fire it.
    await act(async () => {
      jest.advanceTimersByTime(1000)
      await Promise.resolve()
    })

    // A brand new EventSource was created by the reconnect timeout.
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(2)
  })

  it('takes over a browser reconnect (readyState 0): closes the stream and reconnects with backoff', async () => {
    renderHook(() => useNotifications(), { wrapper })

    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })
    const first = mockApiClient.createNotificationStream.mock.results[0]
      .value as MockEventSource
    await flushMicrotasks()

    act(() => {
      first.simulateTransientError()
    })

    // The hook closed it, so the browser does not reconnect on its own.
    expect(first.readyState).toBe(2)
    await act(async () => {
      jest.advanceTimersByTime(1000)
      await Promise.resolve()
    })
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(2)
  })

  it('pauses after MAX_RECONNECT_ATTEMPTS (5) consecutive failures', async () => {
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {})

    // Reconnected streams must error BEFORE their async onopen fires, otherwise
    // onopen resets reconnectAttemptsRef to 0 (line 207) and the cap is never
    // reached. We error each new stream synchronously inside the same tick the
    // reconnect timer creates it, before any microtask flush runs its onopen.
    renderHook(() => useNotifications(), { wrapper })
    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })
    await flushMicrotasks()

    // Cycle: error current stream (closed) -> backoff timer fires -> new stream
    // created -> error it synchronously (no await => its onopen never runs =>
    // attempts keeps climbing). After 5 increments the 6th error bails.
    const errorLatest = () => {
      const idx = mockApiClient.createNotificationStream.mock.results.length - 1
      const es = mockApiClient.createNotificationStream.mock.results[idx]
        .value as MockEventSource
      es.simulateClosedError()
    }

    act(() => {
      // Initial stream error -> attempts 0->1, schedules reconnect (delay 1000).
      errorLatest()
    })

    for (let attempt = 1; attempt <= 5; attempt++) {
      const delay = Math.min(1000 * attempt, 5000)
      act(() => {
        // Fire the backoff timer: creates a new stream synchronously...
        jest.advanceTimersByTime(delay)
        // ...and error it immediately, before its onopen microtask can run.
        errorLatest()
      })
    }

    // 1 initial + 5 reconnect streams = 6 createNotificationStream calls.
    // The final error saw attempts===5 (>= MAX) and paused: no 7th stream yet.
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(6)
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('reconnect attempts failed'))
    warnSpy.mockRestore()
  })
})

/**
 * An EventSource that behaves like a browser's. Each connection reaches a
 * proxy that answers 200, sends ``proxy_connected`` and an error event, then
 * ends the stream normally (what the notification proxy used to do once the
 * session had ended); the browser then reconnects by itself after 3 s with
 * readyState CONNECTING (0), forever, unless the page closes it.
 */
class BrowserEventSource {
  static connections = 0
  url: string
  readyState = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  private timer: ReturnType<typeof setTimeout>

  constructor(url: string) {
    this.url = url
    this.timer = setTimeout(() => this.connect(), 0)
  }

  private emit(data: any) {
    this.onmessage?.(
      new MessageEvent('message', { data: JSON.stringify(data) }),
    )
  }

  private connect() {
    if (this.readyState === 2) return
    BrowserEventSource.connections++
    this.readyState = 1
    this.onopen?.(new Event('open'))
    this.emit({ type: 'proxy_connected' })
    this.emit({ type: 'error', message: 'Backend connection failed' })
    this.readyState = 0
    this.onerror?.(new Event('error'))
    if (this.readyState !== 2) {
      this.timer = setTimeout(() => this.connect(), 3000)
    }
  }

  close() {
    this.readyState = 2
    clearTimeout(this.timer)
  }
}

/** A stream the server refuses (non-200, such as the proxy's 401). */
class RefusedEventSource {
  static connections = 0
  readyState = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  private timer: ReturnType<typeof setTimeout>

  constructor() {
    this.timer = setTimeout(() => {
      if (this.readyState === 2) return
      RefusedEventSource.connections++
      this.readyState = 2
      this.onerror?.(new Event('error'))
    }, 0)
  }

  close() {
    this.readyState = 2
    clearTimeout(this.timer)
  }
}

/** A stream the backend accepts: it opens and sends ``connected``. */
class HealthyEventSource {
  static connections = 0
  readyState = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  private timer: ReturnType<typeof setTimeout>

  constructor() {
    this.timer = setTimeout(() => {
      if (this.readyState === 2) return
      HealthyEventSource.connections++
      this.readyState = 1
      this.onopen?.(new Event('open'))
      this.onmessage?.(
        new MessageEvent('message', {
          data: JSON.stringify({ type: 'connected' }),
        }),
      )
    }, 0)
  }

  close() {
    this.readyState = 2
    clearTimeout(this.timer)
  }
}

const unauthorized = () =>
  Object.assign(new Error('Unauthorized'), { response: { status: 401 } })

async function runFor(ms: number) {
  for (let elapsed = 0; elapsed < ms; elapsed += 500) {
    await act(async () => {
      jest.advanceTimersByTime(500)
      await Promise.resolve()
      await Promise.resolve()
    })
  }
}

describe('useNotifications - ended session (regression: endless reconnect)', () => {
  let warnSpy: jest.SpyInstance
  let errorSpy: jest.SpyInstance

  beforeEach(() => {
    BrowserEventSource.connections = 0
    RefusedEventSource.connections = 0
    HealthyEventSource.connections = 0
    warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {})
    errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    warnSpy.mockRestore()
    errorSpy.mockRestore()
  })

  it('stops a browser reconnect loop after the cap and checks the session', async () => {
    mockApiClient.createNotificationStream.mockImplementation(
      () => new BrowserEventSource('/api/notifications/stream'),
    )
    // The session has ended: an API client request fails with 401 (after
    // its own refresh failed and it ran the app's auth-failure handler).
    mockApiClient.getUnreadNotificationCount.mockRejectedValue(unauthorized())
    renderHook(() => useNotifications(), { wrapper })
    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })

    // Two minutes: a browser left alone would reconnect about 40 times.
    await runFor(120_000)

    // 1 initial connection + 5 reconnects, then the session check stops it.
    expect(BrowserEventSource.connections).toBe(6)
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(6)
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('reconnect attempts failed'))
    // The mount's unread-count fetch, then the session check at the cap.
    expect(mockApiClient.getUnreadNotificationCount).toHaveBeenCalledTimes(2)
    expect(mockApiClient.getUnreadNotificationCount).toHaveBeenLastCalledWith({
      cache: 'no-store',
    })
  })

  it('checks the session at once when the stream is refused and stops on 401', async () => {
    mockApiClient.createNotificationStream.mockImplementation(
      () => new RefusedEventSource(),
    )
    mockApiClient.getUnreadNotificationCount.mockRejectedValue(unauthorized())
    renderHook(() => useNotifications(), { wrapper })
    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })

    await runFor(60_000)

    expect(RefusedEventSource.connections).toBe(1)
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    // The mount's unread-count fetch, then the session check.
    expect(mockApiClient.getUnreadNotificationCount).toHaveBeenCalledTimes(2)
  })

  it('reconnects a live session after an outage longer than the cap', async () => {
    let backendUp = false
    mockApiClient.createNotificationStream.mockImplementation(() =>
      backendUp ? new HealthyEventSource() : new RefusedEventSource(),
    )
    const { result } = renderHook(() => useNotifications(), { wrapper })
    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })
    await flushMicrotasks()
    // The proxy answers 502 while the API restarts; the session stays live.
    mockApiClient.getUnreadNotificationCount.mockResolvedValue({ count: 3 })

    // Connections at 0, 1, 3, 6, 10 and 15 s are refused, then the cap.
    await runFor(40_000)
    expect(RefusedEventSource.connections).toBe(6)
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('retrying in 30 s'),
    )
    // The session check re-synced the badge the stream could not keep fresh.
    expect(result.current.unreadCount).toBe(3)

    // The API is back; 30 s after the cap the hook connects again.
    backendUp = true
    await runFor(6_000)
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(7)
    expect(HealthyEventSource.connections).toBe(1)

    // The new stream stays: no further reconnects.
    await runFor(600_000)
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(7)
  })

  it('doubles the pause between rounds while a live session outage lasts', async () => {
    mockApiClient.createNotificationStream.mockImplementation(
      () => new RefusedEventSource(),
    )
    renderHook(() => useNotifications(), { wrapper })
    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })

    // Round one: 0-15 s, pause 30 s; round two: 45-60 s, pause 60 s.
    await runFor(119_000)
    expect(RefusedEventSource.connections).toBe(12)
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('retrying in 60 s'),
    )
    await runFor(2_000)
    expect(RefusedEventSource.connections).toBe(13)
  })

  it('stops for good when the session check after an outage fails with 401', async () => {
    mockApiClient.createNotificationStream.mockImplementation(
      () => new BrowserEventSource('/api/notifications/stream'),
    )
    renderHook(() => useNotifications(), { wrapper })
    await waitFor(() => {
      expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(1)
    })
    await flushMicrotasks()
    mockApiClient.getUnreadNotificationCount.mockRejectedValue(unauthorized())

    await runFor(900_000)

    expect(BrowserEventSource.connections).toBe(6)
    expect(mockApiClient.createNotificationStream).toHaveBeenCalledTimes(6)
  })
})

describe('useNotifications - remaining guard branches', () => {
  it('markAsRead leaves non-matching notifications untouched', async () => {
    mockApiClient.getNotifications.mockResolvedValue([
      {
        id: 'a',
        type: 't',
        title: 'A',
        message: 'm',
        is_read: false,
        created_at: 'now',
      },
      {
        id: 'b',
        type: 't',
        title: 'B',
        message: 'm',
        is_read: false,
        created_at: 'now',
      },
    ])
    mockApiClient.getUnreadNotificationCount.mockResolvedValue({ count: 2 })
    mockApiClient.markNotificationAsRead.mockResolvedValue({})

    const { result } = renderHook(() => useNotifications(), { wrapper })

    await waitFor(() => {
      expect(result.current.notifications).toHaveLength(2)
    })

    await act(async () => {
      await result.current.markAsRead('a')
    })

    const a = result.current.notifications.find((n) => n.id === 'a')
    const b = result.current.notifications.find((n) => n.id === 'b')
    // The matched one flips to read...
    expect(a?.is_read).toBe(true)
    // ...the non-matching one (ternary false branch) is unchanged.
    expect(b?.is_read).toBe(false)
    expect(result.current.unreadCount).toBe(1)
  })

  it('fetchPreferences returns {} when the API rejects', async () => {
    const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {})
    mockApiClient.getNotificationPreferences.mockRejectedValue(
      new Error('prefs boom'),
    )

    const { result } = renderHook(() => useNotifications(), { wrapper })

    // The mount effect calls fetchPreferences().then(setPreferences); the
    // rejection is swallowed by the hook's catch (lines 146-147) and {} is
    // returned, so preferences never become undefined and nothing throws.
    await waitFor(() => {
      expect(mockApiClient.getNotificationPreferences).toHaveBeenCalled()
    })
    await flushMicrotasks()

    expect(result.current.preferences).toEqual({})
    expect(errSpy).toHaveBeenCalledWith(
      'Error fetching notification preferences:',
      expect.any(Error),
    )
    errSpy.mockRestore()
  })

  it('fetchPreferences early-returns {} when there is no user', async () => {
    ;(useAuth as jest.Mock).mockReturnValue({
      user: null,
      apiClient: mockApiClient as any,
    })

    const { result } = renderHook(() => useNotifications(), { wrapper })

    // No user -> the mount effect never fetches; preferences stay {}.
    expect(result.current.preferences).toEqual({})
    expect(mockApiClient.getNotificationPreferences).not.toHaveBeenCalled()
  })
})
