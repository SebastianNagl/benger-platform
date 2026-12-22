/**
 * Base API client for BenGER
 * Provides common functionality for all resource-specific API clients
 *
 * Issue #171:  with connection pooling and request management
 */

import { reportFeatureDisabled } from '@/lib/featureFlags/disabled'
import {
  hasSebJsApi,
  reportSebRefusal,
  sebKeysReady,
  sebRequestHeaders,
} from '@/lib/seb'
import logger from '@/lib/utils/logger'
import { translate } from '@/lib/utils/translate'
import { formatErrorDetail } from './errors'

/** A failed fetch, named so error boundaries can recognise it in any UI language. */
function networkError(url: string): Error {
  const error = new Error(translate('errors.api.networkUnreachable', { url }))
  error.name = 'NetworkError'
  return error
}

/**
 * What a token refresh came to. Only a 502, 503 or 504 (the API or its
 * database restarting) or a network error without any answer decided
 * nothing about the session ('unavailable'): the cookie still holds, and
 * signing the user out for it sent students to /login in the middle of an
 * exam. Every other failed answer (401, 403, but also 400, 429, 500 and
 * any other status) ends the session ('refused'), as before.
 */
export type RefreshOutcome = 'refreshed' | 'refused' | 'unavailable'

/**
 * Waits between the attempts of an unavailable refresh: 15 s in all, longer
 * than a PostgreSQL restart (about 12 s).
 */
export const REFRESH_RETRY_DELAYS_MS = [1000, 2000, 4000, 8000]

/**
 * The error a request ends with when its session could not be refreshed
 * because the server was unavailable: shaped like a 503, which callers
 * treat as "try again later", never as signed out.
 */
function sessionUnavailableError(): Error {
  const error = new Error(translate('errors.api.sessionUnavailable')) as any
  error.name = 'SessionUnavailableError'
  error.response = {
    status: 503,
    statusText: 'Service Unavailable',
    data: null,
  }
  return error
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

// Server-side vs client-side API URL handling
function getApiBaseUrl(): string {
  // Server-side (SSR) - use direct API container URL
  if (typeof window === 'undefined') {
    // Use environment variable if available (for E2E tests), otherwise default
    const apiBaseUrl =
      process.env.INTERNAL_API_URL ||
      process.env.API_BASE_URL ||
      'http://api:8000'
    return `${apiBaseUrl}/api`
  }

  // Client-side - ALWAYS use Next.js proxy, never direct API access
  return '/api'
}

// Maximum concurrent requests to prevent resource exhaustion
// Increased from 3 to 10 to improve page load performance
const MAX_CONCURRENT_REQUESTS = 10
export const REQUEST_TIMEOUT = 30000 // 30 seconds
// Default for multipart (FormData) bodies: a stack of phone photos over a
// slow exam-room uplink takes minutes, not seconds. Exported so callers can
// name it when they pass `timeoutMs` explicitly.
export const UPLOAD_REQUEST_TIMEOUT = 180000 // 3 minutes
// A 429 with a longer Retry-After is not retried automatically.
const MAX_AUTO_RETRY_AFTER_SECONDS = 10

// Enhanced cache for GET requests with user validation
interface CacheEntry {
  data: any
  timestamp: number
  userId: string | null // Track which user this cache entry belongs to
}

const CACHE_TTL = 30000 // 30 seconds cache for GET requests

// How long a request may wait in the queue for a free slot before it fails.
// Ordinary requests abort after REQUEST_TIMEOUT, so a longer wait means a
// slot leaked; failing loudly beats hanging the page. Uploads may hold a
// slot for up to UPLOAD_REQUEST_TIMEOUT, but a page never runs ten at once.
const SLOT_WAIT_TIMEOUT = 2 * REQUEST_TIMEOUT

// Monotonic counter so two identical requests in the same millisecond do not
// share one slot id in `activeRequests`.
let requestSequence = 0

/** `fetch` options plus the client's own per-request switches. */
export type ApiRequestOptions = RequestInit & {
  /**
   * Repeat the request (twice, after 1 s and 2 s) when it answers 502/503.
   * Default true. Pass false for requests that create work, such as an
   * upload that starts a job: a 503 there can mean the job was stored but
   * not dispatched, and a repeat then only reports a confusing conflict.
   */
  retryUnavailable?: boolean
  /**
   * Abort the request after this many milliseconds. Defaults to
   * REQUEST_TIMEOUT (30 s), or UPLOAD_REQUEST_TIMEOUT (180 s) when the body
   * is FormData. Ignored when the caller passes its own `signal`.
   */
  timeoutMs?: number
}

/** How long one attempt of `options` may run before it is aborted. */
function requestTimeoutMs(options: ApiRequestOptions): number {
  if (options.timeoutMs !== undefined) return options.timeoutMs
  return options.body instanceof FormData
    ? UPLOAD_REQUEST_TIMEOUT
    : REQUEST_TIMEOUT
}

/** What one fetch attempt asks `request` to do next. */
type AttemptOutcome =
  | { kind: 'done'; value: any }
  | { kind: 'retry'; delay: number }
  | { kind: 'refresh'; error: Error }

// One GET cache for every client instance. The app holds several instances
// side by side (the global apiClient, the provider's ApiClient, each one's
// resource clients, standalone exports like organizationsAPI), and pages
// routinely read through one and write through another. With a cache per
// instance, a write only invalidated the writer's own entries, so the
// post-mutation refetch served the reader's stale copy until a reload.
const sharedCache = {
  responses: new Map<string, CacheEntry>(),
  lastKnownUserId: null as string | null,
}

// One token refresh at a time for the whole app: every resource client, and
// the session timer in AuthContext, wait for the same request. ``expiresIn``
// is the access-token lifetime (seconds) the last refresh reported.
const sharedSession = {
  refresh: null as Promise<RefreshOutcome> | null,
  expiresIn: null as number | null,
}

export class BaseApiClient {
  private onAuthFailure?: () => void
  private activeRequests = new Set<string>()
  private requestQueue: Array<() => void> = []
  /** Queue wait limit in ms; an instance field so tests can shorten it. */
  protected slotWaitTimeoutMs = SLOT_WAIT_TIMEOUT
  private responseCache = sharedCache.responses

  private get lastKnownUserId(): string | null {
    return sharedCache.lastKnownUserId
  }

  private set lastKnownUserId(userId: string | null) {
    sharedCache.lastKnownUserId = userId
  }

  /**
   * Clear the response cache (useful after mutations)
   */
  clearCache() {
    this.responseCache.clear()
    // Also reset the last known user ID to force re-validation
    this.lastKnownUserId = null
    logger.debug('Response cache cleared and user ID reset')
  }

  /**
   * Clear cache entries for a specific user
   */
  clearUserCache(userId: string) {
    const keysToDelete: string[] = []
    this.responseCache.forEach((value, key) => {
      // Clear entries that match the user ID in the key or in the entry metadata
      if (key.startsWith(`${userId}-`) || value.userId === userId) {
        keysToDelete.push(key)
      }
    })
    keysToDelete.forEach((key) => this.responseCache.delete(key))
    logger.debug(
      `Cleared cache for user ${userId}: ${keysToDelete.length} entries removed`,
    )
  }

  /**
   * Clear cache entries matching an endpoint pattern
   * @param pattern - Endpoint pattern to match (e.g., '/organizations/123' or '/organizations/123/members')
   */
  invalidateCache(pattern: string | RegExp) {
    const keysToDelete: string[] = []
    this.responseCache.forEach((value, key) => {
      // Extract the endpoint from the cache key (format: "userId-METHOD-endpoint")
      const parts = key.split('-')
      if (parts.length >= 3) {
        const endpoint = parts.slice(2).join('-') // Rejoin in case endpoint contains dashes

        if (typeof pattern === 'string') {
          // For string patterns, check if the endpoint includes the pattern
          // Note: This is intentionally broad - invalidating '/organizations' will also
          // invalidate '/organizations/123', '/organizations/456', etc.
          // This ensures related caches are cleared but may invalidate more than strictly necessary
          if (endpoint.includes(pattern)) {
            keysToDelete.push(key)
          }
        } else {
          // For regex patterns, test against the endpoint
          if (pattern.test(endpoint)) {
            keysToDelete.push(key)
          }
        }
      }
    })

    keysToDelete.forEach((key) => this.responseCache.delete(key))
    logger.debug(
      `Invalidated cache for pattern ${pattern}: ${keysToDelete.length} entries removed`,
    )
  }

  /**
   * Invalidate related cache entries after a mutation
   * @param mutationEndpoint - The endpoint that was mutated
   */
  private invalidateRelatedCache(mutationEndpoint: string) {
    // A real-name switch changes the names of every list and grid the
    // viewer may open (member lists, results, exports) and the switch's
    // own history; drop every cached GET instead of serving old names.
    if (
      /^\/organizations\/[^\/]+(\/groups\/[^\/]+)?\/real-names$/.test(
        mutationEndpoint,
      )
    ) {
      this.clearCache()
      return
    }

    // Extract the resource path from the mutation endpoint
    // For example: /organizations/123/members/456 -> /organizations/123
    const segments = mutationEndpoint.split('/')

    // Build progressive patterns to invalidate
    const patterns: string[] = []

    // Always invalidate the exact endpoint
    patterns.push(mutationEndpoint)

    // For organization member operations, invalidate the organization and members list
    if (
      mutationEndpoint.includes('/organizations/') &&
      mutationEndpoint.includes('/members')
    ) {
      const orgMatch = mutationEndpoint.match(/\/organizations\/([^\/]+)/)
      if (orgMatch) {
        patterns.push(`/organizations/${orgMatch[1]}`)
        patterns.push(`/organizations/${orgMatch[1]}/members`)
      }
    }

    // For invitation operations, invalidate related organization data
    if (mutationEndpoint.includes('/invitations/')) {
      const orgMatch = mutationEndpoint.match(/\/organizations\/([^\/]+)/)
      if (orgMatch) {
        patterns.push(`/organizations/${orgMatch[1]}`)
        patterns.push(`/organizations/${orgMatch[1]}/members`)
        patterns.push(`/organizations/${orgMatch[1]}/invitations`)
      }
      // Also invalidate invitation lists
      patterns.push('/invitations')
    }

    // For organization updates, invalidate the organization list
    if (mutationEndpoint.match(/^\/organizations\/[^\/]+$/)) {
      patterns.push('/organizations')
    }

    // Group writes (edits, jurisdiction, members) show up in the org's
    // group list; without this the dialog's refetch served the old list
    // from the 30s cache.
    const orgGroupsMatch = mutationEndpoint.match(
      /^\/organizations\/([^\/]+)\/groups\b/,
    )
    if (orgGroupsMatch) {
      patterns.push(`/organizations/${orgGroupsMatch[1]}/groups`)
    }

    // For user API key operations, invalidate the status endpoint
    if (mutationEndpoint.includes('/users/api-keys/')) {
      patterns.push('/users/api-keys/status')
    }

    // For organization API key operations, invalidate the status and settings endpoints
    if (
      mutationEndpoint.includes('/organizations/') &&
      mutationEndpoint.includes('/api-keys/')
    ) {
      const orgMatch = mutationEndpoint.match(/\/organizations\/([^\/]+)/)
      if (orgMatch) {
        patterns.push(`/organizations/${orgMatch[1]}/api-keys`)
      }
    }

    // For project sub-resource mutations (generation-config / evaluation-config /
    // prompt-structures / etc.), invalidate the project itself so the parent
    // page's `fetchProject` doesn't read stale nested config from the 30s
    // cache. Without this, adding/removing a prompt structure required a
    // page refresh before the count badge / model lists reflected reality.
    const projectMatch = mutationEndpoint.match(/^\/projects\/([^\/]+)\//)
    if (projectMatch) {
      patterns.push(`/projects/${projectMatch[1]}`)
    }

    // Notification mark-as-read / bulk mutations affect both the list
    // (`/notifications`) and the unread-count badge. Without this, the
    // post-mutation refetch in useNotifications.markAllAsRead cache-hits
    // the 30s GET entries and overwrites the optimistic update, so the
    // dropdown + bell badge stay stale until the page is reloaded.
    if (
      mutationEndpoint === '/notifications/mark-all-read' ||
      mutationEndpoint.startsWith('/notifications/mark-read/') ||
      mutationEndpoint === '/notifications/bulk/mark-read' ||
      mutationEndpoint === '/notifications/bulk/delete'
    ) {
      // Prefix match: the list (`/notifications?limit=...`), the
      // unread-count badge and the grouped and summary views.
      patterns.push('/notifications')
    }

    // Custom-model (BYOM) writes: edits, visibility, deletes and credential
    // changes all show up in the list payloads (base_url, has_credential,
    // has_org_credential). Without this the post-save refetch served the
    // old list from the 30s cache.
    if (mutationEndpoint.startsWith('/custom-models')) {
      patterns.push('/custom-models')
    }
    const orgCustomModelsMatch = mutationEndpoint.match(
      /^\/organizations\/([^\/]+)\/custom-models/,
    )
    if (orgCustomModelsMatch) {
      patterns.push(`/organizations/${orgCustomModelsMatch[1]}/custom-models`)
    }

    // Global data-page bulk writes change rows of the cross-project task
    // listing; without this the post-mutation refetch served the stale
    // page from the 30s cache.
    if (mutationEndpoint.startsWith('/data/bulk-')) {
      patterns.push('/data/?')
    }

    // Invalidate each pattern
    patterns.forEach((pattern) => {
      this.invalidateCache(pattern)
    })
  }

  /**
   * Validate if a cache entry belongs to the current user
   */
  private validateCacheEntry(
    entry: CacheEntry,
    currentUserId: string | null,
  ): boolean {
    // If entry has no user ID (old cache), invalidate it for safety
    if (entry.userId === undefined) {
      logger.debug('Cache entry has no user ID, invalidating for safety')
      return false
    }

    // Check if the cache entry belongs to the current user
    if (entry.userId !== currentUserId) {
      logger.warn(
        `Cache entry user mismatch: expected ${currentUserId}, got ${entry.userId} - clearing entire cache`,
      )
      // Clear entire cache on user mismatch to prevent any pollution
      this.clearCache()
      return false
    }

    // Check if the cache entry is still within TTL
    if (Date.now() - entry.timestamp >= CACHE_TTL) {
      logger.debug('Cache entry expired')
      return false
    }

    return true
  }

  /**
   * Set callback for authentication failures
   */
  setAuthFailureHandler(handler: () => void) {
    this.onAuthFailure = handler
  }

  /**
   * Refresh the session, sharing a refresh that is already on its way (from
   * any client). Resolves true when the server issued new tokens.
   */
  refreshSession(): Promise<boolean> {
    return this.refreshSessionOutcome().then(
      (outcome) => outcome === 'refreshed',
    )
  }

  /**
   * Like `refreshSession`, but tells a refused session (sign the user out)
   * from a server that could not be reached (keep the session, try later).
   */
  refreshSessionOutcome(): Promise<RefreshOutcome> {
    if (!sharedSession.refresh) {
      sharedSession.refresh = this.refreshAccessToken().finally(() => {
        sharedSession.refresh = null
      })
    }
    return sharedSession.refresh
  }

  /**
   * Lifetime in seconds of the access token the last refresh issued, or
   * null while no refresh has reported one.
   */
  sessionLifetimeSeconds(): number | null {
    return sharedSession.expiresIn
  }

  /**
   * Refresh the access token with the refresh cookie. An unavailable server
   * is asked again after each of REFRESH_RETRY_DELAYS_MS.
   */
  private async refreshAccessToken(): Promise<RefreshOutcome> {
    for (let attempt = 0; ; attempt++) {
      const outcome = await this.refreshOnce()
      if (
        outcome !== 'unavailable' ||
        attempt >= REFRESH_RETRY_DELAYS_MS.length
      ) {
        return outcome
      }
      await sleep(REFRESH_RETRY_DELAYS_MS[attempt])
    }
  }

  private async refreshOnce(): Promise<RefreshOutcome> {
    let response: Response | undefined
    try {
      response = await fetch(`${getApiBaseUrl()}/auth/refresh`, {
        method: 'POST',
        credentials: 'include', // Include refresh token cookie
        headers: {
          'Content-Type': 'application/json',
        },
      })
    } catch {
      // No answer at all (network, a frontend pod going away).
      return 'unavailable'
    }
    if (!response) return 'unavailable'

    if (response.ok) {
      // New tokens are set as cookies by the server; the body names
      // their lifetime.
      try {
        const body = await response.json()
        if (typeof body?.expires_in === 'number' && body.expires_in > 0) {
          sharedSession.expiresIn = body.expires_in
        }
      } catch {
        // A body that is not JSON still means a successful refresh.
      }
      return 'refreshed'
    }
    return [502, 503, 504].includes(response.status) ? 'unavailable' : 'refused'
  }

  /**
   * Special request method for authentication checks that doesn't log 401 errors
   * as they are expected for unauthenticated users
   */
  protected async authCheckRequest(
    endpoint: string,
    options: RequestInit = {},
    retriedAfterRefresh = false,
    unavailableAttempt = 0,
  ): Promise<any> {
    const url = `${getApiBaseUrl()}${endpoint}`
    const isFormData = options.body instanceof FormData
    const method = options.method || 'GET'

    if (hasSebJsApi()) await sebKeysReady()
    const headers: Record<string, string> = { ...sebRequestHeaders() }

    // Only set Content-Type for JSON requests, not for FormData
    if (!isFormData) {
      headers['Content-Type'] = 'application/json'
    }

    // SECURITY FIX: Removed localStorage token fallback
    // Authentication now relies entirely on HttpOnly cookies for XSS protection
    // The browser automatically includes cookies with 'credentials: include'

    try {
      const response = await fetch(url, {
        ...options,
        credentials: 'include', // Include cookies for HttpOnly JWT
        headers: {
          ...headers,
          ...options.headers,
        },
      })

      if (!response.ok) {
        // For auth checks, 401 is an expected response for unauthenticated users
        if (response.status === 401) {
          // An expired access token with a live refresh token is still a
          // session: refresh once and retry, like request() does. Without
          // this a page load after the access token expired sent signed-in
          // users to /login while the refresh (fired by a parallel
          // request) was still on its way.
          if (!retriedAfterRefresh) {
            const outcome = await this.refreshSessionOutcome()
            if (outcome === 'refreshed') {
              return this.authCheckRequest(endpoint, options, true)
            }
            // The server could not be reached: not proof of a dead session.
            if (outcome === 'unavailable') throw sessionUnavailableError()
          }
          throw new Error('Unauthenticated')
        }

        // 502/503: the API or its database is restarting (a deploy). The
        // session check is asked again, so a page loaded in that moment
        // does not take a signed-in user for a signed-out one.
        if (
          [502, 503].includes(response.status) &&
          unavailableAttempt < REFRESH_RETRY_DELAYS_MS.length
        ) {
          await sleep(REFRESH_RETRY_DELAYS_MS[unavailableAttempt])
          return this.authCheckRequest(
            endpoint,
            options,
            retriedAfterRefresh,
            unavailableAttempt + 1,
          )
        }

        let errorMessage = `HTTP error! status: ${response.status}`
        try {
          const errorText = await response.text()
          if (errorText) {
            errorMessage += ` - ${errorText}`
          }
        } catch (e) {
          logger.debug('Could not read error text from response')
        }
        throw new Error(errorMessage)
      }

      // Handle 204 No Content responses
      if (response.status === 204) {
        // Invalidate related cache after successful mutations (204 is common for DELETE)
        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
          this.invalidateRelatedCache(endpoint)
          logger.debug(
            `Cache invalidated after ${method} to ${endpoint} (204 response)`,
          )
        }
        return undefined
      }

      const contentType = response.headers.get('content-type')
      if (contentType && contentType.includes('application/json')) {
        const text = await response.text()
        if (!text) {
          return null
        }
        try {
          return JSON.parse(text)
        } catch (jsonError) {
          logger.error('Failed to parse JSON response:', jsonError)
          throw new Error(
            translate('errors.api.invalidJson', { error: String(jsonError) }),
          )
        }
      }
      return response.text()
    } catch (error) {
      // Handle network errors and other fetch failures
      if (error instanceof TypeError && error.message.includes('fetch')) {
        throw networkError(url)
      }
      // Re-throw other errors as-is
      throw error
    }
  }

  /**
   * Process request queue when a request completes
   */
  private processRequestQueue() {
    while (
      this.requestQueue.length > 0 &&
      this.activeRequests.size < MAX_CONCURRENT_REQUESTS
    ) {
      const nextRequest = this.requestQueue.shift()
      if (nextRequest) {
        nextRequest()
      }
    }
  }

  /**
   * Wait for an available request slot. Rejects after `slotWaitTimeoutMs`
   * so a wedged slot can never leave a request pending forever.
   */
  private waitForRequestSlot(requestId: string): Promise<void> {
    if (this.activeRequests.size < MAX_CONCURRENT_REQUESTS) {
      this.activeRequests.add(requestId)
      return Promise.resolve()
    }

    return new Promise((resolve, reject) => {
      const grant = () => {
        clearTimeout(timer)
        this.activeRequests.add(requestId)
        resolve()
      }
      const timer = setTimeout(() => {
        const index = this.requestQueue.indexOf(grant)
        if (index !== -1) this.requestQueue.splice(index, 1)
        const error = new Error(translate('errors.api.requestQueueTimeout'))
        error.name = 'RequestQueueTimeoutError'
        reject(error)
      }, this.slotWaitTimeoutMs)
      this.requestQueue.push(grant)
    })
  }

  private releaseRequestSlot(requestId: string) {
    this.activeRequests.delete(requestId)
    this.processRequestQueue()
  }

  /**
   * Send a request through the GET cache, the concurrency limiter and the
   * retry policy.
   *
   * Retries (502/503, 429, network errors, one token refresh after a 401)
   * run as a loop, and every attempt holds a request slot only while its
   * fetch is in flight: the slot is released before backing off or
   * refreshing, so retries can never wait on slots held by their own
   * parents.
   *
   * Pass `cache: 'no-store'` in `options` for live data (status, progress,
   * job polls): the response is then neither read from nor written to the
   * 30 s GET cache.
   *
   * Pass `retryUnavailable: false` for expensive requests whose 502/503
   * means the work itself failed rather than a restart: the error then
   * reaches the caller after one attempt instead of being repeated.
   *
   * Pass `timeoutMs` to change how long one attempt may take (see
   * `ApiRequestOptions`); FormData uploads get UPLOAD_REQUEST_TIMEOUT.
   */
  protected async request(
    endpoint: string,
    requestOptions: ApiRequestOptions = {},
    isRetry: boolean = false,
    retryCount: number = 0,
  ): Promise<any> {
    const { retryUnavailable = true, timeoutMs, ...options } = requestOptions
    const timeout = requestTimeoutMs({ ...options, timeoutMs })
    const apiBaseUrl = getApiBaseUrl()
    const url = `${apiBaseUrl}${endpoint}`
    const method = options.method || 'GET'
    const bypassCache = options.cache === 'no-store'

    // Get the current user ID from localStorage
    const userId =
      typeof window !== 'undefined'
        ? localStorage.getItem('benger_last_session_user')
        : null

    // Detect user change and clear cache if needed
    if (this.lastKnownUserId !== null && this.lastKnownUserId !== userId) {
      logger.warn(
        `User changed from ${this.lastKnownUserId} to ${userId} - clearing cache`,
      )
      this.clearCache()
    }
    this.lastKnownUserId = userId

    // Always include userId in cache key, use 'anonymous' for no user
    const cacheKey = `${userId || 'anonymous'}-${method}-${endpoint}`

    if (method === 'GET' && !isRetry && !bypassCache) {
      const cached = this.responseCache.get(cacheKey)
      if (cached) {
        // Validate that the cache entry belongs to the current user
        if (this.validateCacheEntry(cached, userId)) {
          logger.debug(`Cache hit for ${cacheKey} (user: ${userId})`)
          return cached.data
        }
        // Cache entry is invalid or belongs to different user, remove it
        logger.debug(`Cache invalidated for ${cacheKey}, removing stale entry`)
        this.responseCache.delete(cacheKey)
      }
    }

    let attempt = retryCount
    let refreshed = isRetry
    for (;;) {
      requestSequence += 1
      const requestId = `${method}-${endpoint}-${requestSequence}`
      await this.waitForRequestSlot(requestId)

      let outcome: AttemptOutcome
      try {
        outcome = await this.attemptRequest(
          url,
          endpoint,
          options,
          method,
          cacheKey,
          bypassCache,
          attempt,
          refreshed,
          retryUnavailable,
          timeout,
        )
      } finally {
        this.releaseRequestSlot(requestId)
      }

      if (outcome.kind === 'done') return outcome.value

      if (outcome.kind === 'retry') {
        await new Promise((resolve) => setTimeout(resolve, outcome.delay))
        attempt += 1
        continue
      }

      // outcome.kind === 'refresh': one token refresh, then retry once.
      // Ensure only one refresh happens at a time
      const refreshOutcome = await this.refreshSessionOutcome()
      if (refreshOutcome === 'refreshed') {
        refreshed = true
        continue
      }
      // A refresh the server could not answer (database restart) keeps the
      // session: the caller sees a retryable 503, the user stays signed in.
      if (refreshOutcome === 'unavailable') {
        throw sessionUnavailableError()
      }
      if (this.onAuthFailure) {
        this.onAuthFailure()
      }
      throw outcome.error
    }
  }

  /**
   * One fetch attempt. Returns the parsed body, or tells `request` to retry
   * (after a delay) or to refresh the token first. Never sleeps or recurses
   * itself, so the caller can release the request slot in between.
   */
  private async attemptRequest(
    url: string,
    endpoint: string,
    options: RequestInit,
    method: string,
    cacheKey: string,
    bypassCache: boolean,
    retryCount: number,
    isRetry: boolean,
    retryUnavailable: boolean,
    timeoutMs: number,
  ): Promise<AttemptOutcome> {
    const isFormData = options.body instanceof FormData
    try {
      // API Request in progress. Safe Exam Browser proof first, so SEB exams
      // verify on macOS / iOS too (see lib/seb.ts). Inside SEB the keys are
      // read only once SEB has computed them for the current page.
      if (hasSebJsApi()) await sebKeysReady()
      const headers: Record<string, string> = { ...sebRequestHeaders() }

      // Only set Content-Type for JSON requests, not for FormData
      if (!isFormData) {
        headers['Content-Type'] = 'application/json'
      }

      // Create AbortController for timeout if not provided
      const controller = new AbortController()
      const signal = options.signal || controller.signal
      const timeoutId = !options.signal
        ? setTimeout(() => controller.abort(), timeoutMs)
        : undefined

      const response = await fetch(url, {
        ...options,
        signal,
        credentials: 'include', // Include cookies for HttpOnly JWT
        headers: {
          ...headers,
          ...options.headers,
        },
      })

      // Clear timeout if request completes
      if (timeoutId) {
        clearTimeout(timeoutId)
      }

      if (!response.ok) {
        // Special handling for logout endpoint - 401 is expected
        if (endpoint === '/auth/logout' && response.status === 401) {
          return { kind: 'done', value: undefined }
        }

        // Parse error response to extract structured error data
        let errorData: any = null
        let errorMessage = `HTTP error! status: ${response.status}`

        try {
          const errorText = await response.text()
          if (errorText) {
            try {
              // Try to parse as JSON first
              errorData = JSON.parse(errorText)
              errorMessage =
                formatErrorDetail(errorData.detail) ||
                errorData.message ||
                errorMessage
            } catch {
              // If not JSON, use the text as-is
              errorMessage += ` - ${errorText}`
            }
          }
        } catch (e) {
          logger.debug('Could not read error text from response')
        }

        // A refusal at the Safe Exam Browser gate: let the exam page react.
        reportSebRefusal(response.status, errorData)
        // A feature switched off since the flags loaded: refetch them.
        reportFeatureDisabled(response.status, errorData)

        // 502/503 during service restarts: retry with 1 s, 2 s backoff
        if (
          retryUnavailable &&
          [502, 503].includes(response.status) &&
          retryCount < 2
        ) {
          return { kind: 'retry', delay: (retryCount + 1) * 1000 }
        }

        // Handle 429 rate limiting - retry with exponential backoff, but only
        // for short waits. A login lockout answers Retry-After: 900; sleeping
        // that out (three times) would freeze the form, so long waits go to
        // the caller, which shows rateLimitMessage().
        const retryAfterHeader =
          response.status === 429 ? response.headers.get('retry-after') : null
        const retryAfterSeconds = retryAfterHeader
          ? parseInt(retryAfterHeader, 10)
          : NaN
        if (
          response.status === 429 &&
          retryCount < 3 &&
          !(retryAfterSeconds > MAX_AUTO_RETRY_AFTER_SECONDS)
        ) {
          const delay = Number.isFinite(retryAfterSeconds)
            ? retryAfterSeconds * 1000
            : Math.pow(2, retryCount + 2) * 1000
          return { kind: 'retry', delay }
        }

        // Create axios-like error structure for better frontend compatibility
        const error = new Error(errorMessage) as any
        error.response = {
          status: response.status,
          statusText: response.statusText,
          data: errorData,
        }

        // 401: attempt one token refresh before triggering logout. Skip it
        // for endpoints where 401 is expected.
        const skipAuthFailureEndpoints = ['/auth/refresh', '/auth/logout']
        const shouldSkipAuthFailure = skipAuthFailureEndpoints.some((path) =>
          endpoint.includes(path),
        )
        if (response.status === 401 && !isRetry && !shouldSkipAuthFailure) {
          return { kind: 'refresh', error }
        }

        throw error
      }

      // Handle 204 No Content responses
      if (response.status === 204) {
        // Invalidate related cache after successful mutations (204 is common for DELETE)
        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
          this.invalidateRelatedCache(endpoint)
          logger.debug(
            `Cache invalidated after ${method} to ${endpoint} (204 response)`,
          )
        }
        return { kind: 'done', value: undefined }
      }

      const contentType = response.headers.get('content-type')
      const contentDisposition = response.headers.get('content-disposition')

      // Handle blob responses (binary files like ZIP, PDF, etc.)
      // Also handle CSV/TSV exports and any response with Content-Disposition: attachment
      // which indicates a file download
      if (
        (contentType &&
          (contentType.includes('application/zip') ||
            contentType.includes('application/octet-stream') ||
            contentType.includes('application/pdf') ||
            contentType.includes('text/csv') ||
            contentType.includes('text/tab-separated-values') ||
            contentType.startsWith('image/') ||
            contentType.startsWith('video/') ||
            contentType.startsWith('audio/'))) ||
        (contentDisposition && contentDisposition.includes('attachment'))
      ) {
        const blob = await response.blob()
        logger.debug(
          `Returning blob response with content-type: ${contentType}, content-disposition: ${contentDisposition}`,
        )
        return { kind: 'done', value: blob }
      }

      let result: any
      if (contentType && contentType.includes('application/json')) {
        // Handle JSON responses
        const text = await response.text()
        if (!text) {
          return { kind: 'done', value: null }
        }
        try {
          result = JSON.parse(text)
        } catch (jsonError) {
          logger.error('Failed to parse JSON response:', jsonError)
          throw new Error(
            translate('errors.api.invalidJson', { error: String(jsonError) }),
          )
        }
      } else {
        // Handle text responses
        result = await response.text()
      }

      // Cache successful GET responses with user validation
      if (method === 'GET' && !bypassCache) {
        // Get the current user ID at cache time to ensure consistency
        const currentUserId =
          typeof window !== 'undefined'
            ? localStorage.getItem('benger_last_session_user')
            : null
        this.responseCache.set(cacheKey, {
          data: result,
          timestamp: Date.now(),
          userId: currentUserId,
        })
        logger.debug(`Cached response for ${cacheKey} (user: ${currentUserId})`)
      }

      // Invalidate related cache after successful mutations
      if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
        this.invalidateRelatedCache(endpoint)
        logger.debug(`Cache invalidated after ${method} to ${endpoint}`)
      }

      return { kind: 'done', value: result }
    } catch (error) {
      // Network errors and other fetch failures: retry with 1 s, 2 s backoff
      if (error instanceof TypeError && error.message.includes('fetch')) {
        if (retryCount < 2) {
          return { kind: 'retry', delay: (retryCount + 1) * 1000 }
        }
        throw networkError(url)
      }
      // Re-throw other errors as-is
      throw error
    }
  }

  /**
   * Raw, unbuffered request that returns the live `Response`.
   *
   * Differs from `request` in three ways that matter for large downloads:
   * - It does NOT call `.blob()` / `.text()`, so the body is never buffered
   *   into memory — the caller streams `response.body` itself. A multi-GB
   *   export would otherwise exhaust browser memory.
   * - It imposes NO `REQUEST_TIMEOUT` abort. A legitimate export can stream
   *   for minutes; the 30s timeout on `request` would sever it mid-body and
   *   leave a silently-truncated file.
   * - It bypasses the response cache entirely.
   *
   * Auth (HttpOnly cookies + Bearer fallback) is applied exactly as in
   * `request`. The caller owns the returned stream
   * and is responsible for consuming or aborting it.
   */
  async requestRaw(
    endpoint: string,
    options: RequestInit = {},
  ): Promise<Response> {
    const url = `${getApiBaseUrl()}${endpoint}`
    const isFormData = options.body instanceof FormData
    if (hasSebJsApi()) await sebKeysReady()
    const headers: Record<string, string> = { ...sebRequestHeaders() }

    if (!isFormData) {
      headers['Content-Type'] = 'application/json'
    }

    const response = await fetch(url, {
      ...options,
      credentials: 'include',
      headers: {
        ...headers,
        ...options.headers,
      },
    })

    if (!response.ok) {
      let errorMessage = `HTTP error! status: ${response.status}`
      try {
        const errorText = await response.text()
        if (errorText) {
          try {
            const errorData = JSON.parse(errorText)
            reportSebRefusal(response.status, errorData)
            reportFeatureDisabled(response.status, errorData)
            errorMessage =
              formatErrorDetail(errorData.detail) ||
              errorData.message ||
              errorMessage
          } catch {
            errorMessage += ` - ${errorText}`
          }
        }
      } catch {
        logger.debug('Could not read error text from streaming response')
      }
      const error = new Error(errorMessage) as any
      error.response = {
        status: response.status,
        statusText: response.statusText,
      }
      throw error
    }

    return response
  }

  /**
   * HTTP convenience methods for testing and backward compatibility
   */
  async get(endpoint: string, options: ApiRequestOptions = {}): Promise<any> {
    return this.request(endpoint, {
      ...options,
      method: 'GET',
    })
  }

  async post(
    endpoint: string,
    data?: any,
    options: ApiRequestOptions = {},
  ): Promise<any> {
    // Handle FormData specially - don't JSON.stringify it
    let body: any
    if (data instanceof FormData) {
      body = data
    } else if (data !== undefined) {
      body = JSON.stringify(data)
    } else {
      body = options.body
    }

    return this.request(endpoint, {
      ...options,
      method: 'POST',
      body,
    })
  }

  async put(
    endpoint: string,
    data?: any,
    options: ApiRequestOptions = {},
  ): Promise<any> {
    return this.request(endpoint, {
      ...options,
      method: 'PUT',
      body: data ? JSON.stringify(data) : options.body,
    })
  }

  async patch(
    endpoint: string,
    data?: any,
    options: ApiRequestOptions = {},
  ): Promise<any> {
    return this.request(endpoint, {
      ...options,
      method: 'PATCH',
      body: data ? JSON.stringify(data) : options.body,
    })
  }

  async delete(
    endpoint: string,
    options: ApiRequestOptions = {},
  ): Promise<any> {
    return this.request(endpoint, {
      ...options,
      method: 'DELETE',
    })
  }
}
