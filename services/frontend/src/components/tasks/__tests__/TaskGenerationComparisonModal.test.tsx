/**
 * Tests for TaskGenerationComparisonModal — the per-task "all generations"
 * modal that shows one tab per model.
 */

import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

const mockGet = jest.fn()
jest.mock('@/lib/api/client', () => ({
  apiClient: { get: (...args: any[]) => mockGet(...args) },
}))

import { TaskGenerationComparisonModal } from '../TaskGenerationComparisonModal'

const baseTask: any = {
  id: 'task-1',
  project_id: 'project-1',
  data: { text: 'Sample task text' },
  meta: {},
  is_labeled: false,
  total_annotations: 0,
  cancelled_annotations: 0,
  total_generations: 2,
  created_at: '2024-01-01T00:00:00Z',
}

describe('TaskGenerationComparisonModal', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockGet.mockResolvedValue({
      task_id: 'task-1',
      model_id: 'model-a',
      results: [
        {
          task_id: 'task-1',
          model_id: 'model-a',
          generation_id: 'g1',
          status: 'completed',
          result: { generated_text: 'Hello from model A' },
        },
      ],
    })
  })

  it('does not render when closed', () => {
    const { container } = render(
      <TaskGenerationComparisonModal
        task={baseTask}
        isOpen={false}
        onClose={() => {}}
        projectId="project-1"
      />,
    )
    expect(container.querySelector('[role="dialog"]')).not.toBeInTheDocument()
  })

  it('renders a tab per model and loads the selected model with include_history', async () => {
    render(
      <TaskGenerationComparisonModal
        task={{ ...baseTask, generation_models: ['model-a', 'model-b'] }}
        isOpen
        onClose={() => {}}
        projectId="project-1"
      />,
    )

    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())

    // One tab per model.
    expect(screen.getByText('model-a')).toBeInTheDocument()
    expect(screen.getByText('model-b')).toBeInTheDocument()

    // The first model's results are fetched and rendered.
    await waitFor(() => expect(mockGet).toHaveBeenCalled())
    await waitFor(() =>
      expect(screen.getByText('Hello from model A')).toBeInTheDocument(),
    )

    // Fetch uses include_history so per-model totals reconcile with the count.
    const firstUrl = mockGet.mock.calls[0][0] as string
    expect(firstUrl).toContain('model_id=model-a')
    expect(firstUrl).toContain('include_history=true')
  })

  it('shows the run status as the shared, translated status badge', async () => {
    render(
      <TaskGenerationComparisonModal
        task={{ ...baseTask, generation_models: ['model-a'] }}
        isOpen
        onClose={() => {}}
        projectId="project-1"
      />,
    )

    const badge = await screen.findByTestId('run-status-badge')
    expect(badge).toHaveAttribute('data-status', 'completed')
    expect(badge).not.toHaveTextContent(/^completed$/)
    expect(badge).toHaveClass('dark:bg-emerald-900/30')
  })

  it('shows the empty state and fetches nothing when there are no models', async () => {
    render(
      <TaskGenerationComparisonModal
        task={{ ...baseTask, generation_models: [] }}
        isOpen
        onClose={() => {}}
        projectId="project-1"
      />,
    )

    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())
    expect(
      screen.getByText(/generation\.comparison\.modal\.noGenerations/i),
    ).toBeInTheDocument()
    expect(mockGet).not.toHaveBeenCalled()
  })
  it('names a custom model by its display name and keeps the id as a hint', async () => {
    const custom = 'custom-d9702614-f8a0-4034-adf2-0b2d71f0480c'
    render(
      <TaskGenerationComparisonModal
        task={{
          ...baseTask,
          generation_models: [custom, 'model-b'],
          generation_model_names: { [custom]: 'Bienenelfe-1.1' },
        }}
        isOpen
        onClose={() => {}}
        projectId="project-1"
      />,
    )
    const tab = await screen.findByRole('tab', { name: 'Bienenelfe-1.1' })
    expect(tab).toHaveAttribute('title', custom)
    expect(screen.queryByText(custom)).not.toBeInTheDocument()
    // A model without a name keeps its id.
    expect(screen.getByRole('tab', { name: 'model-b' })).toBeInTheDocument()
  })

  it('scrolls the selected tab into view', async () => {
    const scrollIntoView = jest.fn()
    const original = HTMLElement.prototype.scrollIntoView
    HTMLElement.prototype.scrollIntoView = scrollIntoView
    try {
      const models = Array.from({ length: 31 }, (_, i) => `model-${i}`)
      render(
        <TaskGenerationComparisonModal
          task={{ ...baseTask, generation_models: models }}
          isOpen
          onClose={() => {}}
          projectId="project-1"
        />,
      )
      const last = await screen.findByRole('tab', { name: 'model-30' })
      scrollIntoView.mockClear()
      fireEvent.click(last)
      await waitFor(() => expect(scrollIntoView.mock.contexts).toContain(last))
    } finally {
      HTMLElement.prototype.scrollIntoView = original
    }
  })

  it('shows a long answer clamped with a show-more toggle and no leading blank lines', async () => {
    const answer = 'Gutachten.\n' + 'Der Verweis war rechtmäßig.\n'.repeat(150)
    mockGet.mockResolvedValue({
      task_id: 'task-1',
      model_id: 'model-a',
      results: [
        {
          task_id: 'task-1',
          model_id: 'model-a',
          generation_id: 'g1',
          status: 'completed',
          result: { generated_text: '\n\n  \n' + answer },
        },
      ],
    })
    render(
      <TaskGenerationComparisonModal
        task={{ ...baseTask, generation_models: ['model-a'] }}
        isOpen
        onClose={() => {}}
        projectId="project-1"
      />,
    )
    const block = await screen.findByTestId('generation-result-text')
    // The whole answer is there, starting with its first real line.
    expect(block.firstElementChild?.textContent).toBe(answer)
    expect(block).toHaveAttribute('data-clamped', 'true')
    fireEvent.click(screen.getByTestId('generation-result-text-toggle'))
    expect(block).toHaveAttribute('data-clamped', 'false')
  })
})
