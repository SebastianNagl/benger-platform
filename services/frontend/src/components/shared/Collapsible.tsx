'use client'

/**
 * A section that opens and closes, in the look of the project page's
 * sub-sections (SubSection): no frame around it, the title as the toggle,
 * an optional grey badge after it and a chevron that turns when the section
 * opens. The body sits under the title without a box of its own, so the
 * fields inside keep the app's pill shapes and line up with the fields
 * around the section.
 *
 * The title is a button with `aria-expanded` and `aria-controls`, so it
 * works with the keyboard (Tab, Enter, Space) and screen readers. Closed by
 * default; the body is not rendered while closed. Uncontrolled unless
 * `open` is passed together with `onOpenChange`.
 *
 * Use this for every collapsible part of a form, card or dialog instead of
 * a bordered box with its own toggle.
 */

import { ChevronRightIcon } from '@heroicons/react/24/outline'
import clsx from 'clsx'
import { useId, useState, type ReactNode } from 'react'

interface CollapsibleProps {
  title: ReactNode
  /** Short text after the title, e.g. the current choice or a count. */
  badge?: ReactNode
  /** One line under the title, shown open or closed. */
  description?: ReactNode
  /** Opens the section on mount and whenever it turns true later (e.g. data
   *  restored after mount); turning false never closes it. */
  defaultOpen?: boolean
  /** Controlled open state; pair it with `onOpenChange`. */
  open?: boolean
  /** Called with the new state when the reader opens or closes it. */
  onOpenChange?: (open: boolean) => void
  /** Space between the title row and the body. */
  bodyClassName?: string
  className?: string
  children: ReactNode
  'data-testid'?: string
}

export function Collapsible({
  title,
  badge,
  description,
  defaultOpen = false,
  open: openProp,
  onOpenChange,
  bodyClassName,
  className,
  children,
  'data-testid': testId,
}: CollapsibleProps) {
  const [openState, setOpenState] = useState(defaultOpen)
  const [prevDefaultOpen, setPrevDefaultOpen] = useState(defaultOpen)
  if (prevDefaultOpen !== defaultOpen) {
    setPrevDefaultOpen(defaultOpen)
    if (defaultOpen) setOpenState(true)
  }
  const open = openProp ?? openState
  const toggle = () => {
    const next = !open
    if (openProp === undefined) setOpenState(next)
    onOpenChange?.(next)
  }
  const bodyId = useId()
  const hasBadge = badge !== undefined && badge !== null && badge !== ''

  return (
    <div className={className} data-testid={testId} data-open={open}>
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        aria-controls={bodyId}
        className="group flex max-w-full items-center gap-2 rounded-md text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500"
        data-testid={testId ? `${testId}-toggle` : undefined}
      >
        <span className="text-sm font-medium text-zinc-900 group-hover:text-zinc-700 dark:text-white dark:group-hover:text-zinc-300">
          {title}
        </span>
        {hasBadge && (
          <span className="shrink-0 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
            {badge}
          </span>
        )}
        <ChevronRightIcon
          className={clsx(
            'h-4 w-4 shrink-0 text-zinc-400 transition-transform',
            open && 'rotate-90',
          )}
          aria-hidden="true"
        />
      </button>
      {description ? (
        <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
          {description}
        </p>
      ) : null}
      <div id={bodyId} hidden={!open} className={clsx('mt-3', bodyClassName)}>
        {open && children}
      </div>
    </div>
  )
}
