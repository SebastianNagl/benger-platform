import { useEffect, useRef } from 'react'

/**
 * Call `onEscape` when Escape is pressed anywhere in the document while
 * `active` is true. A key event another handler already consumed (its
 * default prevented) is left alone, so an inner overlay closes first.
 */
export function useEscapeKey(active: boolean, onEscape: () => void) {
  const onEscapeRef = useRef(onEscape)
  onEscapeRef.current = onEscape

  useEffect(() => {
    if (!active) return

    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        onEscapeRef.current()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [active])
}
