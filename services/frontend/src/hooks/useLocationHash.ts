'use client'

import { useEffect, useState } from 'react'

function currentHash(): string {
  const raw = window.location.hash.replace(/^#/, '')
  try {
    return decodeURIComponent(raw)
  } catch {
    return raw
  }
}

/**
 * The URL hash without "#" (decoded), or '' before mount and without one.
 * Read after mount, so server and first client render agree, and followed
 * on hashchange. Pages use it to open the part a link points into (the
 * project page opens its settings at #access-window).
 */
export function useLocationHash(): string {
  const [hash, setHash] = useState('')
  useEffect(() => {
    const update = () => setHash(currentHash())
    update()
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  return hash
}
