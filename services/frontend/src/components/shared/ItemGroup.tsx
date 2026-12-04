import { cn } from '@/lib/utils'
import { HTMLAttributes } from 'react'

/**
 * One repeated item that groups several fields, such as a conditional
 * instruction variant or a list of per-model limits. Never a box around a
 * single field or around a collapsible section: those get no frame.
 */
export function ItemGroup({
  className,
  children,
  ...props
}: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        'rounded-lg border border-zinc-200 p-4 dark:border-zinc-700',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  )
}
