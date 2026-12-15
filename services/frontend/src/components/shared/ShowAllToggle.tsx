'use client'

/**
 * The centred "Alle anzeigen (n)" / "Weniger anzeigen" text toggle under a
 * list that shows only its first entries, as the landing page uses it under
 * the people and the news cards. The caller keeps the expanded state and
 * decides which entries to render; this renders the toggle only.
 */

interface ShowAllToggleProps {
  /** Whether the whole list is showing. */
  expanded: boolean
  onToggle: () => void
  /** Number of entries in the whole list, shown after the "show all" label. */
  total: number
  /** The id of the list element the toggle opens and closes. */
  controls: string
  showAllLabel: string
  showLessLabel: string
}

export function ShowAllToggle({
  expanded,
  onToggle,
  total,
  controls,
  showAllLabel,
  showLessLabel,
}: ShowAllToggleProps) {
  return (
    <div className="mt-6 text-center">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={controls}
        className="text-sm font-medium text-emerald-600 hover:text-emerald-700 dark:text-emerald-400 dark:hover:text-emerald-300"
      >
        {expanded ? showLessLabel : `${showAllLabel} (${total})`}
      </button>
    </div>
  )
}
