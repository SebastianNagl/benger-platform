/**
 * The method list names a method in the UI language and repeats the metric
 * as a badge only when the method's own name does not already say it. The
 * English registry name used to be compared with the translated method
 * name, so a German page showed e.g. "Semantische Ähnlichkeit" next to a
 * badge "Semantic Similarity".
 *
 * @jest-environment jsdom
 */

import type { EvaluationConfig } from '@/lib/api/evaluation-types'
import { render, screen, within } from '@testing-library/react'
import * as fs from 'fs'
import * as path from 'path'
import { EvaluationBuilder } from '../EvaluationBuilder'

const mockGerman = JSON.parse(
  fs.readFileSync(
    path.resolve(__dirname, '../../../locales/de/common.json'),
    'utf8',
  ),
)

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => {
      const value = key
        .split('.')
        .reduce(
          (node: any, part) => (node == null ? node : node[part]),
          mockGerman,
        )
      return typeof value === 'string' ? value : key
    },
    locale: 'de',
  }),
}))

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))

jest.mock('@/hooks/useModels', () => ({
  useModels: () => ({ models: [], loading: false }),
}))

jest.mock('@/lib/api', () => ({
  api: {
    get: jest.fn().mockResolvedValue({ data: {} }),
    post: jest.fn().mockResolvedValue({ data: {} }),
  },
}))

const config = (metric: string, display_name: string): EvaluationConfig => ({
  id: `${metric}-1`,
  metric,
  display_name,
  metric_parameters: {},
  prediction_fields: ['human:answer'],
  reference_fields: ['reference'],
  enabled: true,
  created_at: '2026-01-01T00:00:00.000Z',
})

it('shows a translated method once, without its English metric name', () => {
  render(
    <EvaluationBuilder
      projectId="p1"
      availableFields={{
        model_response_fields: [],
        human_annotation_fields: ['answer'],
        all_fields: ['answer', 'reference'],
        reference_fields: ['reference'],
      }}
      evaluations={[
        config('semantic_similarity', 'Semantic Similarity'),
        config('bleu', 'Meine Auswertung'),
      ]}
      onEvaluationsChange={jest.fn()}
    />,
  )
  const [similarity, custom] = screen.getAllByTestId('evaluation-method-row')
  expect(similarity).toHaveTextContent('Semantische Ähnlichkeit')
  expect(within(similarity).queryByText('Semantic Similarity')).toBeNull()
  // A name of its own still gets the metric as a badge.
  expect(within(custom).getByText('Meine Auswertung')).toBeInTheDocument()
  expect(within(custom).getByText('BLEU')).toBeInTheDocument()
})
