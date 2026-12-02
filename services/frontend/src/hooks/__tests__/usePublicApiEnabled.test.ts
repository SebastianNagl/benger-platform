/**
 * @jest-environment jsdom
 *
 * usePublicApiEnabled: null while unknown, the server's answer per user,
 * errors read as off and are retried with backoff, one request per user
 * shared by every consumer, stale answers asked again on mount.
 */

import { act, renderHook, waitFor } from '@testing-library/react'

let mockAuth: { user: { id: string } | null; isLoading: boolean } = {
  user: { id: 'user-1' },
  isLoading: false,
}
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => mockAuth,
}))

const mockAvailability = jest.fn()
jest.mock('@/lib/api/accessKeys', () => ({
  getPublicApiAvailability: () => mockAvailability(),
}))

import {
  PUBLIC_API_RETRY_DELAYS_MS,
  PUBLIC_API_TTL_MS,
  resetPublicApiAvailabilityCache,
  usePublicApiEnabled,
} from '../usePublicApiEnabled'

beforeEach(() => {
  resetPublicApiAvailabilityCache()
  mockAvailability.mockReset()
  mockAuth = { user: { id: 'user-1' }, isLoading: false }
})

describe('usePublicApiEnabled', () => {
  it('is null while loading, then true when the server says enabled', async () => {
    mockAvailability.mockResolvedValue({ enabled: true })
    const { result } = renderHook(() => usePublicApiEnabled())
    expect(result.current).toBeNull()
    await waitFor(() => expect(result.current).toBe(true))
  })

  it('is false when the server says disabled', async () => {
    mockAvailability.mockResolvedValue({ enabled: false })
    const { result } = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(result.current).toBe(false))
  })

  it('treats a failing call as disabled', async () => {
    mockAvailability.mockRejectedValue(new Error('boom'))
    const { result, unmount } = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(result.current).toBe(false))
    unmount()
  })

  it('treats a malformed answer as disabled', async () => {
    mockAvailability.mockResolvedValue({})
    const { result } = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(result.current).toBe(false))
  })

  it('stays null and does not ask while auth is still loading', () => {
    mockAuth = { user: null, isLoading: true }
    const { result } = renderHook(() => usePublicApiEnabled())
    expect(result.current).toBeNull()
    expect(mockAvailability).not.toHaveBeenCalled()
  })

  it('asks once per user and shares the answer between consumers', async () => {
    mockAvailability.mockResolvedValue({ enabled: true })
    const a = renderHook(() => usePublicApiEnabled())
    const b = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(a.result.current).toBe(true))
    await waitFor(() => expect(b.result.current).toBe(true))
    const c = renderHook(() => usePublicApiEnabled())
    expect(c.result.current).toBe(true)
    expect(mockAvailability).toHaveBeenCalledTimes(1)
  })

  it('re-evaluates when the logged-in user changes', async () => {
    mockAvailability.mockResolvedValueOnce({ enabled: true })
    const { result, rerender } = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(result.current).toBe(true))

    mockAvailability.mockResolvedValueOnce({ enabled: false })
    mockAuth = { user: { id: 'user-2' }, isLoading: false }
    rerender()
    expect(result.current).toBeNull()
    await waitFor(() => expect(result.current).toBe(false))

    // Back to the first user: answered from the cache, no new request.
    mockAuth = { user: { id: 'user-1' }, isLoading: false }
    rerender()
    expect(result.current).toBe(true)
    expect(mockAvailability).toHaveBeenCalledTimes(2)
  })

  it('asks anonymously for signed-out visitors and again after login', async () => {
    mockAuth = { user: null, isLoading: false }
    mockAvailability.mockResolvedValueOnce({ enabled: false })
    const { result, rerender } = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(result.current).toBe(false))

    mockAvailability.mockResolvedValueOnce({ enabled: true })
    mockAuth = { user: { id: 'user-1' }, isLoading: false }
    rerender()
    await waitFor(() => expect(result.current).toBe(true))
    expect(mockAvailability).toHaveBeenCalledTimes(2)
  })

  it('reset forgets cached answers', async () => {
    mockAvailability.mockResolvedValue({ enabled: true })
    const first = renderHook(() => usePublicApiEnabled())
    await waitFor(() => expect(first.result.current).toBe(true))
    first.unmount()

    act(() => resetPublicApiAvailabilityCache())
    mockAvailability.mockResolvedValue({ enabled: false })
    const second = renderHook(() => usePublicApiEnabled())
    expect(second.result.current).toBeNull()
    await waitFor(() => expect(second.result.current).toBe(false))
  })

  describe('staying in step with the flag', () => {
    let now = 1_000_000
    beforeEach(() => {
      now = 1_000_000
      jest.spyOn(Date, 'now').mockImplementation(() => now)
    })
    afterEach(() => jest.restoreAllMocks())

    it('does not keep a failed call as a final "off": the next mount asks again', async () => {
      mockAvailability.mockRejectedValueOnce(new Error('boom'))
      const first = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(first.result.current).toBe(false))
      first.unmount()

      mockAvailability.mockResolvedValueOnce({ enabled: true })
      const second = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(second.result.current).toBe(true))
    })

    it('does not ask again on mount while the answer is fresh', async () => {
      mockAvailability.mockResolvedValue({ enabled: true })
      const first = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(first.result.current).toBe(true))
      first.unmount()

      now += PUBLIC_API_TTL_MS - 1
      const second = renderHook(() => usePublicApiEnabled())
      expect(second.result.current).toBe(true)
      expect(mockAvailability).toHaveBeenCalledTimes(1)
    })

    it('re-asks a stale answer when a page mounts, keeping the old value meanwhile', async () => {
      mockAvailability.mockResolvedValueOnce({ enabled: false })
      const first = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(first.result.current).toBe(false))
      first.unmount()

      mockAvailability.mockResolvedValueOnce({ enabled: true })
      now += PUBLIC_API_TTL_MS + 1
      const second = renderHook(() => usePublicApiEnabled())
      expect(second.result.current).toBe(false)
      await waitFor(() => expect(second.result.current).toBe(true))
    })

    it('keeps the last good answer when a refresh fails, without retrying', async () => {
      mockAvailability.mockResolvedValueOnce({ enabled: true })
      const first = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(first.result.current).toBe(true))
      first.unmount()

      jest.useFakeTimers({ doNotFake: ['Date'] })
      try {
        mockAvailability.mockRejectedValue(new Error('boom'))
        now += PUBLIC_API_TTL_MS + 1
        const second = renderHook(() => usePublicApiEnabled())
        expect(mockAvailability).toHaveBeenCalledTimes(2)
        await act(async () => {
          jest.advanceTimersByTime(10_000)
        })
        expect(second.result.current).toBe(true)
        expect(mockAvailability).toHaveBeenCalledTimes(2)
      } finally {
        jest.useRealTimers()
      }
    })
  })

  describe('retrying a failed first call', () => {
    beforeEach(() => jest.useFakeTimers())
    afterEach(() => jest.useRealTimers())

    const advance = async (ms: number) => {
      await act(async () => {
        jest.advanceTimersByTime(ms)
      })
    }

    it('shows true when the call fails twice and then succeeds', async () => {
      mockAvailability
        .mockRejectedValueOnce(new Error('boom'))
        .mockRejectedValueOnce(new Error('boom'))
        .mockResolvedValueOnce({ enabled: true })
      const { result } = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(result.current).toBe(false))
      expect(mockAvailability).toHaveBeenCalledTimes(1)

      // No retry before the first backoff (1 s) has passed.
      await advance(999)
      expect(mockAvailability).toHaveBeenCalledTimes(1)
      await advance(1)
      expect(mockAvailability).toHaveBeenCalledTimes(2)
      expect(result.current).toBe(false)

      await advance(PUBLIC_API_RETRY_DELAYS_MS[1])
      expect(mockAvailability).toHaveBeenCalledTimes(3)
      expect(result.current).toBe(true)

      // A success stops the retries.
      await advance(60_000)
      expect(mockAvailability).toHaveBeenCalledTimes(3)
    })

    it('gives up after 3 retries and reads false', async () => {
      mockAvailability.mockRejectedValue(new Error('boom'))
      const { result } = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(result.current).toBe(false))

      for (const delay of PUBLIC_API_RETRY_DELAYS_MS) await advance(delay)
      expect(mockAvailability).toHaveBeenCalledTimes(4)

      await advance(60_000)
      expect(mockAvailability).toHaveBeenCalledTimes(4)
      expect(result.current).toBe(false)
    })

    it('cancels pending retries on unmount', async () => {
      mockAvailability.mockRejectedValue(new Error('boom'))
      const { result, unmount } = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(result.current).toBe(false))
      unmount()

      await advance(60_000)
      expect(mockAvailability).toHaveBeenCalledTimes(1)
    })

    it('cancels pending retries when the user changes', async () => {
      mockAvailability.mockRejectedValueOnce(new Error('boom'))
      const { result, rerender } = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(result.current).toBe(false))

      mockAvailability.mockResolvedValueOnce({ enabled: true })
      mockAuth = { user: { id: 'user-2' }, isLoading: false }
      rerender()
      await waitFor(() => expect(result.current).toBe(true))

      await advance(60_000)
      expect(mockAvailability).toHaveBeenCalledTimes(2)
    })

    it('does not run a retry in parallel with a request in flight', async () => {
      mockAvailability.mockRejectedValueOnce(new Error('boom'))
      const a = renderHook(() => usePublicApiEnabled())
      await waitFor(() => expect(a.result.current).toBe(false))

      let resolve: (v: { enabled: boolean }) => void = () => {}
      mockAvailability.mockReturnValueOnce(
        new Promise((r) => {
          resolve = r
        }),
      )
      // A second consumer starts a request; the first one's retry fires
      // while it is still in flight and must join it.
      const b = renderHook(() => usePublicApiEnabled())
      expect(mockAvailability).toHaveBeenCalledTimes(2)
      await advance(PUBLIC_API_RETRY_DELAYS_MS[0])
      expect(mockAvailability).toHaveBeenCalledTimes(2)

      await act(async () => {
        resolve({ enabled: true })
      })
      expect(a.result.current).toBe(true)
      expect(b.result.current).toBe(true)
      await advance(60_000)
      expect(mockAvailability).toHaveBeenCalledTimes(2)
    })
  })
})
