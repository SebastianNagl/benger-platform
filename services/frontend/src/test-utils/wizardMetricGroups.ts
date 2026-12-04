import { fireEvent, screen } from '@testing-library/react'

/**
 * Opens every collapsed metric group of the wizard's evaluation step
 * (StepEvaluationMethods): the groups start collapsed, and most tests work
 * with the metric rows inside them.
 */
export function openWizardMetricGroups(): void {
  const toggles = screen
    .queryAllByTestId(/^wizard-metric-group-.*-toggle$/)
    .filter((toggle) => toggle.getAttribute('aria-expanded') === 'false')
  for (const toggle of toggles) fireEvent.click(toggle)
}
