'use client'

/**
 * A long text that starts clamped to a few lines with a "Mehr anzeigen"
 * toggle under it, so a reader sees at once that it continues and opens the
 * rest in place. A short text shows in full without a toggle.
 *
 * Use it wherever an answer, a reference or a generation may run long (a
 * Musterlösung runs to tens of thousands of characters) instead of a fixed
 * height scroll box: overlay scrollbars hide that such a box scrolls, so its
 * text looks cut off.
 *
 * The clamp and toggle only; the caller styles the text itself through
 * `className` (or renders it as `children`, e.g. a `<pre>`).
 */

import { useI18n } from '@/contexts/I18nContext'
import clsx from 'clsx'
import { useState, type ReactNode } from 'react'

/** A text this long (in characters or lines) starts clamped. */
export const EXPANDABLE_TEXT_CHARS = 600
export const EXPANDABLE_TEXT_LINES = 12

/** Whether `text` is long enough to start clamped. */
export function isLongText(
  text: string,
  maxChars: number = EXPANDABLE_TEXT_CHARS,
  maxLines: number = EXPANDABLE_TEXT_LINES,
): boolean {
  return text.length > maxChars || text.split('\n').length > maxLines
}

interface ExpandableTextProps {
  /** The text; it decides whether the block is long. */
  text: string
  /** What to render; defaults to `text` itself. */
  children?: ReactNode
  /** Classes of the text block (font, colour, whitespace). */
  className?: string
  maxChars?: number
  maxLines?: number
  'data-testid'?: string
}

export function ExpandableText({
  text,
  children,
  className,
  maxChars = EXPANDABLE_TEXT_CHARS,
  maxLines = EXPANDABLE_TEXT_LINES,
  'data-testid': testId,
}: ExpandableTextProps) {
  const { t } = useI18n()
  const [showAll, setShowAll] = useState(false)
  const isLong = isLongText(text, maxChars, maxLines)
  const clamped = isLong && !showAll

  return (
    <div data-testid={testId} data-clamped={clamped ? 'true' : 'false'}>
      <div className={clsx(className, clamped && 'max-h-60 overflow-hidden')}>
        {children ?? text}
      </div>
      {isLong && (
        <button
          type="button"
          aria-expanded={showAll}
          onClick={() => setShowAll((v) => !v)}
          data-testid={testId ? `${testId}-toggle` : undefined}
          className="mt-2 text-sm font-medium text-emerald-600 hover:text-emerald-700 dark:text-emerald-400 dark:hover:text-emerald-300"
        >
          {showAll ? t('common.showLess') : t('common.showMore')}
        </button>
      )}
    </div>
  )
}
