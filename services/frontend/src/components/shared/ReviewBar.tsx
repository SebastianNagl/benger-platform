'use client'

/**
 * The sticky action bar of a review: the state, what the reviewer is
 * looking at and the actions (edit, mark checked, release, save), in view
 * while the content scrolls. One bar for every review: a review page or a
 * review dialog puts it on top, a sheet under check at its bottom.
 *
 * - `position` `top`: on a page (`underAppHeader`) it stops below the app's
 *   fixed header (h-14); inside a dialog that scrolls on its own, at the top.
 * - `position` `bottom`: it sticks to the bottom edge of its scroll area.
 * - `tone` colours the bar by its state (the sheet check's total that
 *   matches or misses its target); without it the bar is neutral.
 */

import type { ReactNode } from 'react'

import type { ReviewTone } from '@/components/shared/ReviewBadge'

// Opaque in both themes: the bar is sticky, and content scrolling under a
// see-through tint shows through its text.
const TONE_CLASSES: Record<ReviewTone | 'neutral', string> = {
  neutral:
    'border-zinc-200 bg-white/95 text-zinc-800 dark:border-zinc-700 dark:bg-zinc-900/95 dark:text-zinc-200',
  open: 'border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-200',
  checked:
    'border-sky-300 bg-sky-50 text-sky-900 dark:border-sky-700 dark:bg-sky-950 dark:text-sky-200',
  done: 'border-emerald-300 bg-emerald-50 text-emerald-900 dark:border-emerald-700 dark:bg-emerald-950 dark:text-emerald-200',
  refused:
    'border-red-300 bg-red-50 text-red-900 dark:border-red-700 dark:bg-red-950 dark:text-red-200',
}

export function ReviewBar({
  children,
  testId = 'review-bar',
  position = 'top',
  underAppHeader = false,
  tone,
}: {
  children: ReactNode
  testId?: string
  position?: 'top' | 'bottom'
  underAppHeader?: boolean
  tone?: ReviewTone
}) {
  const place =
    position === 'bottom'
      ? 'bottom-2 z-10 justify-between rounded-md px-3 py-2 text-sm'
      : `${underAppHeader ? 'top-14' : 'top-0'} z-20 -mx-1 rounded-lg p-3 backdrop-blur`
  return (
    <div
      className={`sticky ${place} flex flex-wrap items-center gap-x-3 gap-y-2 border shadow-sm print:static ${TONE_CLASSES[tone ?? 'neutral']}`}
      data-testid={testId}
      data-position={position}
    >
      {children}
    </div>
  )
}
