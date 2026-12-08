/**
 * @jest-environment jsdom
 *
 * A saved config of a withdrawn metric (FactCC, QAGS, Coherence) never runs:
 * the run endpoint skips it. The run dialog therefore does not offer it as a
 * metric to run and names it as not run, so the dialog and the run agree.
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import { EvaluationControlModal } from '../EvaluationControlModal'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))

jest.mock('@/lib/api/client', () => ({
  apiClient: {
    get: jest.fn(() => new Promise(() => {})),
    evaluations: {
      runEvaluation: jest.fn(),
      getEvaluatedModels: jest.fn(() => new Promise(() => {})),
    },
  },
}))

jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: { post: jest.fn(() => new Promise(() => {})) },
  api: { getBillingOptions: jest.fn(() => new Promise(() => {})) },
}))

jest.mock('@headlessui/react', () => {
  const Dialog: any = ({ children }: any) => <div>{children}</div>
  // eslint-disable-next-line react/display-name
  Dialog.Title = ({ children, as }: any) => {
    const Tag = as || 'h3'
    return <Tag>{children}</Tag>
  }
  // eslint-disable-next-line react/display-name
  Dialog.Panel = ({ children }: any) => <div>{children}</div>
  const Transition: any = ({ children, show }: any) =>
    show !== false ? <>{children}</> : null
  Transition.Root = Transition
  // eslint-disable-next-line react/display-name
  Transition.Child = ({ children }: any) => <>{children}</>
  return { Dialog, Transition }
})

const config = (id: string, metric: string, enabled = true) => ({
  id,
  metric,
  prediction_fields: ['answer'],
  reference_fields: ['reference'],
  metric_parameters: {},
  enabled,
})

describe('EvaluationControlModal with withdrawn metrics', () => {
  it('offers only the metrics that run and names the withdrawn ones', () => {
    render(
      <EvaluationControlModal
        isOpen
        projectId="p1"
        onClose={jest.fn()}
        evaluationConfigs={[
          config('cfg-coh', 'coherence'),
          config('cfg-bert', 'bertscore'),
          config('cfg-qags-off', 'qags', false),
        ]}
      />,
    )

    expect(document.querySelector('#metric-cfg-bert')).toBeInTheDocument()
    expect(document.querySelector('#metric-cfg-coh')).not.toBeInTheDocument()
    expect(
      screen.getByTestId('evaluation-withdrawn-not-run'),
    ).toHaveTextContent('Not run, withdrawn: Coherence (withdrawn)')
    // A disabled withdrawn config is not named: it would not run anyway.
    expect(
      screen.getByTestId('evaluation-withdrawn-not-run'),
    ).not.toHaveTextContent('QAGS')
    expect(screen.getByText('1 metric selected')).toBeInTheDocument()
  })

  it('names nothing when no withdrawn metric is configured', () => {
    render(
      <EvaluationControlModal
        isOpen
        projectId="p1"
        onClose={jest.fn()}
        evaluationConfigs={[config('cfg-bert', 'bertscore')]}
      />,
    )
    expect(
      screen.queryByTestId('evaluation-withdrawn-not-run'),
    ).not.toBeInTheDocument()
  })
})
