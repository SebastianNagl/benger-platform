'use client'

/**
 * Reads that decide what a component shows, made before its first frame.
 *
 * A quick action that fetches in an effect renders once without its data
 * and again with it: a badge, a notice or the whole button appears a moment
 * after the rest of the panel, and the panel grows. `useSuspenseRead`
 * suspends instead, so the component renders once, with its final content.
 * The platform's project page already waits for the lazy slot chunks the
 * same way (they suspend), so its quick actions show in one step.
 *
 * Each read is cached by key for the session. A cached read serves the next
 * visit at once and is read again after the component mounted; the
 * component updates only when the answer differs (another person or a
 * background run changed it). A mutation that changes the answer drops the
 * cached reads (`dropSuspenseReads`), so the next visit waits for the new
 * answer instead of showing the old one first.
 *
 * `read` must not reject: it returns the value to show on a failed read
 * (most of these are hints, the pages behind them report read failures).
 */

import { use, useEffect, useReducer } from 'react'

/** A promise React's `use` reads without suspending once it is settled. */
type TrackedPromise<T> = Promise<T> & { status?: 'fulfilled'; value?: T }

interface Entry<T> {
  promise: TrackedPromise<T>
  /** When the answer arrived (0 while it is pending). */
  settledAt: number
}

const entries = new Map<string, Entry<unknown>>()

/** A cached read older than this is read again after mount. A read made for
 *  this very mount has just arrived, so it is not read twice. */
const REVALIDATE_AFTER_MS = 2_000

function settled<T>(value: T): Entry<T> {
  const promise = Promise.resolve(value) as TrackedPromise<T>
  promise.status = 'fulfilled'
  promise.value = value
  return { promise, settledAt: Date.now() }
}

function start<T>(key: string, read: () => Promise<T>): Entry<T> {
  const entry: Entry<T> = {
    promise: read() as TrackedPromise<T>,
    settledAt: 0,
  }
  entry.promise.then((value) => {
    entry.promise.status = 'fulfilled'
    entry.promise.value = value
    entry.settledAt = Date.now()
  })
  entries.set(key, entry)
  return entry
}

function sameValue(a: unknown, b: unknown): boolean {
  return a === b || JSON.stringify(a) === JSON.stringify(b)
}

/** Starts a read without waiting for it, so that sibling components that
 *  suspend on different reads load them side by side instead of one after
 *  the other (a suspended component holds back the siblings after it). */
export function preloadSuspenseRead<T>(
  key: string,
  read: () => Promise<T>,
): void {
  if (!entries.has(key)) start(key, read)
}

export function useSuspenseRead<T>(key: string, read: () => Promise<T>): T {
  const entry = (entries.get(key) as Entry<T> | undefined) ?? start(key, read)
  const value = use(entry.promise as Promise<T>)
  const [, rerender] = useReducer((n: number) => n + 1, 0)

  useEffect(() => {
    const current = entries.get(key) as Entry<T> | undefined
    if (
      !current ||
      current.settledAt === 0 ||
      Date.now() - current.settledAt < REVALIDATE_AFTER_MS
    ) {
      return
    }
    let live = true
    read().then((next) => {
      // A newer read (or a drop) replaced the entry meanwhile: it wins.
      if (entries.get(key) !== current) return
      if (sameValue(next, current.promise.value)) {
        current.settledAt = Date.now()
        return
      }
      entries.set(key, settled(next))
      if (live) rerender()
    })
    return () => {
      live = false
    }
    // One revalidation per mount and key; `read` is re-created per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])

  return value
}

/** Drops the cached reads whose key starts with `prefix` (all without one),
 *  e.g. after a mutation that changes what they answer. */
export function dropSuspenseReads(prefix = ''): void {
  for (const key of [...entries.keys()]) {
    if (key.startsWith(prefix)) entries.delete(key)
  }
}
