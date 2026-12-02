/**
 * @jest-environment jsdom
 *
 * The run dialog's metric picker names a custom (BYOM) judge model by the
 * name its owner gave it, not by its `custom-<uuid>` id, consistent with the
 * evaluation builder. Catalog judges keep their id.
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import { customModelNames } from '@/lib/evaluation/evalName'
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

const CUSTOM_ID = 'custom-e6aeb78e-bdb3-49d2-86b0-7392ca8ed854'
const CUSTOM_NAME = 'API-Service - Qwen3.8-27B'

// What useModels lists: the custom model is not official.
const models = [
  { id: CUSTOM_ID, name: CUSTOM_NAME, is_official: false },
  { id: 'gpt-5.4-mini', name: 'GPT-5.4 mini', is_official: true },
]

const judgeConfig = (id: string, judge: string) => ({
  id,
  metric: 'llm_judge_falloesung',
  prediction_fields: ['loesung'],
  reference_fields: [],
  metric_parameters: { judge_model: judge },
})

describe('EvaluationControlModal metric labels with a custom judge', () => {
  it('names the custom judge by its name and keeps the catalog id', () => {
    render(
      <EvaluationControlModal
        isOpen
        projectId="p1"
        onClose={jest.fn()}
        modelName={customModelNames(models)}
        evaluationConfigs={[
          judgeConfig('cfg-custom', CUSTOM_ID),
          judgeConfig('cfg-catalog', 'gpt-5.4-mini'),
        ]}
      />,
    )

    const custom = document.querySelector('label[for="metric-cfg-custom"]')
    const catalog = document.querySelector('label[for="metric-cfg-catalog"]')
    expect(custom).toHaveTextContent(` · ${CUSTOM_NAME}`)
    expect(custom).not.toHaveTextContent('custom-')
    expect(catalog).toHaveTextContent(' · gpt-5.4-mini')
    expect(screen.queryByText(new RegExp(CUSTOM_ID))).not.toBeInTheDocument()
  })
})
