'use client'

/**
 * A collapsible section of the project-creation wizard, in the disclosure
 * pattern of the project page (EvaluationPromptsOverview): the whole header
 * row is one button with the title on the left and a chevron on the right
 * that turns when the section opens. The button carries `aria-expanded` and
 * `aria-controls`, so it works with the keyboard (Tab, Enter, Space) and
 * screen readers. Collapsed by default; the body is not rendered while
 * closed.
 */

import { useId, useState, type ReactNode } from 'react'

interface WizardCollapsibleProps {
  title: ReactNode
  /** Short text next to the title, e.g. the current choice or a count. */
  badge?: ReactNode
  /** Opens the section on mount and whenever it turns true later (e.g. data
   *  restored after mount); turning false never closes it. */
  defaultOpen?: boolean
  children: ReactNode
  'data-testid'?: string
}

export function WizardCollapsible({
  title,
  badge,
  defaultOpen = false,
  children,
  'data-testid': testId,
}: WizardCollapsibleProps) {
  const [open, setOpen] = useState(defaultOpen)
  const [prevDefaultOpen, setPrevDefaultOpen] = useState(defaultOpen)
  if (prevDefaultOpen !== defaultOpen) {
    setPrevDefaultOpen(defaultOpen)
    if (defaultOpen) setOpen(true)
  }
  const bodyId = useId()
  return (
    <div
      className="rounded-lg border border-zinc-200 dark:border-zinc-700"
      data-testid={testId}
      data-open={open}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={bodyId}
        className="flex w-full items-center justify-between gap-3 rounded-lg px-4 py-3 text-left hover:bg-zinc-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 dark:hover:bg-zinc-800/50"
        data-testid={testId ? `${testId}-toggle` : undefined}
      >
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-sm font-medium text-zinc-900 dark:text-white">
            {title}
          </span>
          {badge !== undefined && badge !== null && badge !== '' && (
            <span className="shrink-0 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
              {badge}
            </span>
          )}
        </span>
        <svg
          className={`h-4 w-4 shrink-0 text-zinc-400 transition-transform ${
            open ? 'rotate-90 transform' : ''
          }`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
          aria-hidden="true"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M9 5l7 7-7 7"
          />
        </svg>
      </button>
      <div id={bodyId} hidden={!open} className="px-4 pb-4">
        {open && children}
      </div>
    </div>
  )
}
