'use client'

/**
 * One on/off setting of the project-creation wizard: a label and an optional
 * hint on the left, a checkbox on the right. The label is a <label> bound to
 * the checkbox and the hint is its description, so screen readers announce
 * the checkbox by name ("Zeitlimit, checkbox") instead of a bare "checkbox",
 * and a click on the label toggles it.
 */

import { Label } from '@/components/shared/Label'
import { cn } from '@/lib/utils'
import { useId, type ReactNode } from 'react'

interface WizardToggleRowProps {
  label: ReactNode
  hint?: ReactNode
  checked: boolean
  onChange: (checked: boolean) => void
  className?: string
  'data-testid'?: string
}

export function WizardToggleRow({
  label,
  hint,
  checked,
  onChange,
  className,
  'data-testid': testId,
}: WizardToggleRowProps) {
  const id = useId()
  const hintId = `${id}-hint`

  return (
    <div className={cn('flex items-center justify-between gap-4', className)}>
      <div>
        <Label htmlFor={id}>{label}</Label>
        {hint && (
          <p id={hintId} className="text-sm text-zinc-500 dark:text-zinc-400">
            {hint}
          </p>
        )}
      </div>
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        aria-describedby={hint ? hintId : undefined}
        className="h-4 w-4 shrink-0 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500 dark:border-zinc-600"
        data-testid={testId}
      />
    </div>
  )
}
