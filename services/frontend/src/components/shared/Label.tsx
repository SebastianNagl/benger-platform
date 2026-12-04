import clsx from 'clsx'
import { ReactNode } from 'react'

interface LabelProps {
  htmlFor?: string
  children: ReactNode
  className?: string
  id?: string
  /**
   * `label` (default) names the one form field `htmlFor` points at. A caption
   * over a group of fields (radio cards, a list of checkboxes, several
   * inputs) is no <label> for any of them: render it as `span` with an `id`
   * and give the group `aria-labelledby` that id. A <label> bound to nothing
   * names no field and browsers report it.
   */
  as?: 'label' | 'span'
}

export function Label({
  htmlFor,
  children,
  className,
  id,
  as = 'label',
}: LabelProps) {
  const classes = clsx(
    'mb-1 block text-sm font-medium text-zinc-700 dark:text-zinc-300',
    className,
  )
  if (as === 'span') {
    return (
      <span id={id} className={classes}>
        {children}
      </span>
    )
  }
  return (
    <label id={id} htmlFor={htmlFor} className={classes}>
      {children}
    </label>
  )
}
