/**
 * The bands every evaluation view colours a 0-1 score by: green from 0.7,
 * amber from 0.5, red below. One source so a score tile, a results table
 * cell and a run summary never disagree about what counts as good.
 */
export type ScoreBand = 'good' | 'fair' | 'poor'

export const SCORE_BAND_GOOD = 0.7
export const SCORE_BAND_FAIR = 0.5

/** Band of a 0-1 score; pass `higherIsBetter: false` for error-like metrics. */
export function scoreBand(score: number, higherIsBetter = true): ScoreBand {
  const value = higherIsBetter ? score : 1 - score
  if (value >= SCORE_BAND_GOOD) return 'good'
  if (value >= SCORE_BAND_FAIR) return 'fair'
  return 'poor'
}

/** Text colour of a score shown as a headline number. */
export const SCORE_BAND_TEXT: Record<ScoreBand, string> = {
  good: 'text-emerald-600 dark:text-emerald-400',
  fair: 'text-amber-600 dark:text-amber-400',
  poor: 'text-red-600 dark:text-red-400',
}
