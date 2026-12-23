import {
  TRANSIENT_RETRY_DELAYS_MS,
  apiErrorStatus,
  isTransientApiError,
  withTransientRetry,
} from '../transientRetry'

function httpError(status: number, detail?: unknown) {
  const error = new Error(`HTTP error! status: ${status}`) as any
  error.response = { status, data: detail === undefined ? null : { detail } }
  return error
}

function networkError() {
  const error = new Error('unreachable')
  error.name = 'NetworkError'
  return error
}

describe('isTransientApiError', () => {
  it('repeats a 5xx and a missing answer', () => {
    expect(isTransientApiError(httpError(500))).toBe(true)
    expect(isTransientApiError(httpError(503))).toBe(true)
    expect(isTransientApiError(networkError())).toBe(true)
    expect(isTransientApiError(new TypeError('Failed to fetch'))).toBe(true)
    const aborted = new Error('aborted')
    aborted.name = 'AbortError'
    expect(isTransientApiError(aborted)).toBe(true)
  })

  it('never repeats a refusal or a bug', () => {
    for (const status of [400, 401, 403, 404, 409, 422, 429]) {
      expect(isTransientApiError(httpError(status))).toBe(false)
    }
    expect(isTransientApiError(new Error('plain bug'))).toBe(false)
    expect(isTransientApiError('nope')).toBe(false)
    expect(isTransientApiError(null)).toBe(false)
  })

  it('reads the status of an API client error', () => {
    expect(apiErrorStatus(httpError(404))).toBe(404)
    expect(apiErrorStatus(networkError())).toBeUndefined()
    expect(apiErrorStatus(undefined)).toBeUndefined()
  })
})

describe('withTransientRetry', () => {
  const noSleep = jest.fn(() => Promise.resolve())

  beforeEach(() => noSleep.mockClear())

  it('waits 1, 2 and 4 seconds by default', () => {
    expect(TRANSIENT_RETRY_DELAYS_MS).toEqual([1000, 2000, 4000])
  })

  it('returns the first answer that succeeds', async () => {
    const request = jest
      .fn()
      .mockRejectedValueOnce(httpError(502))
      .mockRejectedValueOnce(networkError())
      .mockResolvedValueOnce('ok')
    await expect(withTransientRetry(request, { sleep: noSleep })).resolves.toBe(
      'ok',
    )
    expect(request).toHaveBeenCalledTimes(3)
    expect(noSleep.mock.calls).toEqual([[1000], [2000]])
  })

  it('throws the last transient error after four attempts', async () => {
    const last = httpError(503)
    const request = jest
      .fn()
      .mockRejectedValueOnce(httpError(500))
      .mockRejectedValueOnce(httpError(502))
      .mockRejectedValueOnce(httpError(504))
      .mockRejectedValueOnce(last)
    await expect(withTransientRetry(request, { sleep: noSleep })).rejects.toBe(
      last,
    )
    expect(request).toHaveBeenCalledTimes(4)
    expect(noSleep.mock.calls).toEqual([[1000], [2000], [4000]])
  })

  it('throws a refusal at once', async () => {
    const refusal = httpError(409, { code: 'timer_completed' })
    const request = jest.fn().mockRejectedValue(refusal)
    await expect(withTransientRetry(request, { sleep: noSleep })).rejects.toBe(
      refusal,
    )
    expect(request).toHaveBeenCalledTimes(1)
    expect(noSleep).not.toHaveBeenCalled()
  })

  it('stops repeating once the caller says so', async () => {
    let stopped = false
    const request = jest.fn().mockImplementation(() => {
      stopped = true
      return Promise.reject(httpError(503))
    })
    await expect(
      withTransientRetry(request, {
        sleep: noSleep,
        shouldStop: () => stopped,
      }),
    ).rejects.toMatchObject({ response: { status: 503 } })
    expect(request).toHaveBeenCalledTimes(1)
  })
})
