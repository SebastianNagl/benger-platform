/**
 * @jest-environment jsdom
 *
 * The EvaluationControlModalNotice extension slot: the modal renders a
 * registered notice with the project id, above its start button, and
 * nothing without a registration.
 */
import { registerSlot } from '@/lib/extensions/slots'
import '@testing-library/jest-dom'
import { act, render, screen, waitFor } from '@testing-library/react'
import { EvaluationControlModal } from '../EvaluationControlModal'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))

jest.mock('@/components/shared/CostEstimatePanel', () => ({
  CostEstimatePanel: () => <div data-testid="cost-panel" />,
}))

const mockRunEvaluation = jest.fn()
const mockGetEvaluatedModels = jest.fn()
jest.mock('@/lib/api/client', () => ({
  apiClient: {
    evaluations: {
      runEvaluation: (...args: any[]) => mockRunEvaluation(...args),
      getEvaluatedModels: (...args: any[]) => mockGetEvaluatedModels(...args),
    },
  },
}))

// Stub HeadlessUI portal components so the dialog children render in-place.
jest.mock('@headlessui/react', () => {
  const Dialog = ({ children }: any) => (
    <div data-testid="dialog">{children}</div>
  )
  // eslint-disable-next-line react/display-name
  Dialog.Title = ({ children, as }: any) => {
    const Tag = as || 'h3'
    return <Tag>{children}</Tag>
  }
  // eslint-disable-next-line react/display-name
  Dialog.Panel = ({ children }: any) => (
    <div data-testid="dialog-panel">{children}</div>
  )
  const Transition: any = ({ children, show }: any) =>
    show !== false ? <>{children}</> : null
  // eslint-disable-next-line react/display-name
  Transition.Root = ({ children, show }: any) =>
    show !== false ? <>{children}</> : null
  // eslint-disable-next-line react/display-name
  Transition.Child = ({ children }: any) => <>{children}</>
  return {
    Dialog,
    Transition,
    Fragment: ({ children }: any) => <>{children}</>,
  }
})

const props = {
  isOpen: true,
  projectId: 'project-7',
  evaluationConfigs: [
    {
      id: 'cfg-1',
      metric: 'llm_judge_falloesung',
      prediction_fields: ['loesung'],
      reference_fields: ['gold'],
    },
  ],
  onClose: jest.fn(),
  onSuccess: jest.fn(),
}

function Notice({ projectId }: { projectId: string }) {
  return <p data-testid="exam-notice">Hinweis für {projectId}</p>
}

beforeEach(() => {
  mockGetEvaluatedModels.mockReset().mockResolvedValue([])
})

describe('EvaluationControlModalNotice slot', () => {
  // Registration is module-global: the first test runs without one.
  it('renders nothing without a registration', async () => {
    render(<EvaluationControlModal {...props} />)
    await waitFor(() => expect(mockGetEvaluatedModels).toHaveBeenCalled())
    expect(screen.queryByTestId('exam-notice')).not.toBeInTheDocument()
  })

  it('renders a registered notice with the project id above the start button', async () => {
    render(<EvaluationControlModal {...props} />)
    await waitFor(() => expect(mockGetEvaluatedModels).toHaveBeenCalled())
    act(() => registerSlot('EvaluationControlModalNotice', Notice))
    const notices = screen.getAllByTestId('exam-notice')
    expect(notices).toHaveLength(1)
    expect(notices[0]).toHaveTextContent('Hinweis für project-7')
    const buttons = screen.getAllByRole('button')
    const start = buttons[buttons.length - 1]
    expect(
      notices[0].compareDocumentPosition(start) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })
})
