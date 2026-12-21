'use client'

/**
 * The state pill of a review: one colour per tone (open amber, checked sky,
 * done green, refused red), so every review page (a grading under review, a
 * grading sheet under check) reads alike. The tones are the shared
 * vocabulary; each review maps its own states onto them.
 */

import type { ReactNode } from 'react'

import { Badge } from '@/components/shared/Badge'

/** The tone a review state reads in: open, checked, done or refused. */
export type ReviewTone = 'open' | 'checked' | 'done' | 'refused'

export const REVIEW_TONES: readonly ReviewTone[] = [
  'open',
  'checked',
  'done',
  'refused',
]

const TONE_VARIANTS = {
  open: 'warning',
  checked: 'info',
  done: 'success',
  refused: 'destructive',
} as const satisfies Record<ReviewTone, string>

export function ReviewBadge({
  tone,
  children,
  className,
  testId,
}: {
  tone: ReviewTone
  children: ReactNode
  className?: string
  testId?: string
}) {
  return (
    <Badge
      variant={TONE_VARIANTS[tone]}
      className={className}
      data-testid={testId}
      data-tone={tone}
    >
      {children}
    </Badge>
  )
}
