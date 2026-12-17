'use client'

/**
 * Keep a list fresh without a reload: call `refresh` when the window gets
 * the focus back or the tab becomes visible again (at most once per
 * `minIntervalMs`), and shortly after a live notification of one of
 * `notificationTypes` arrives (useNotifications announces each one with
 * {@link announceNotification}).
 *
 * For lists that other people change while the page stays open, such as
 * the members of an organization and the use counts of its invite links.
 */

import { useEffect, useRef } from 'react'

/** Window event fired for every live notification (detail: the notification). */
export const NOTIFICATION_EVENT = 'benger:notification'

const DEFAULT_MIN_INTERVAL_MS = 10_000
// Several open streams (bell and notifications page) announce the same
// notification: one refresh for all of them.
const NOTIFICATION_DEBOUNCE_MS = 500

/** Announce a live notification to the lists that refresh on it. */
export function announceNotification(notification: { type?: string }): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(
    new CustomEvent(NOTIFICATION_EVENT, { detail: notification }),
  )
}

interface RefreshOnActivityOptions {
  /** Notification types that make the list refresh. */
  notificationTypes?: readonly string[]
  /** Least time between two refreshes on focus (ms). */
  minIntervalMs?: number
  /** False switches the hook off (e.g. while nothing is selected). */
  enabled?: boolean
}

export function useRefreshOnActivity(
  refresh: () => void,
  {
    notificationTypes = [],
    minIntervalMs = DEFAULT_MIN_INTERVAL_MS,
    enabled = true,
  }: RefreshOnActivityOptions = {},
): void {
  const refreshRef = useRef(refresh)
  useEffect(() => {
    refreshRef.current = refresh
  }, [refresh])
  const typesKey = notificationTypes.join('|')

  useEffect(() => {
    if (!enabled || typeof window === 'undefined') return
    const types = new Set(typesKey ? typesKey.split('|') : [])
    // The list was just loaded when the hook mounts.
    let lastRun = Date.now()
    let timer: ReturnType<typeof setTimeout> | null = null

    const run = () => {
      lastRun = Date.now()
      refreshRef.current()
    }
    const onActive = () => {
      if (document.visibilityState === 'hidden') return
      if (Date.now() - lastRun < minIntervalMs) return
      run()
    }
    const onNotification = (event: Event) => {
      const type = (event as CustomEvent<{ type?: string }>).detail?.type
      if (!type || !types.has(type)) return
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => {
        timer = null
        run()
      }, NOTIFICATION_DEBOUNCE_MS)
    }

    window.addEventListener('focus', onActive)
    document.addEventListener('visibilitychange', onActive)
    window.addEventListener(NOTIFICATION_EVENT, onNotification)
    return () => {
      window.removeEventListener('focus', onActive)
      document.removeEventListener('visibilitychange', onActive)
      window.removeEventListener(NOTIFICATION_EVENT, onNotification)
      if (timer) clearTimeout(timer)
    }
  }, [enabled, minIntervalMs, typesKey])
}
