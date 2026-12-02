'use client'

/**
 * usePublicApiEnabled: is the public API (access keys + /api/v1) switched on
 * for the current user (feature flag `public_api`)?
 *
 * Returns `null` while unknown (auth still loading or the first availability
 * call in flight) and callers treat that like `false`, so the feature never
 * flickers in. Answers are kept per user id in module scope and shared by
 * the many consumers (profile, org admin, nav search, how-to, changelog),
 * but only for PUBLIC_API_TTL_MS: a stale answer is asked again when a page
 * mounts, and the old value stands until the new one arrives. A failed call
 * is not remembered as "off": while there is no good answer for the user the
 * hook reads `false` and retries a few times with backoff, then asks again at
 * the next mount. A login or user switch asks again as well.
 */

import { useEffect, useState } from 'react'

import { useAuth } from '@/contexts/AuthContext'
import { getPublicApiAvailability } from '@/lib/api/accessKeys'

const ANONYMOUS = '__anonymous__'

/** How long an availability answer stands before it is asked again. */
export const PUBLIC_API_TTL_MS = 30_000

interface Answer {
  enabled: boolean
  at: number
}

const answers = new Map<string, Answer>()
/** Users whose only answer so far was an error (read as off, retried). */
const failed = new Set<string>()
const inflight = new Map<string, Promise<void>>()

/** Backoff before each retry while a user has no good answer yet. */
export const PUBLIC_API_RETRY_DELAYS_MS = [1_000, 2_000, 4_000]

function refresh(key: string): Promise<void> {
  const pending = inflight.get(key)
  if (pending) return pending
  const promise = getPublicApiAvailability()
    .then((res) => {
      answers.set(key, { enabled: res?.enabled === true, at: Date.now() })
      failed.delete(key)
    })
    .catch(() => {
      if (!answers.has(key)) failed.add(key)
    })
    .then(() => {
      inflight.delete(key)
    })
  inflight.set(key, promise)
  return promise
}

function isStale(key: string): boolean {
  const answer = answers.get(key)
  return !answer || Date.now() - answer.at >= PUBLIC_API_TTL_MS
}

/** Forget every cached answer (tests, or after an admin flips the flag). */
export function resetPublicApiAvailabilityCache() {
  answers.clear()
  failed.clear()
  inflight.clear()
}

export function usePublicApiEnabled(): boolean | null {
  const { user, isLoading } = useAuth()
  const key = isLoading ? null : (user?.id ?? ANONYMOUS)
  const [, setTick] = useState(0)

  useEffect(() => {
    if (key === null || !isStale(key)) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const ask = (attempt: number) => {
      void refresh(key).then(() => {
        if (cancelled) return
        setTick((t) => t + 1)
        if (!answers.has(key) && attempt < PUBLIC_API_RETRY_DELAYS_MS.length) {
          timer = setTimeout(
            () => ask(attempt + 1),
            PUBLIC_API_RETRY_DELAYS_MS[attempt],
          )
        }
      })
    }
    ask(0)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [key])

  if (key === null) return null
  const answer = answers.get(key)
  if (answer) return answer.enabled
  return failed.has(key) ? false : null
}
