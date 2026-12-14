/**
 * Coverage tests for EvaluationResults - ResultDetailsModal and handlers
 *
 * Targets uncovered lines: handleTaskClick, handleScoreClick, ResultDetailsModal
 * tabs (annotation, generation, evaluation), close callbacks.
 *
 * @jest-environment jsdom
 */

import { registerSlot } from '@/lib/extensions/slots'
import '@testing-library/jest-dom'
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { EvaluationResults } from '../EvaluationResults'

const mockAddToast = jest.fn()

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, params?: any) => {
      if (typeof params === 'string') return params
      return key
    },
    locale: 'en',
  }),
}))

jest.mock('@/components/shared/Badge', () => ({
  Badge: ({ children, className }: any) => (
    <span className={className}>{children}</span>
  ),
}))

jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, className, ...props }: any) => (
    <button
      onClick={onClick}
      disabled={disabled}
      className={className}
      {...props}
    >
      {children}
    </button>
  ),
}))

jest.mock('@/components/shared/Card', () => ({
  Card: ({ children, className }: any) => (
    <div className={className}>{children}</div>
  ),
}))

jest.mock('@/components/shared/LoadingSpinner', () => ({
  LoadingSpinner: () => <div data-testid="loading-spinner" />,
}))

jest.mock('@/components/tasks/TaskDataViewModal', () => ({
  TaskDataViewModal: ({ task, isOpen, onClose }: any) =>
    isOpen ? (
      <div data-testid="task-data-view-modal">
        {task ? <span>Task: {task.id}</span> : <span>Loading task...</span>}
        <button onClick={onClose} data-testid="close-task-modal">
          Close
        </button>
      </div>
    ) : null,
}))

jest.mock('@heroicons/react/24/outline', () => ({
  ArrowDownTrayIcon: () => <span data-testid="arrow-down-tray-icon" />,
  ArrowPathIcon: () => <span data-testid="arrow-path-icon" />,
  CheckCircleIcon: () => <span data-testid="check-circle-icon" />,
  ClockIcon: () => <span data-testid="clock-icon" />,
  ClipboardDocumentIcon: () => <span data-testid="clipboard-icon" />,
  ExclamationCircleIcon: () => <span data-testid="exclamation-icon" />,
  PlayIcon: () => <span data-testid="play-icon" />,
  QueueListIcon: () => <span data-testid="queue-icon" />,
  XCircleIcon: () => <span data-testid="x-circle-icon" />,
  XMarkIcon: () => <span data-testid="x-mark-icon" />,
}))

jest.mock('@headlessui/react', () => ({
  Dialog: ({ children, open, onClose }: any) =>
    open ? (
      <div
        data-testid="dialog"
        onClick={(e: any) => {
          if (e.target === e.currentTarget) onClose?.()
        }}
      >
        {typeof children === 'function' ? children({ open }) : children}
      </div>
    ) : null,
  DialogPanel: ({ children, className }: any) => (
    <div data-testid="dialog-panel" className={className}>
      {children}
    </div>
  ),
  DialogTitle: ({ children, className }: any) => (
    <h2 data-testid="dialog-title" className={className}>
      {children}
    </h2>
  ),
}))

// ---- API Mocks ----
const mockGetProjectEvaluationResults = jest.fn()
const mockGetProjectResultsByTaskModel = jest.fn()
const mockGetTaskEvaluation = jest.fn()
const mockApiClientGet = jest.fn()
const mockGetProjectEvaluationMethods = jest.fn()

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: null }),
}))

jest.mock('@/utils/permissions', () => ({
  canStartGeneration: () => false,
}))

jest.mock('@/lib/api/client', () => ({
  apiClient: {
    getProjectEvaluationResults: (...args: any[]) =>
      mockGetProjectEvaluationResults(...args),
    getProjectResultsByTaskModel: (...args: any[]) =>
      mockGetProjectResultsByTaskModel(...args),
    getTaskEvaluation: (...args: any[]) => mockGetTaskEvaluation(...args),
    get: (...args: any[]) => mockApiClientGet(...args),
    evaluations: {
      computeStatistics: jest.fn(),
      getProjectEvaluationMethods: (...args: any[]) =>
        mockGetProjectEvaluationMethods(...args),
    },
  },
}))

const mockGetTask = jest.fn()
const mockGetTaskAnnotations = jest.fn()

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    getTask: (...args: any[]) => mockGetTask(...args),
    getTaskAnnotations: (...args: any[]) => mockGetTaskAnnotations(...args),
  },
}))

// ---- Test Data (matching the shapes used by the component) ----

function makeTaskModelData() {
  return {
    evaluation_id: 'eval-001',
    models: ['gpt-4', 'claude-3'],
    model_names: { 'gpt-4': 'GPT-4', 'claude-3': 'Claude 3' },
    tasks: [
      {
        task_id: 'task-111',
        task_preview: 'Test question 1',
        scores: { 'gpt-4': 0.85, 'claude-3': 0.72 },
        has_annotation: true,
        generation_models: ['gpt-4', 'claude-3'],
      },
    ],
    summary: {
      'gpt-4': { avg: 0.85, count: 1, model_name: 'GPT-4' },
      'claude-3': { avg: 0.72, count: 1, model_name: 'Claude 3' },
    },
  }
}

function makeProjectResults() {
  return {
    project_id: 'p1',
    evaluations: [
      {
        evaluation_id: 'eval-001',
        model_id: 'gpt-4',
        status: 'completed',
        created_at: new Date().toISOString(),
        completed_at: new Date().toISOString(),
        samples_evaluated: 10,
        sample_results_count: 10,
        error_message: null,
        evaluation_configs: [
          {
            id: 'config-1',
            metric: 'exact_match',
            display_name: 'Exact Match',
            metric_type: 'automated',
            metric_parameters: {},
            prediction_fields: ['answer'],
            reference_fields: ['gold_answer'],
            enabled: true,
          },
        ],
        results_by_config: {
          'config-1': {
            field_results: [
              {
                combo_key: 'answer_vs_gold_answer',
                prediction_field: 'answer',
                reference_field: 'gold_answer',
                scores: { exact_match: 0.85 },
              },
            ],
            aggregate_score: 0.85,
          },
        },
        progress: { samples_passed: 8, samples_failed: 2, samples_skipped: 0 },
      },
    ],
    total_count: 1,
  }
}

const DATA_VIEW_PROPS = {
  viewType: 'data' as const,
  // Issue #111: prop renamed from `selectedMetrics` to `selectedConfigIds`.
  // The default fixture's evaluation_config carries id='exact_match',
  // so keeping the same string id keeps the existing test setup valid.
  selectedConfigIds: ['exact_match'],
}

function setupMocks() {
  mockGetProjectEvaluationMethods.mockResolvedValue(null)
  mockGetProjectEvaluationResults.mockResolvedValue(makeProjectResults())
  mockGetProjectResultsByTaskModel.mockResolvedValue(makeTaskModelData())
  mockGetTask.mockResolvedValue({
    id: 'task-111',
    data: { text: 'Hello world' },
  })
  mockGetTaskAnnotations.mockResolvedValue([
    {
      id: 'ann-1',
      task_id: 1,
      completed_by: 'admin',
      result: [
        {
          value: 'answer text',
          from_name: 'answer',
          to_name: 'text',
          type: 'textarea',
        },
      ],
      was_cancelled: false,
      ground_truth: true,
      lead_time: 45.5,
      created_at: '2025-01-01T00:00:00Z',
    },
    {
      id: 'ann-2',
      task_id: 1,
      completed_by: 'user-2',
      result: [
        {
          value: { choices: ['A'] },
          from_name: 'choice',
          to_name: 'text',
          type: 'choices',
        },
      ],
      was_cancelled: true,
      ground_truth: false,
      lead_time: null,
      created_at: '2025-01-02T00:00:00Z',
    },
  ])
  mockApiClientGet.mockResolvedValue({
    results: [
      {
        task_id: 'task-111',
        model_id: 'gpt-4',
        generation_id: 'gen-1',
        status: 'completed',
        result: {
          generated_text: 'Generated response text here',
          fields: { answer: 'structured' },
        },
        prompt_used: 'The prompt used',
        generated_at: '2025-01-01T12:00:00Z',
        generation_time_seconds: 2.5,
        structure_key: 'default',
      },
    ],
  })
  // All three results carry `exact_match` so the per-metric filter
  // (selectedMetricName, added in 56b53b0 academic-rigor) doesn't drop
  // them when the table is showing exact_match. The pass/fail/error
  // assertions in "switches to evaluation tab" need all three rendered.
  mockGetTaskEvaluation.mockResolvedValue({
    results: [
      {
        id: 'result-1',
        field_name: 'exact_match-answer',
        answer_type: 'text',
        passed: true,
        confidence_score: 0.95,
        metrics: {
          exact_match: 1,
          bleu: 0.85,
          llm_judge_response: {
            score: 4.5,
            reasoning: 'Good answer',
          },
        },
      },
      {
        id: 'result-2',
        field_name: 'exact_match-choice',
        answer_type: 'single_choice',
        passed: false,
        confidence_score: null,
        metrics: { exact_match: 0 },
      },
      {
        id: 'result-3',
        field_name: 'exact_match-optional',
        answer_type: 'text',
        passed: null,
        confidence_score: null,
        error_message: 'Scoring failed',
        metrics: { exact_match: 0 },
      },
    ],
  })
}

describe('EvaluationResults - modal and handler coverage', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    setupMocks()
  })

  async function renderDataView() {
    render(<EvaluationResults projectId="p1" {...DATA_VIEW_PROPS} />)
    await waitFor(() =>
      expect(mockGetProjectEvaluationResults).toHaveBeenCalled(),
    )
    await waitFor(
      () => {
        // Wait for task model data to load and render the data table
        const taskLinks = screen.queryAllByTitle(
          'evaluation.multiFieldResults.clickToViewTaskData',
        )
        return taskLinks.length > 0
      },
      { timeout: 5000 },
    )
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50))
    })
  }

  it('opens task data modal when task link is clicked', async () => {
    await renderDataView()

    const taskLinks = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewTaskData',
    )
    if (taskLinks.length > 0) {
      await act(async () => {
        fireEvent.click(taskLinks[0])
      })

      await waitFor(() => expect(mockGetTask).toHaveBeenCalledWith('task-111'))
      await waitFor(() =>
        expect(screen.getByTestId('task-data-view-modal')).toBeInTheDocument(),
      )

      // Close modal
      fireEvent.click(screen.getByTestId('close-task-modal'))
      await waitFor(() =>
        expect(
          screen.queryByTestId('task-data-view-modal'),
        ).not.toBeInTheDocument(),
      )
    }
  })

  it('handles task click failure', async () => {
    mockGetTask.mockRejectedValue(new Error('Not found'))
    await renderDataView()

    const taskLinks = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewTaskData',
    )
    if (taskLinks.length > 0) {
      await act(async () => {
        fireEvent.click(taskLinks[0])
      })
      await waitFor(() =>
        expect(mockAddToast).toHaveBeenCalledWith(expect.any(String), 'error'),
      )
    }
  })

  it('opens result details modal when score cell is clicked', async () => {
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })

      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )

      // Verify the modal is open and APIs were called
      // Note: getTaskAnnotations is only called for annotator cells, not model cells
      await waitFor(() => {
        expect(mockApiClientGet).toHaveBeenCalled()
        expect(mockGetTaskEvaluation).toHaveBeenCalled()
      })
    }
  })

  it('switches to generation tab in result details modal', async () => {
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })
      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )
      await act(async () => {
        await new Promise((r) => setTimeout(r, 100))
      })

      // Click generation tab
      fireEvent.click(
        screen.getByText('evaluation.multiFieldResults.generationResults'),
      )
      await waitFor(() => {
        expect(
          screen.getByText('Generated response text here'),
        ).toBeInTheDocument()
      })
    }
  })

  it('switches to evaluation tab and shows pass/fail/error results with LLM judge', async () => {
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })
      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )
      await act(async () => {
        await new Promise((r) => setTimeout(r, 100))
      })

      // Click evaluation tab
      fireEvent.click(
        screen.getByText('evaluation.multiFieldResults.evaluationResults'),
      )
      await waitFor(() => {
        expect(
          screen.getByText('evaluation.multiFieldResults.passed'),
        ).toBeInTheDocument()
        expect(
          screen.getByText('evaluation.multiFieldResults.notPassed'),
        ).toBeInTheDocument()
        expect(
          screen.getByText('evaluation.multiFieldResults.error'),
        ).toBeInTheDocument()
      })
    }
  })

  it('marks history and research rows, unscoped without a selected method', async () => {
    mockGetTaskEvaluation.mockResolvedValue({
      results: [
        {
          id: 'current',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: true,
          metrics: { exact_match: 1 },
          is_current: true,
          is_official: true,
        },
        {
          id: 'older',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: false,
          metrics: { exact_match: 0 },
          is_current: false,
          is_official: true,
        },
        {
          id: 'other-config',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: true,
          metrics: { exact_match: 1 },
          is_current: true,
          is_official: false,
        },
      ],
    })
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    expect(scoreCells.length).toBeGreaterThan(0)
    await act(async () => {
      fireEvent.click(scoreCells[0])
    })
    await waitFor(() => expect(mockGetTaskEvaluation).toHaveBeenCalled())
    // History off and research data hidden by default. This view has no
    // method entry selected (the page filter matches none of the runs'
    // configs), so the fetch is not scoped to one.
    const call = mockGetTaskEvaluation.mock.calls[0]
    expect(call[2]).toBe(false)
    expect(call[4]).toEqual({ includeResearch: false })

    fireEvent.click(
      screen.getByText('evaluation.multiFieldResults.evaluationResults'),
    )
    await waitFor(() => {
      expect(
        screen.getAllByText('evaluation.multiFieldResults.historyBadge'),
      ).toHaveLength(1)
      expect(
        screen.getAllByText('evaluation.multiFieldResults.researchBadge'),
      ).toHaveLength(1)
    })
  })

  it('labels a score another config of the method supplies', async () => {
    mockGetTaskEvaluation.mockResolvedValue({
      results: [
        {
          id: 'stand-in',
          field_name: 'judge-b|human:loesung|task.musterloesung',
          answer_type: 'text',
          passed: true,
          metrics: { llm_judge_custom: 0.5 },
          is_current: true,
          is_official: true,
          stands_in_for_config_id: 'judge-a',
          evaluation_config_label: 'Score (model B)',
        },
        {
          id: 'unnamed-stand-in',
          field_name: 'judge-c|human:loesung|task.musterloesung',
          answer_type: 'text',
          passed: true,
          metrics: { llm_judge_custom: 0.4 },
          is_current: true,
          is_official: true,
          stands_in_for_config_id: 'judge-a',
          evaluation_config_label: null,
        },
        {
          id: 'official',
          field_name: 'judge-a|human:loesung|task.musterloesung',
          answer_type: 'text',
          passed: true,
          metrics: { llm_judge_custom: 0.9 },
          is_current: true,
          is_official: true,
          stands_in_for_config_id: null,
        },
      ],
    })
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    await act(async () => {
      fireEvent.click(scoreCells[0])
    })
    await waitFor(() => expect(mockGetTaskEvaluation).toHaveBeenCalled())
    fireEvent.click(
      screen.getByText('evaluation.multiFieldResults.evaluationResults'),
    )
    await waitFor(() => {
      expect(
        screen.getAllByText('evaluation.multiFieldResults.standInBadge'),
      ).toHaveLength(1)
      expect(
        screen.getAllByText('evaluation.multiFieldResults.standInBadgeUnnamed'),
      ).toHaveLength(1)
    })
    expect(
      screen.getByText('evaluation.multiFieldResults.standInBadge'),
    ).toHaveAttribute('title', 'evaluation.multiFieldResults.standInHint')
    expect(
      screen.queryByText('evaluation.multiFieldResults.researchBadge'),
    ).not.toBeInTheDocument()
  })

  it('scopes the modal fetch to the selected method group or config', async () => {
    const groupedConfigs = ['judge-a', 'judge-b'].map((id) => ({
      id,
      metric: 'llm_judge_custom',
      display_name: id,
      metric_type: 'llm',
      metric_parameters: {},
      prediction_fields: ['human:loesung'],
      reference_fields: ['task.musterloesung'],
      enabled: true,
    }))
    const results = makeProjectResults()
    results.evaluations[0].evaluation_configs = groupedConfigs
    results.evaluations[0].results_by_config = {}
    mockGetProjectEvaluationResults.mockResolvedValue(results)
    mockGetProjectEvaluationMethods.mockResolvedValue({
      groups: [
        {
          key: 'score',
          method_key: 'group:score',
          label: 'Score',
          config_ids: ['judge-a', 'judge-b'],
          default_official_config_id: 'judge-a',
        },
      ],
      research_config_ids: ['judge-b'],
    })

    render(
      <EvaluationResults
        projectId="p1"
        viewType="data"
        evaluationConfigs={groupedConfigs}
        selectedConfigIds={['judge-a', 'judge-b']}
      />,
    )
    const openCell = async () => {
      const cells = await screen.findAllByTitle(
        'evaluation.multiFieldResults.clickToViewResponse',
      )
      await act(async () => {
        fireEvent.click(cells[0])
      })
      await waitFor(() => expect(mockGetTaskEvaluation).toHaveBeenCalled())
      return mockGetTaskEvaluation.mock.calls.at(-1)!
    }

    // Research data hidden: the group is the one entry, fetched as a group.
    await waitFor(() => {
      expect(
        mockGetProjectResultsByTaskModel.mock.calls.some(
          (c) => c[5]?.methodGroup === 'score',
        ),
      ).toBe(true)
    })
    expect((await openCell())[4]).toEqual({
      methodGroup: 'score',
      includeResearch: false,
    })

    // Research data shown: every config is its own entry again.
    fireEvent.click(
      await screen.findByRole('checkbox', { name: /showResearch/ }),
    )
    await waitFor(() => {
      expect(
        mockGetProjectResultsByTaskModel.mock.calls.some(
          (c) => c[4] === 'judge-a',
        ),
      ).toBe(true)
    })
    mockGetTaskEvaluation.mockClear()
    expect((await openCell())[4]).toEqual({
      evaluationConfigIds: ['judge-a'],
      includeResearch: true,
    })
  })

  it('marks a cell without answer and a cut-off answer, and counts both', async () => {
    mockGetProjectResultsByTaskModel.mockResolvedValue({
      evaluation_id: 'eval-001',
      models: ['gpt-4'],
      model_names: { 'gpt-4': 'GPT-4' },
      tasks: [
        {
          task_id: 'task-111',
          task_preview: 'Cut off',
          scores: { 'gpt-4': 0.3 },
          generation_models: ['gpt-4'],
          truncated_models: ['gpt-4'],
          failed_generations: {},
        },
        {
          task_id: 'task-222',
          task_preview: 'No answer',
          scores: {},
          generation_models: [],
          truncated_models: [],
          failed_generations: {
            'gpt-4': {
              error_message: 'the model returned only reasoning',
              structure_key: 'fallloesung',
              finish_reason: 'length',
              truncated: true,
            },
          },
        },
      ],
      summary: {
        'gpt-4': {
          avg: 0.3,
          count: 1,
          model_name: 'GPT-4',
          no_answer: 1,
          truncated: 1,
        },
      },
    })
    await renderDataView()

    expect(screen.getByTestId('cell-cut-off')).toHaveTextContent(
      'evaluation.multiFieldResults.cutOff',
    )
    const noAnswer = screen.getByTestId('cell-no-answer')
    expect(noAnswer).toHaveTextContent('evaluation.multiFieldResults.noAnswer')
    // The no-answer cell replaces the plain "n/a".
    expect(screen.queryByText('n/a')).not.toBeInTheDocument()
    expect(screen.getByTestId('summary-no-answer')).toHaveTextContent(
      'evaluation.multiFieldResults.summaryNoAnswer',
    )
    expect(screen.getByTestId('summary-cut-off')).toHaveTextContent(
      'evaluation.multiFieldResults.summaryCutOff',
    )
  })

  it('shows a waiting draft next to the released grade, in the cell and the modal', async () => {
    mockGetProjectResultsByTaskModel.mockResolvedValue({
      evaluation_id: 'eval-001',
      models: ['annotator:user-1'],
      model_names: { 'annotator:user-1': 'User 1' },
      tasks: [
        {
          task_id: 'task-111',
          task_preview: 'Test question 1',
          scores: { 'annotator:user-1': 0.8 },
          has_annotation: true,
          generation_models: [],
          annotator_columns: ['annotator:user-1'],
          drafts: {
            'annotator:user-1': {
              value: 0.3,
              review_status: 'draft',
              created_at: '2026-11-02T09:00:00Z',
              task_evaluation_id: 'draft-row',
            },
          },
        },
      ],
      summary: {
        'annotator:user-1': { avg: 0.8, count: 1, model_name: 'User 1' },
      },
    })
    mockGetTaskAnnotations.mockResolvedValue([])
    mockGetTaskEvaluation.mockResolvedValue({
      results: [
        {
          id: 'released-row',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: true,
          metrics: { exact_match: 0.8 },
          is_current: true,
          review_status: 'released',
          is_waiting_draft: false,
        },
        {
          id: 'draft-row',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: false,
          metrics: { exact_match: 0.3 },
          is_current: false,
          review_status: 'checked',
          is_waiting_draft: true,
        },
      ],
    })
    await renderDataView()

    // The cell keeps the released grade and shows the draft under it.
    const draftCell = screen.getByTestId('cell-draft')
    expect(draftCell).toHaveTextContent(
      'evaluation.multiFieldResults.draftCell',
    )
    expect(
      screen.getAllByTitle('evaluation.multiFieldResults.clickToViewResponse'),
    ).toHaveLength(1)

    await act(async () => {
      fireEvent.click(draftCell)
    })
    await waitFor(() => expect(mockGetTaskEvaluation).toHaveBeenCalled())
    fireEvent.click(
      screen.getByText('evaluation.multiFieldResults.evaluationResults'),
    )
    await waitFor(() => {
      expect(screen.getAllByTestId('draft-badge')).toHaveLength(1)
    })
    // The draft is labelled with its review state, not as history.
    expect(screen.getByTestId('draft-badge')).toHaveTextContent(
      'evaluation.multiFieldResults.draftBadgeStatus',
    )
    expect(
      screen.queryByText('evaluation.multiFieldResults.historyBadge'),
    ).not.toBeInTheDocument()
  })

  it('labels a plain batch row that is not the grade as a batch result', async () => {
    mockGetProjectResultsByTaskModel.mockResolvedValue({
      evaluation_id: 'eval-001',
      models: ['annotator:user-1'],
      model_names: { 'annotator:user-1': 'User 1' },
      tasks: [
        {
          task_id: 'task-111',
          task_preview: 'Test question 1',
          scores: { 'annotator:user-1': 0.8 },
          has_annotation: true,
          generation_models: [],
          annotator_columns: ['annotator:user-1'],
        },
      ],
      summary: {
        'annotator:user-1': { avg: 0.8, count: 1, model_name: 'User 1' },
      },
    })
    mockGetTaskAnnotations.mockResolvedValue([])
    mockGetTaskEvaluation.mockResolvedValue({
      results: [
        {
          id: 'submit-row',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: true,
          metrics: { exact_match: 0.8 },
          is_current: true,
          review_status: null,
          is_waiting_draft: false,
          grading_origin: 'submit',
          is_batch_result: false,
        },
        {
          id: 'batch-row',
          field_name: 'exact_match-answer',
          answer_type: 'text',
          passed: false,
          metrics: { exact_match: 0.3 },
          is_current: false,
          review_status: 'released',
          is_waiting_draft: false,
          grading_origin: 'batch',
          is_batch_result: true,
        },
      ],
    })
    await renderDataView()

    await act(async () => {
      fireEvent.click(
        screen.getAllByTitle(
          'evaluation.multiFieldResults.clickToViewResponse',
        )[0],
      )
    })
    await waitFor(() => expect(mockGetTaskEvaluation).toHaveBeenCalled())
    fireEvent.click(
      screen.getByText('evaluation.multiFieldResults.evaluationResults'),
    )
    await waitFor(() => {
      expect(screen.getAllByTestId('batch-result-badge')).toHaveLength(1)
    })
    // A batch result is neither a draft nor history.
    expect(screen.getByTestId('batch-result-badge')).toHaveTextContent(
      'evaluation.multiFieldResults.batchResultBadge',
    )
    expect(screen.queryByTestId('draft-badge')).not.toBeInTheDocument()
    expect(
      screen.queryByText('evaluation.multiFieldResults.historyBadge'),
    ).not.toBeInTheDocument()
  })

  it('calls annotation API for annotator cells', async () => {
    mockGetProjectResultsByTaskModel.mockResolvedValue({
      evaluation_id: 'eval-001',
      models: ['annotator:user-1'],
      model_names: { 'annotator:user-1': 'User 1' },
      tasks: [
        {
          task_id: 'task-111',
          task_preview: 'Test question 1',
          scores: { 'annotator:user-1': 0.9 },
          has_annotation: true,
          generation_models: [],
        },
      ],
      summary: {
        'annotator:user-1': { avg: 0.9, count: 1, model_name: 'User 1' },
      },
    })
    mockGetTaskAnnotations.mockResolvedValue([])
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })
      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )
      await waitFor(() => expect(mockGetTaskAnnotations).toHaveBeenCalled())
    }
  })

  it('shows empty generation state', async () => {
    mockApiClientGet.mockResolvedValue({ results: [] })
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })
      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )
      await act(async () => {
        await new Promise((r) => setTimeout(r, 100))
      })

      fireEvent.click(
        screen.getByText('evaluation.multiFieldResults.generationResults'),
      )
      await waitFor(() => {
        expect(
          screen.getByText('evaluation.multiFieldResults.noGenerationData'),
        ).toBeInTheDocument()
      })
    }
  })

  it('shows empty evaluation state', async () => {
    mockGetTaskEvaluation.mockResolvedValue({ results: [] })
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })
      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )
      await act(async () => {
        await new Promise((r) => setTimeout(r, 100))
      })

      fireEvent.click(
        screen.getByText('evaluation.multiFieldResults.evaluationResults'),
      )
      await waitFor(() => {
        expect(
          screen.getByText('evaluation.multiFieldResults.noEvalResults'),
        ).toBeInTheDocument()
      })
    }
  })

  it('closes result details modal', async () => {
    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })
      await waitFor(() =>
        expect(screen.getByTestId('dialog')).toBeInTheDocument(),
      )

      // Close via XMarkIcon button
      const closeBtn = screen
        .getAllByRole('button')
        .find((b) => b.querySelector('[data-testid="x-mark-icon"]'))
      if (closeBtn) {
        fireEvent.click(closeBtn)
        await waitFor(() =>
          expect(screen.queryByTestId('dialog')).not.toBeInTheDocument(),
        )
      }
    }
  })

  it('skips generation fetch for annotator model', async () => {
    mockGetProjectResultsByTaskModel.mockResolvedValue({
      evaluation_id: 'eval-001',
      models: ['annotator:user-1'],
      model_names: { 'annotator:user-1': 'User 1' },
      tasks: [
        {
          task_id: 'task-111',
          task_preview: 'Test',
          scores: { 'annotator:user-1': 0.9 },
          has_annotation: true,
          generation_models: [],
        },
      ],
      summary: {
        'annotator:user-1': { avg: 0.9, count: 1, model_name: 'User 1' },
      },
    })

    await renderDataView()

    const scoreCells = screen.queryAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    if (scoreCells.length > 0) {
      await act(async () => {
        fireEvent.click(scoreCells[0])
      })

      // Should NOT call the generation API for annotator models
      await act(async () => {
        await new Promise((r) => setTimeout(r, 100))
      })
      expect(mockApiClientGet).not.toHaveBeenCalled()
    }
  })

  // Registration is module-global: keep this test last in the file.
  it('wraps the result detail modal in the registered rubric host with the project id', async () => {
    registerSlot('EvaluationRunRubricHost', ({ projectId, children }: any) => (
      <div data-testid="rubric-host" data-project-id={projectId}>
        {children}
      </div>
    ))
    await renderDataView()

    const scoreCells = screen.getAllByTitle(
      'evaluation.multiFieldResults.clickToViewResponse',
    )
    await act(async () => {
      fireEvent.click(scoreCells[0])
    })

    const host = await screen.findByTestId('rubric-host')
    expect(host).toHaveAttribute('data-project-id', 'p1')
    await waitFor(() =>
      expect(within(host).getByTestId('dialog')).toBeInTheDocument(),
    )
  })
})
