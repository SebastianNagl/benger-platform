/**
 * The human-graded methods whose grades are scores a teacher can hold for
 * release (services/shared/human_graded_metrics.py: HUMAN_GRADED_METRICS
 * minus FEEDBACK_ONLY_HUMAN_METRICS). Classic comments (`korrektur_classic`)
 * and peer review (`korrektur_peer`) are not among them. The contract
 * services/shared/contracts/human_graded_metrics/graded.json pins this list
 * to the backend one (tests on both sides).
 */
export const GRADED_HUMAN_METRICS: ReadonlySet<string> = new Set([
  'korrektur_custom',
  'korrektur_falloesung',
  'korrektur_feedback',
  'korrektur_frei',
])

export function isGradedHumanMetric(metric: unknown): boolean {
  return typeof metric === 'string' && GRADED_HUMAN_METRICS.has(metric)
}

/**
 * Methods people carry out, with no model or metric run behind them: the
 * graded human methods plus classic comments and peer review. A project
 * whose methods are all of these has nothing for an immediate (automatic)
 * evaluation to run.
 */
const HUMAN_METHODS: ReadonlySet<string> = new Set([
  ...GRADED_HUMAN_METRICS,
  'korrektur_classic',
  'korrektur_peer',
])

export function isHumanMethod(metric: unknown): boolean {
  return typeof metric === 'string' && HUMAN_METHODS.has(metric)
}
