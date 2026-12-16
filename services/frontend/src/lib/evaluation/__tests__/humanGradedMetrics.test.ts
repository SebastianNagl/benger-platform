/**
 * The frontend's graded human methods equal the shared contract
 * services/shared/contracts/human_graded_metrics/graded.json, which the API
 * suite (tests/unit/test_graded_human_metrics_contract.py) keeps equal to
 * human_graded_metrics.HUMAN_GRADED_METRICS minus FEEDBACK_ONLY_HUMAN_METRICS.
 */
import { sharedContractPath } from '@/test-utils/sharedContracts'
import fs from 'fs'

import {
  GRADED_HUMAN_METRICS,
  isGradedHumanMetric,
} from '../humanGradedMetrics'

const CONTRACT = sharedContractPath(
  __dirname,
  'human_graded_metrics',
  'graded.json',
)

describe('GRADED_HUMAN_METRICS', () => {
  it('equals the shared contract', () => {
    const { metrics } = JSON.parse(fs.readFileSync(CONTRACT, 'utf-8'))
    expect([...GRADED_HUMAN_METRICS].sort()).toEqual([...metrics].sort())
  })

  it('leaves out Classic comments and peer review', () => {
    expect(isGradedHumanMetric('korrektur_classic')).toBe(false)
    expect(isGradedHumanMetric('korrektur_peer')).toBe(false)
    expect(isGradedHumanMetric('korrektur_falloesung')).toBe(true)
    expect(isGradedHumanMetric(undefined)).toBe(false)
  })
})
