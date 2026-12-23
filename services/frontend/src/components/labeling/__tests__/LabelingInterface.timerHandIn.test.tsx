/**
 * @jest-environment jsdom
 *
 * The exam timer's hand-in on the labeling page (core 2.135):
 * - GET timer-status falls back to the plain flow only on a 404; a 5xx or
 *   a network error is retried, and a strict-timer project then keeps the
 *   student on a retry screen instead of starting the timer blind.
 * - A session that still runs after the access window closed
 *   (late_submission_open) keeps the editor, drafts and submit on, with a
 *   late notice; until the status is known the editor is not mounted.
 * - The strict auto-submit at 0:00 retries on a 5xx or a network error,
 *   takes a 409 timer_completed / timer_expired as handed in by the
 *   server, and flushes the draft when every attempt failed.
 * - "Zeit abgelaufen" shows what was handed in, read-only.
 */

import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useRouter, useSearchParams } from 'next/navigation'
import { LabelingInterface } from '../LabelingInterface'

jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
  useSearchParams: jest.fn(),
}))

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    getTaskAnnotations: jest.fn().mockResolvedValue([]),
    saveDraft: jest.fn().mockResolvedValue(undefined),
    createAnnotation: jest.fn().mockResolvedValue({ id: 'auto-ann-1' }),
  },
}))

// The retries run without their 1, 2 and 4 s waits.
const mockSleep = jest.fn(() => Promise.resolve())
jest.mock('@/lib/api/transientRetry', () => {
  const actual = jest.requireActual('@/lib/api/transientRetry')
  return {
    ...actual,
    withTransientRetry: (request: any, options: any = {}) =>
      actual.withTransientRetry(request, { ...options, sleep: mockSleep }),
  }
})

import { useAuth } from '@/contexts/AuthContext'
import { projectsAPI } from '@/lib/api/projects'

const mockSlots: Record<string, any> = {}
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: (name: string) => mockSlots[name] ?? null,
}))

jest.mock('../DynamicAnnotationInterface', () => ({
  DynamicAnnotationInterface: function MockDynamicAnnotationInterface({
    onSubmit,
    readOnly,
    showSubmitButton,
    enableAutoSave,
    initialValues,
  }: any) {
    return (
      <div
        data-testid="dynamic-annotation-interface"
        data-read-only={String(!!readOnly)}
        data-show-submit={String(!!showSubmitButton)}
        data-auto-save={String(enableAutoSave !== false)}
      >
        {(initialValues || []).map((r: any) => (
          <span key={r.from_name}>{String(r.value?.text ?? r.value)}</span>
        ))}
        <button
          data-testid="mock-submit"
          onClick={() =>
            onSubmit?.([
              { from_name: 'a', to_name: 'text', type: 'textarea', value: 'x' },
            ])
          }
        >
          Submit
        </button>
      </div>
    )
  },
}))

jest.mock('@/lib/api/questionnaires', () => ({
  questionnairesAPI: {
    list: jest.fn(() =>
      Promise.resolve({ questionnaires: [], can_edit: false }),
    ),
    status: jest.fn(() => Promise.resolve({ due: false, questionnaire: null })),
  },
}))

jest.mock('@/hooks/useActivityTracker', () => ({
  useActivityTracker: () => ({
    start: jest.fn(),
    getData: jest
      .fn()
      .mockReturnValue({ activeMs: 1000, focusedMs: 900, tabSwitches: 0 }),
  }),
}))

jest.mock('@/lib/utils/variantHash', () => ({
  selectVariant: jest.fn().mockReturnValue(null),
}))

jest.mock('@/lib/utils/logger', () => ({
  logger: { debug: jest.fn(), warn: jest.fn(), error: jest.fn() },
}))

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: jest.fn(),
  useOptionalAuth: () => null,
}))

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)

jest.mock('date-fns', () => ({
  formatDistanceToNow: () => '3 minutes',
}))

jest.mock('@/stores/projectStore', () => ({
  useProjectStore: jest.fn(),
}))

const mockPush = jest.fn()
const mockApiGet = jest.fn()

function setupMocks(storeOverrides: any = {}) {
  ;(useRouter as jest.Mock).mockReturnValue({ push: mockPush })
  ;(useSearchParams as jest.Mock).mockReturnValue({
    get: jest.fn().mockReturnValue(null),
  })
  ;(useAuth as jest.Mock).mockReturnValue({
    user: { id: 'user-1', name: 'Student' },
    apiClient: { get: mockApiGet },
  })
  const store = {
    currentProject: null,
    currentTask: { id: 'task-1', data: {} },
    currentTaskPosition: 1,
    currentTaskTotal: 1,
    loading: false,
    getNextTask: jest.fn().mockResolvedValue({ id: 'task-1' }),
    createAnnotationInternal: jest.fn().mockResolvedValue({ id: 'ann-1' }),
    skipTask: jest.fn(),
    fetchProject: jest.fn().mockResolvedValue(undefined),
    fetchProjectTasks: jest.fn().mockResolvedValue([]),
    taskCycle: [],
    currentTaskIndex: 0,
    setTaskByIndex: jest.fn(),
    advanceToNextTask: jest.fn(),
    completeCurrentTask: jest.fn(),
    labelConfigVersion: 0,
    allTasksCompleted: false,
    resetAnnotationCompletion: jest.fn(),
    ...storeOverrides,
  }
  ;(useProjectStore as unknown as jest.Mock).mockReturnValue(store)
  return store
}

function httpError(status: number, detail?: unknown) {
  const error = new Error(`HTTP error! status: ${status}`) as any
  error.response = { status, data: detail === undefined ? null : { detail } }
  return error
}

function networkError() {
  const error = new Error('unreachable')
  error.name = 'NetworkError'
  return error
}

const HOUR = 3600 * 1000
const strictProject = {
  id: 'proj-1',
  title: 'Klausur',
  label_config: '<View/>',
  strict_timer_enabled: true,
  annotation_time_limit_enabled: true,
  annotation_time_limit_seconds: 600,
}
const lenientProject = { ...strictProject, strict_timer_enabled: false }
const closedWindow = {
  window_start_at: new Date(Date.now() - 3 * HOUR).toISOString(),
  window_end_at: new Date(Date.now() - HOUR).toISOString(),
}
const RUNNING = { is_expired: false, completed_at: null }
const status = (extra: Record<string, unknown> = {}) => ({
  server_time: new Date().toISOString(),
  session: RUNNING,
  ...extra,
})

beforeEach(() => {
  jest.clearAllMocks()
  for (const k of Object.keys(mockSlots)) delete mockSlots[k]
  Storage.prototype.getItem = jest.fn().mockReturnValue(null)
  Storage.prototype.setItem = jest.fn()
  Storage.prototype.removeItem = jest.fn()
  ;(projectsAPI.getTaskAnnotations as jest.Mock).mockResolvedValue([])
  ;(projectsAPI.createAnnotation as jest.Mock).mockResolvedValue({
    id: 'auto-ann-1',
  })
  mockApiGet.mockResolvedValue(status({ session: null }))
})

describe('timer status', () => {
  it('falls back to the plain flow on a 404 (no timer endpoints)', async () => {
    mockApiGet.mockRejectedValue(httpError(404))
    setupMocks({ currentProject: strictProject })
    render(<LabelingInterface projectId="proj-1" />)
    await waitFor(() =>
      expect(
        screen.getByTestId('dynamic-annotation-interface'),
      ).toHaveAttribute('data-read-only', 'false'),
    )
    expect(mockApiGet).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('timer-status-error')).not.toBeInTheDocument()
  })

  it('retries a 5xx and then routes as usual', async () => {
    mockApiGet
      .mockRejectedValueOnce(httpError(503))
      .mockRejectedValueOnce(networkError())
      .mockResolvedValueOnce(status({ session: null }))
    setupMocks({ currentProject: strictProject })
    render(<LabelingInterface projectId="proj-1" />)
    await waitFor(() =>
      expect(screen.getByTestId('klausur-pre-start')).toBeInTheDocument(),
    )
    expect(mockApiGet).toHaveBeenCalledTimes(3)
    expect(mockSleep.mock.calls).toEqual([[1000], [2000]])
  })

  it('keeps a strict-timer student on a retry screen, never on the editor', async () => {
    mockApiGet.mockRejectedValue(httpError(502))
    setupMocks({ currentProject: strictProject })
    render(<LabelingInterface projectId="proj-1" />)
    await waitFor(() =>
      expect(screen.getByTestId('timer-status-error')).toBeInTheDocument(),
    )
    expect(mockApiGet).toHaveBeenCalledTimes(4)
    expect(
      screen.queryByTestId('dynamic-annotation-interface'),
    ).not.toBeInTheDocument()

    // Back online: the retry reads the status again.
    mockApiGet.mockResolvedValue(status({ session: null }))
    fireEvent.click(screen.getByText('Try again'))
    await waitFor(() =>
      expect(screen.getByTestId('klausur-pre-start')).toBeInTheDocument(),
    )
  })

  it('a strict timer does not start on a refusal either', async () => {
    mockApiGet.mockRejectedValue(httpError(403))
    setupMocks({ currentProject: strictProject })
    render(<LabelingInterface projectId="proj-1" />)
    await waitFor(() =>
      expect(screen.getByTestId('timer-status-error')).toBeInTheDocument(),
    )
    // A refusal is not repeated.
    expect(mockApiGet).toHaveBeenCalledTimes(1)
  })

  it('without a strict timer the student annotates as before', async () => {
    mockApiGet.mockRejectedValue(networkError())
    setupMocks({ currentProject: lenientProject })
    render(<LabelingInterface projectId="proj-1" />)
    await waitFor(() => expect(mockApiGet).toHaveBeenCalledTimes(4))
    expect(screen.getByTestId('dynamic-annotation-interface')).toHaveAttribute(
      'data-read-only',
      'false',
    )
    expect(screen.queryByTestId('timer-status-error')).not.toBeInTheDocument()
  })
})

describe('hand-in after the closing time', () => {
  it('a running session keeps the closed task writable and says it is late', async () => {
    let answer: (value: unknown) => void = () => {}
    mockApiGet.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve
      }),
    )
    setupMocks({ currentProject: { ...lenientProject, ...closedWindow } })
    render(<LabelingInterface projectId="proj-1" />)
    // Not mounted read-only first: the editor restores the local draft only
    // when it mounts writable.
    expect(screen.getByTestId('timer-status-loading')).toBeInTheDocument()
    expect(
      screen.queryByTestId('dynamic-annotation-interface'),
    ).not.toBeInTheDocument()

    await act(async () => {
      answer(status({ late_submission_open: true }))
    })
    const editor = await screen.findByTestId('dynamic-annotation-interface')
    expect(editor).toHaveAttribute('data-read-only', 'false')
    expect(editor).toHaveAttribute('data-show-submit', 'true')
    expect(editor).toHaveAttribute('data-auto-save', 'true')
    expect(
      screen.getByTestId('labeling-late-submission-notice'),
    ).toHaveTextContent(/marked as late/)
    expect(
      screen.queryByTestId('labeling-read-only-notice'),
    ).not.toBeInTheDocument()
  })

  it('without a running session the closed task stays read-only', async () => {
    mockApiGet.mockResolvedValue(
      status({ session: null, late_submission_open: false }),
    )
    setupMocks({ currentProject: { ...lenientProject, ...closedWindow } })
    render(<LabelingInterface projectId="proj-1" />)
    const editor = await screen.findByTestId('dynamic-annotation-interface')
    expect(editor).toHaveAttribute('data-read-only', 'true')
    expect(screen.getByTestId('labeling-read-only-notice')).toBeInTheDocument()
    expect(
      screen.queryByTestId('labeling-late-submission-notice'),
    ).not.toBeInTheDocument()
  })

  describe('the closing time passes while the student writes', () => {
    let closesAt = 0
    const closingSoon = () => {
      closesAt = Date.now() + 300
      return {
        window_start_at: new Date(Date.now() - HOUR).toISOString(),
        window_end_at: new Date(closesAt).toISOString(),
      }
    }

    async function writeUntilClose(afterClose: Promise<unknown>) {
      mockApiGet
        .mockResolvedValueOnce(status({ late_submission_open: false }))
        .mockReturnValueOnce(afterClose)
      setupMocks({ currentProject: { ...lenientProject, ...closingSoon() } })
      const view = render(<LabelingInterface projectId="proj-1" />)
      const editor = await screen.findByTestId('dynamic-annotation-interface')
      expect(editor).toHaveAttribute('data-read-only', 'false')
      // At the closing time the status is read again.
      await waitFor(() => expect(mockApiGet).toHaveBeenCalledTimes(2), {
        timeout: 3000,
      })
      // Typing re-renders the page while that answer is still out.
      view.rerender(<LabelingInterface projectId="proj-1" />)
      expect(screen.getByTestId('dynamic-annotation-interface')).toBe(editor)
      expect(editor).toHaveAttribute('data-read-only', 'false')
      expect(
        screen.queryByTestId('timer-status-loading'),
      ).not.toBeInTheDocument()
      return editor
    }

    it('a session still running stays writable and is told it is late', async () => {
      let answer: (value: unknown) => void = () => {}
      const editor = await writeUntilClose(
        new Promise((resolve) => {
          answer = resolve
        }),
      )
      await act(async () => {
        answer(status({ late_submission_open: true }))
      })
      expect(
        await screen.findByTestId('labeling-late-submission-notice'),
      ).toHaveTextContent(/marked as late/)
      expect(screen.getByTestId('dynamic-annotation-interface')).toBe(editor)
      expect(editor).toHaveAttribute('data-read-only', 'false')
      expect(editor).toHaveAttribute('data-show-submit', 'true')
      expect(editor).toHaveAttribute('data-auto-save', 'true')
    })

    it('without a late hand-in the task turns read-only', async () => {
      let answer: (value: unknown) => void = () => {}
      await writeUntilClose(
        new Promise((resolve) => {
          answer = resolve
        }),
      )
      await act(async () => {
        answer(status({ late_submission_open: false }))
      })
      expect(
        await screen.findByTestId('labeling-read-only-notice'),
      ).toBeInTheDocument()
      expect(
        screen.getByTestId('dynamic-annotation-interface'),
      ).toHaveAttribute('data-read-only', 'true')
      expect(
        screen.queryByTestId('labeling-late-submission-notice'),
      ).not.toBeInTheDocument()
    })

    it('a clock ahead of the server asks again once the server has closed too', async () => {
      let answer: (value: unknown) => void = () => {}
      const editor = await writeUntilClose(
        new Promise((resolve) => {
          answer = resolve
        }),
      )
      mockApiGet.mockResolvedValueOnce(status({ late_submission_open: true }))
      // The server's clock is 3 s behind: its window is still open.
      await act(async () => {
        answer(
          status({
            late_submission_open: false,
            server_time: new Date(closesAt - 3000).toISOString(),
          }),
        )
      })
      expect(editor).toHaveAttribute('data-read-only', 'false')
      expect(
        screen.queryByTestId('labeling-read-only-notice'),
      ).not.toBeInTheDocument()

      await waitFor(() => expect(mockApiGet).toHaveBeenCalledTimes(3), {
        timeout: 5000,
      })
      expect(
        await screen.findByTestId('labeling-late-submission-notice'),
      ).toHaveTextContent(/marked as late/)
      expect(screen.getByTestId('dynamic-annotation-interface')).toBe(editor)
      expect(editor).toHaveAttribute('data-read-only', 'false')
    }, 15000)
  })

  it('the community edition (404) keeps a closed task read-only', async () => {
    mockApiGet.mockRejectedValue(httpError(404))
    setupMocks({ currentProject: { ...lenientProject, ...closedWindow } })
    render(<LabelingInterface projectId="proj-1" />)
    const editor = await screen.findByTestId('dynamic-annotation-interface')
    expect(editor).toHaveAttribute('data-read-only', 'true')
  })
})

describe('strict auto-submit at 0:00', () => {
  const RESULT = [{ from_name: 'loesung', value: 'live text' }]

  function mountTimer() {
    mockSlots.TimerIntegration = function TimerAtZero({ onAutoSubmit }: any) {
      return (
        <button
          data-testid="fire-auto-submit"
          onClick={() => onAutoSubmit(RESULT)}
        >
          AutoSubmit
        </button>
      )
    }
    mockApiGet.mockResolvedValue(status())
  }

  async function fire() {
    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('fire-auto-submit')
    await act(async () => {
      fireEvent.click(screen.getByTestId('fire-auto-submit'))
    })
  }

  it('retries a 5xx or network error and hands in the live text', async () => {
    mountTimer()
    ;(projectsAPI.createAnnotation as jest.Mock)
      .mockRejectedValueOnce(httpError(503))
      .mockRejectedValueOnce(networkError())
      .mockResolvedValueOnce({ id: 'auto-ann-1', result: RESULT })
    ;(projectsAPI.getTaskAnnotations as jest.Mock)
      .mockResolvedValueOnce([])
      .mockResolvedValue([{ id: 'auto-ann-1', result: RESULT }])
    setupMocks({ currentProject: strictProject })
    await fire()
    await waitFor(() =>
      expect(screen.getByTestId('strict-time-over')).toBeInTheDocument(),
    )
    expect(projectsAPI.createAnnotation).toHaveBeenCalledTimes(3)
    expect(projectsAPI.saveDraft).not.toHaveBeenCalled()
    // What was handed in is shown, read-only.
    const submitted = await screen.findByTestId('strict-time-over-submission')
    expect(submitted).toHaveTextContent('live text')
    expect(
      submitted.querySelector('[data-testid="dynamic-annotation-interface"]'),
    ).toHaveAttribute('data-read-only', 'true')
    expect(screen.getByText(/below you can see it/)).toBeInTheDocument()
  })

  it.each(['timer_completed', 'timer_expired'])(
    'takes a 409 %s as handed in by the server',
    async (code) => {
      mountTimer()
      ;(projectsAPI.createAnnotation as jest.Mock).mockRejectedValue(
        httpError(409, { code, message: 'done' }),
      )
      ;(projectsAPI.getTaskAnnotations as jest.Mock)
        .mockResolvedValueOnce([])
        .mockResolvedValue([
          {
            id: 'server-ann',
            result: [{ from_name: 'l', value: 'server copy' }],
          },
        ])
      setupMocks({ currentProject: strictProject })
      await fire()
      await waitFor(() =>
        expect(screen.getByTestId('strict-time-over')).toBeInTheDocument(),
      )
      expect(projectsAPI.createAnnotation).toHaveBeenCalledTimes(1)
      expect(projectsAPI.saveDraft).not.toHaveBeenCalled()
      // The server's copy is loaded again and shown.
      expect(
        await screen.findByTestId('strict-time-over-submission'),
      ).toHaveTextContent('server copy')
    },
  )

  it('flushes the draft once when every attempt failed', async () => {
    mountTimer()
    ;(projectsAPI.createAnnotation as jest.Mock).mockRejectedValue(
      httpError(500),
    )
    setupMocks({ currentProject: strictProject })
    await fire()
    await waitFor(() =>
      expect(screen.getByTestId('strict-time-over')).toBeInTheDocument(),
    )
    expect(projectsAPI.createAnnotation).toHaveBeenCalledTimes(4)
    expect(projectsAPI.saveDraft).toHaveBeenCalledTimes(1)
    expect(projectsAPI.saveDraft).toHaveBeenCalledWith(
      'proj-1',
      'task-1',
      RESULT,
    )
    // Nothing handed in yet: said so, no submission shown.
    expect(
      screen.getByText(/handed in automatically in a moment/),
    ).toBeInTheDocument()
    expect(
      screen.queryByTestId('strict-time-over-submission'),
    ).not.toBeInTheDocument()
  })

  it('keeps the handed-in text when the reload after it fails', async () => {
    mountTimer()
    ;(projectsAPI.createAnnotation as jest.Mock).mockResolvedValueOnce({
      id: 'auto-ann-1',
      result: RESULT,
    })
    ;(projectsAPI.getTaskAnnotations as jest.Mock)
      .mockResolvedValueOnce([])
      .mockRejectedValue(httpError(503))
    setupMocks({ currentProject: strictProject })
    await fire()
    await waitFor(() =>
      expect(projectsAPI.getTaskAnnotations).toHaveBeenCalledTimes(2),
    )
    await act(async () => {})
    expect(screen.getByTestId('strict-time-over-submission')).toHaveTextContent(
      'live text',
    )
    expect(screen.getByText(/below you can see it/)).toBeInTheDocument()
  })

  it("shows the server's later hand-in once it lands", async () => {
    jest.useFakeTimers()
    try {
      mountTimer()
      ;(projectsAPI.createAnnotation as jest.Mock).mockRejectedValue(
        httpError(500),
      )
      ;(projectsAPI.getTaskAnnotations as jest.Mock)
        .mockResolvedValueOnce([])
        .mockResolvedValueOnce([])
        .mockResolvedValue([
          {
            id: 'server-ann',
            result: [{ from_name: 'l', value: 'server copy' }],
          },
        ])
      setupMocks({ currentProject: strictProject })
      await fire()
      await waitFor(() =>
        expect(projectsAPI.getTaskAnnotations).toHaveBeenCalledTimes(2),
      )
      expect(
        screen.getByText(/handed in automatically in a moment/),
      ).toBeInTheDocument()
      expect(
        screen.queryByTestId('strict-time-over-submission'),
      ).not.toBeInTheDocument()

      // The server's auto-submit lands within its 30 s grace.
      await act(async () => {
        jest.advanceTimersByTime(10_000)
      })
      expect(
        await screen.findByTestId('strict-time-over-submission'),
      ).toHaveTextContent('server copy')
      expect(screen.getByText(/below you can see it/)).toBeInTheDocument()
      // Found: no more reloads.
      const calls = (projectsAPI.getTaskAnnotations as jest.Mock).mock.calls
        .length
      await act(async () => {
        jest.advanceTimersByTime(60_000)
      })
      expect(projectsAPI.getTaskAnnotations).toHaveBeenCalledTimes(calls)
    } finally {
      jest.useRealTimers()
    }
  })

  it('flushes the draft after a refusal that is not the timer', async () => {
    mountTimer()
    ;(projectsAPI.createAnnotation as jest.Mock).mockRejectedValue(
      httpError(403, { code: 'project_window_closed' }),
    )
    setupMocks({ currentProject: strictProject })
    await fire()
    await waitFor(() =>
      expect(screen.getByTestId('strict-time-over')).toBeInTheDocument(),
    )
    expect(projectsAPI.createAnnotation).toHaveBeenCalledTimes(1)
    expect(projectsAPI.saveDraft).toHaveBeenCalledTimes(1)
  })
})

describe('"Zeit abgelaufen" on a return', () => {
  it('shows the handed-in text of a completed session', async () => {
    mockApiGet.mockResolvedValue(
      status({
        session: { is_expired: true, completed_at: new Date().toISOString() },
      }),
    )
    ;(projectsAPI.getTaskAnnotations as jest.Mock).mockResolvedValue([
      { id: 'a', result: [{ from_name: 'l', value: 'my answer' }] },
    ])
    setupMocks({ currentProject: strictProject })
    render(<LabelingInterface projectId="proj-1" />)
    expect(
      await screen.findByTestId('strict-time-over-submission'),
    ).toHaveTextContent('my answer')
  })
})
