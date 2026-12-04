import { cn } from '@/lib/utils'
import { forwardRef, type HTMLAttributes } from 'react'

/**
 * A panel that floats over the page: a dropdown menu, a filter panel with
 * its own controls, a chart tooltip. It has the look of the shared Select's
 * option list (white, ring, large shadow; zinc-800 in dark mode), so every
 * floating list in the app looks the same. Position and size come from the
 * caller's className (`absolute right-0 mt-1 w-60`), and so does the text size.
 */
export const FloatingPanel = forwardRef<
  HTMLDivElement,
  HTMLAttributes<HTMLDivElement>
>(function FloatingPanel({ className, children, ...props }, ref) {
  return (
    <div
      ref={ref}
      className={cn(
        'rounded-lg bg-white shadow-lg ring-1 ring-black/5 dark:bg-zinc-800 dark:ring-white/10',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  )
})
