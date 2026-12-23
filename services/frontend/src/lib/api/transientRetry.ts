/**
 * Repeating a request that failed for a passing reason: the API or its
 * database restarting during a deploy (a 5xx) or a connection that dropped
 * (a network error, no answer at all). A refusal the server meant (a 4xx)
 * is never repeated.
 *
 * The exam pages use it where giving up has a cost: the strict timer's own
 * hand-in at 0:00 and the timer status that decides whether the timer
 * starts. The API client already repeats an idempotent request after a
 * 502/503 for about three seconds; this covers a longer outage and the
 * POST of a hand-in, which the client sends only once.
 */

/** Waits between the attempts: four attempts over about seven seconds. */
export const TRANSIENT_RETRY_DELAYS_MS = [1000, 2000, 4000]

/** The HTTP status of a thrown API client error, if the server answered. */
export function apiErrorStatus(error: unknown): number | undefined {
  const status = (error as { response?: { status?: unknown } } | null)?.response
    ?.status
  return typeof status === 'number' ? status : undefined
}

/**
 * Whether `error` is worth another attempt: no answer from the server
 * (network error, timeout) or a 5xx. Errors that are not API errors at all
 * (a bug in the caller) are not.
 */
export function isTransientApiError(error: unknown): boolean {
  const status = apiErrorStatus(error)
  if (status !== undefined) return status >= 500
  if (!(error instanceof Error)) return false
  return (
    error.name === 'NetworkError' ||
    error.name === 'AbortError' ||
    error.name === 'TimeoutError' ||
    error instanceof TypeError
  )
}

const defaultSleep = (ms: number) =>
  new Promise<void>((resolve) => setTimeout(resolve, ms))

/**
 * `request()`, repeated after each of `delays` while it fails with a
 * transient error; the last error is thrown. Any other error is thrown at
 * once. `shouldStop` is asked before each repeat (a page that unmounted
 * stops repeating, and the last error is thrown).
 */
export async function withTransientRetry<T>(
  request: () => Promise<T>,
  {
    delays = TRANSIENT_RETRY_DELAYS_MS,
    sleep = defaultSleep,
    shouldStop,
  }: {
    delays?: number[]
    sleep?: (ms: number) => Promise<void>
    shouldStop?: () => boolean
  } = {},
): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await request()
    } catch (error) {
      if (
        attempt >= delays.length ||
        !isTransientApiError(error) ||
        shouldStop?.()
      ) {
        throw error
      }
      await sleep(delays[attempt])
      if (shouldStop?.()) throw error
    }
  }
}
