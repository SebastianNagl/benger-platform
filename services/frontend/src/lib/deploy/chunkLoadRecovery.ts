/**
 * Recovery from a code chunk that no longer loads after a deploy.
 *
 * A page keeps the build it was loaded with. When it later needs a chunk
 * (a lazily loaded dialog, a client-side navigation) and that file is gone
 * from the server, the bundler's loader throws a ChunkLoadError. Previous
 * builds' files stay served for a while (the frontend's shared static
 * volume, infra/helm/benger/templates/deployment-frontend.yaml), so this is
 * rare, but a page left open over several releases still meets it. Instead
 * of the error card, the page saves any pending draft and reloads once into
 * the current build.
 *
 * The reload is guarded: a mark in sessionStorage allows one reload per
 * RELOAD_GUARD_MS, so a chunk that still fails after the reload shows the
 * error card instead of reloading in a loop. Without sessionStorage there is
 * no guard, so there is no automatic reload either. Nor is there one while
 * the server does not answer (offline, or the frontend itself restarting):
 * reloading then would replace a working page with the browser's error page.
 */

'use client'

import { flushPendingDrafts } from '@/lib/labeling/pendingDraftFlush'
import { useEffect, useState } from 'react'

export const RELOAD_MARK_KEY = 'benger_chunk_reload_at'
/** One automatic reload per this period; a failure after it shows the error. */
export const RELOAD_GUARD_MS = 60_000
/** How long the reachability check before the reload may take. */
const HEALTH_CHECK_TIMEOUT_MS = 5000

// Messages of a failed chunk or dynamic import: Turbopack (the bundler of
// Next 16, which also sets the name ChunkLoadError), webpack, and the native
// dynamic import() of Chromium, Firefox and Safari.
const CHUNK_ERROR_MESSAGES = [
  /Failed to load chunk/i,
  /Loading (CSS )?chunk [^\s]+ failed/i,
  /Failed to fetch dynamically imported module/i,
  /error loading dynamically imported module/i,
  /Importing a module script failed/i,
]

/** Whether `error` is a code chunk or dynamic import that failed to load. */
export function isChunkLoadError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const { name, message } = error as { name?: unknown; message?: unknown }
  if (name === 'ChunkLoadError') return true
  return (
    typeof message === 'string' &&
    CHUNK_ERROR_MESSAGES.some((pattern) => pattern.test(message))
  )
}

/** Whether the guard allows a reload now; false without sessionStorage. */
function reloadAllowed(now: number): boolean {
  try {
    const last = Number(window.sessionStorage.getItem(RELOAD_MARK_KEY))
    return !(Number.isFinite(last) && last > 0 && now - last < RELOAD_GUARD_MS)
  } catch {
    return false
  }
}

function markReload(now: number): boolean {
  try {
    window.sessionStorage.setItem(RELOAD_MARK_KEY, String(now))
    return true
  } catch {
    return false
  }
}

/** Whether the frontend answers, so a reload will load a page. */
async function serverReachable(): Promise<boolean> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), HEALTH_CHECK_TIMEOUT_MS)
  try {
    const response = await fetch('/api/health', {
      cache: 'no-store',
      signal: controller.signal,
    })
    return response.ok
  } catch {
    return false
  } finally {
    clearTimeout(timer)
  }
}

let recovering: Promise<boolean> | null = null

/**
 * Save pending drafts and reload into the current build, at most once per
 * RELOAD_GUARD_MS. Resolves true when the reload was started, false when the
 * page has to show the error instead. Concurrent calls share one attempt.
 */
export function recoverFromChunkLoadError(): Promise<boolean> {
  if (!recovering) {
    // The sessionStorage mark, not this promise, keeps a later failure from
    // reloading again; the page may outlive a reload the user cancelled at
    // a "leave this page?" prompt.
    recovering = attemptReload().finally(() => {
      recovering = null
    })
  }
  return recovering
}

async function attemptReload(): Promise<boolean> {
  if (typeof window === 'undefined') return false
  // The text first, whatever happens next.
  await flushPendingDrafts()
  if (!reloadAllowed(Date.now())) return false
  if (!(await serverReachable())) return false
  if (!markReload(Date.now())) return false
  window.location.reload()
  return true
}

/** A reload that has not replaced the page after this long did not happen. */
const RELOAD_STALL_MS = 10_000

/**
 * For error boundaries: true while a chunk-load `error` is being recovered
 * by a reload (render a short notice instead of the error card), false
 * otherwise, also once the guard or the server refused the reload or the
 * page is still there RELOAD_STALL_MS after it (a cancelled leave prompt).
 */
export function useChunkLoadRecovery(error: unknown): boolean {
  const chunkError = isChunkLoadError(error)
  const [refused, setRefused] = useState(false)
  useEffect(() => {
    if (!chunkError) return
    let active = true
    let stall: ReturnType<typeof setTimeout> | undefined
    recoverFromChunkLoadError().then((reloading) => {
      if (!active) return
      if (!reloading) setRefused(true)
      else stall = setTimeout(() => setRefused(true), RELOAD_STALL_MS)
    })
    return () => {
      active = false
      clearTimeout(stall)
    }
  }, [chunkError, error])
  return chunkError && !refused
}

/**
 * Recover chunk-load failures that no error boundary sees: a dynamic
 * import() in an event handler or effect whose promise nobody caught.
 * Returns the function that removes the listener.
 */
export function installChunkLoadRecovery(): () => void {
  const onUnhandledRejection = (event: PromiseRejectionEvent) => {
    if (!isChunkLoadError(event.reason)) return
    void recoverFromChunkLoadError()
  }
  window.addEventListener('unhandledrejection', onUnhandledRejection)
  return () =>
    window.removeEventListener('unhandledrejection', onUnhandledRejection)
}
