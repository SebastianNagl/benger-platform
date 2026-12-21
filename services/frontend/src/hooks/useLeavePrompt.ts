'use client'

import { useEffect } from 'react'

/**
 * While `active`, reloading, closing or leaving the page asks first (the
 * browser's own "leave this page?" prompt). The review editors keep no
 * draft, so a teacher's open edit of a grading is gone once the page is.
 */
export function useLeavePrompt(active: boolean): void {
  useEffect(() => {
    if (!active) return
    const ask = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      // Older browsers only ask when a return value is set.
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [active])
}
