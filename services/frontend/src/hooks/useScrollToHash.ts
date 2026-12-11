'use client'

import { useEffect, useRef } from 'react'

/**
 * Scrolls to the element named by the URL hash (/architecture#workers) once
 * it exists. The browser's own jump happens before the page's content is
 * rendered (the app shows its loading screen first), so deep links opened
 * directly, from a reload or from the nav-bar search would otherwise stay
 * at the top. `contentKey` re-checks after content that renders later (e.g.
 * guides an extension registers); each hash is scrolled to once.
 */
export function useScrollToHash(contentKey?: unknown): void {
  const scrolledTo = useRef<string | null>(null)

  useEffect(() => {
    if (typeof window === 'undefined') return
    const raw = window.location.hash.replace(/^#/, '')
    let hash = raw
    try {
      hash = decodeURIComponent(raw)
    } catch {}
    if (!hash || scrolledTo.current === hash) return
    const element = document.getElementById(hash)
    if (element) {
      scrolledTo.current = hash
      element.scrollIntoView({ block: 'start' })
    }
  }, [contentKey])
}
