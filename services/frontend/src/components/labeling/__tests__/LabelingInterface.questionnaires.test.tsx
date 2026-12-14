/**
 * @jest-environment jsdom
 *
 * Questionnaires on the labeling page, and the rule that none of them ever
 * counts toward an exam's time limit:
 *
 * - before_task: after the instructions, INSTEAD of the task. Neither the
 *   task (editor, task text) nor the exam timer is mounted until it is
 *   answered or skipped. The timer starts when the TimerIntegration slot
 *   mounts (its POST /start-timer), so the slot's mount is the timer start
 *   and must come after the answer.
 * - after_submit: only after the submission went through (the submit closes
 *   the timer session server-side), with the countdown paused while open.
 *
 * Every step appends to `timeline`, which the tests compare in order.
 */

import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useRouter, useSearchParams } from 'next/navigation'
import { useEffect, useSyncExternalStore } from 'react'
import { flushSync } from 'react-dom'
import { LabelingInterface } from '../LabelingInterface'

const timeline: string[] = []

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

const BEFORE = {
  trigger: 'before_task',
  active: true,
  enabled: true,
  config: '<View><Likert name="BEFORE_Q" toName="BEFORE_Q"/></View>',
  required: true,
  frequency: 'once_per_project',
  version: 1,
  allowed_frequencies: ['once_per_project', 'once_per_task'],
  updated_at: null,
}
const AFTER = {
  ...BEFORE,
  trigger: 'after_submit',
  config: '<View><Rating name="AFTER_Q" toName="AFTER_Q"/></View>',
  frequency: 'once_per_submission',
}

let mockList: any[] = []
let mockDue: Record<string, boolean> = {}
const mockAnswer = jest.fn()
const mockSkip = jest.fn()
const mockStatus = jest.fn()
jest.mock('@/lib/api/questionnaires', () => ({
  questionnairesAPI: {
    list: jest.fn(() =>
      Promise.resolve({ questionnaires: mockList, can_edit: false }),
    ),
    status: (...args: any[]) => mockStatus(...args),
    answer: (...args: any[]) => mockAnswer(...args),
    skip: (...args: any[]) => mockSkip(...args),
  },
}))

// The annotation interface stub: the task's editor, or a questionnaire's
// form (told apart by the config), each with a submit button.
jest.mock('../DynamicAnnotationInterface', () => ({
  DynamicAnnotationInterface: function Mock({
    labelConfig,
    onSubmit,
    startTime,
  }: any) {
    const which = labelConfig.includes('BEFORE_Q')
      ? 'before-form'
      : labelConfig.includes('AFTER_Q')
        ? 'after-form'
        : 'dynamic-annotation-interface'
    return (
      <div
        data-testid={which}
        data-start-time={startTime != null ? String(startTime) : ''}
      >
        <button
          data-testid={`${which}-submit`}
          onClick={() =>
            onSubmit([
              {
                from_name: 'x',
                to_name: 'x',
                type: 'rating',
                value: 3,
              },
            ])
          }
        >
          submit
        </button>
      </div>
    )
  },
}))

// The extension's timer: mounting it is what starts the exam clock.
const mockSlots: Record<string, any> = {}
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: (name: string) => mockSlots[name] ?? null,
}))
function TimerSlot({ paused }: any) {
  useEffect(() => {
    timeline.push('timer-start')
  }, [])
  return <div data-testid="timer" data-paused={String(!!paused)} />
}

const mockActivityStart = jest.fn()
const mockActivityReset = jest.fn()
const mockActivityGetData = jest.fn(() => ({
  activeMs: 0,
  focusedMs: 0,
  tabSwitches: 0,
}))
jest.mock('@/hooks/useActivityTracker', () => ({
  useActivityTracker: () => ({
    start: mockActivityStart,
    reset: mockActivityReset,
    getData: mockActivityGetData,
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
jest.mock('date-fns', () => ({ formatDistanceToNow: () => '1 minute' }))
jest.mock('@/stores/projectStore', () => ({ useProjectStore: jest.fn() }))

import { useAuth } from '@/contexts/AuthContext'
import { questionnairesAPI } from '@/lib/api/questionnaires'

const mockApiGet = jest.fn()

const timedProject = {
  id: 'proj-1',
  title: 'Timed exam',
  label_config: '<View><TextArea name="answer" toName="answer"/></View>',
  annotation_time_limit_enabled: true,
  annotation_time_limit_seconds: 600,
  strict_timer_enabled: false,
  instructions: 'Read carefully.',
  show_instruction: true,
}

function setup(overrides: any = {}) {
  ;(useRouter as jest.Mock).mockReturnValue({ push: jest.fn() })
  ;(useSearchParams as jest.Mock).mockReturnValue({
    get: jest.fn().mockReturnValue(null),
  })
  ;(useAuth as jest.Mock).mockReturnValue({
    user: { id: 'user-1', name: 'Student' },
    apiClient: { get: mockApiGet },
  })
  const store = {
    currentProject: timedProject,
    currentTask: { id: 'task-1', project_id: 'proj-1', data: { text: 'TASK' } },
    currentTaskPosition: 1,
    currentTaskTotal: 2,
    loading: false,
    getNextTask: jest.fn().mockResolvedValue({ id: 'task-1' }),
    createAnnotation: jest.fn().mockResolvedValue(undefined),
    createAnnotationInternal: jest.fn(async () => {
      timeline.push('submission-final')
      return { id: 'ann-1' }
    }),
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
    ...overrides,
  }
  ;(useProjectStore as unknown as jest.Mock).mockReturnValue(store)
  return store
}

beforeEach(() => {
  jest.clearAllMocks()
  timeline.length = 0
  mockList = []
  mockDue = {}
  mockSlots.TimerIntegration = TimerSlot
  Storage.prototype.getItem = jest.fn().mockReturnValue(null)
  Storage.prototype.setItem = jest.fn()
  Storage.prototype.removeItem = jest.fn()
  mockApiGet.mockResolvedValue({
    server_time: new Date().toISOString(),
    session: null,
  })
  // Reset, not only clear: a once-queued failure must not leak into the
  // next test.
  ;(questionnairesAPI.list as jest.Mock)
    .mockReset()
    .mockImplementation(() =>
      Promise.resolve({ questionnaires: mockList, can_edit: false }),
    )
  mockStatus.mockReset()
  mockStatus.mockImplementation(async (_p: string, trigger: string) => {
    const q = mockList.find((x) => x.trigger === trigger)
    return mockDue[trigger] && q
      ? { due: true, questionnaire: q }
      : { due: false, questionnaire: null }
  })
  mockAnswer.mockImplementation(async (_p: string, trigger: string) => {
    timeline.push(`${trigger}-answered`)
    mockDue[trigger] = false
    return {}
  })
  mockSkip.mockImplementation(async (_p: string, trigger: string) => {
    timeline.push(`${trigger}-skipped`)
    mockDue[trigger] = false
    return {}
  })
})

describe('before-task questionnaire', () => {
  it('shows the instructions and the questionnaire, never the task or the timer, until answered', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('before-task-questionnaire')
    // The instructions come first, over the questionnaire.
    expect(screen.getByText('Read carefully.')).toBeInTheDocument()
    // Neither the task nor its timer exists yet: the clock has not started.
    expect(screen.queryByTestId('dynamic-annotation-interface')).toBeNull()
    expect(screen.queryByTestId('timer')).toBeNull()
    expect(timeline).toEqual([])
    expect(mockStatus).toHaveBeenCalledWith('proj-1', 'before_task', {
      task_id: 'task-1',
    })

    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })

    await screen.findByTestId('dynamic-annotation-interface')
    expect(screen.getByTestId('timer')).toBeInTheDocument()
    // The timer started only after the answer was stored.
    expect(timeline).toEqual(['before_task-answered', 'timer-start'])
    expect(mockAnswer).toHaveBeenCalledWith(
      'proj-1',
      'before_task',
      { task_id: 'task-1' },
      expect.any(Array),
      1,
    )
  })

  it('closes the instructions on Escape but not on a backdrop click, leaving the questionnaire', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('before-task-questionnaire')
    const instructions = screen.getByText('Read carefully.')
    const backdrop = instructions.closest('.fixed') as HTMLElement
    expect(backdrop).not.toBeNull()

    // A click on the backdrop leaves the instructions open.
    fireEvent.pointerDown(backdrop)
    fireEvent.mouseDown(backdrop)
    fireEvent.click(backdrop)
    expect(screen.getByText('Read carefully.')).toBeInTheDocument()

    fireEvent.keyDown(document.activeElement ?? document.body, {
      key: 'Escape',
    })

    await waitFor(() => {
      expect(screen.queryByText('Read carefully.')).toBeNull()
    })
    expect(screen.getByTestId('before-task-questionnaire')).toBeInTheDocument()
  })

  it('an optional one can be skipped; the timer starts after the skip', async () => {
    mockList = [{ ...BEFORE, required: false }]
    mockDue = { before_task: true }
    setup()

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')
    expect(screen.queryByTestId('timer')).toBeNull()

    await act(async () => {
      fireEvent.click(screen.getByTestId('questionnaire-skip'))
    })

    await screen.findByTestId('timer')
    expect(timeline).toEqual(['before_task-skipped', 'timer-start'])
  })

  it('a required one offers no skip', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    setup()
    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')
    expect(screen.queryByTestId('questionnaire-skip')).toBeNull()
  })

  it('in a strict exam the clock waits for the questionnaire and then the Start button', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    setup({
      currentProject: { ...timedProject, strict_timer_enabled: true },
    })

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')
    expect(screen.queryByTestId('klausur-pre-start')).toBeNull()

    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })
    await screen.findByTestId('klausur-pre-start')
    expect(screen.queryByTestId('timer')).toBeNull()

    fireEvent.click(screen.getByText('Start'))
    await screen.findByTestId('timer')
    expect(timeline).toEqual(['before_task-answered', 'timer-start'])
  })

  it('an Escape on the strict pre-start screen keeps the instructions for after Start', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    setup({
      currentProject: { ...timedProject, strict_timer_enabled: true },
    })

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')
    expect(screen.getByText('Read carefully.')).toBeInTheDocument()

    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })
    await screen.findByTestId('klausur-pre-start')
    expect(screen.queryByText('Read carefully.')).toBeNull()

    fireEvent.keyDown(document.body, { key: 'Escape' })

    fireEvent.click(screen.getByText('Start'))
    await screen.findByTestId('timer')
    expect(screen.getByText('Read carefully.')).toBeInTheDocument()
  })

  it('once answered (not due) the task and the timer come straight away', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: false }
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('dynamic-annotation-interface')
    expect(screen.queryByTestId('before-task-questionnaire')).toBeNull()
    expect(timeline).toEqual(['timer-start'])
  })

  it('a project without one never asks the server per task', async () => {
    mockList = []
    setup()
    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('dynamic-annotation-interface')
    expect(mockStatus).not.toHaveBeenCalled()
  })

  it('read-only access (attempted tier) never owes one', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    setup({ currentProject: { ...timedProject, access_tier: 'attempted' } })
    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('dynamic-annotation-interface')
    expect(screen.queryByTestId('before-task-questionnaire')).toBeNull()
  })
})

// The hard rule behind the before-task questionnaire: nobody sees the task
// or runs its timer before a required one is answered. A server that cannot
// be reached must therefore hold the task back, never let it through.
describe('before-task questionnaire fails closed', () => {
  const listFailure = () => Promise.reject(new Error('network down'))

  it('a single failed list load asks the server per task and the questionnaire still comes first', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    ;(questionnairesAPI.list as jest.Mock).mockImplementationOnce(listFailure)
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('before-task-questionnaire')
    expect(questionnairesAPI.list).toHaveBeenCalledTimes(1)
    expect(mockStatus).toHaveBeenCalledWith('proj-1', 'before_task', {
      task_id: 'task-1',
    })
    expect(screen.queryByTestId('dynamic-annotation-interface')).toBeNull()
    expect(screen.queryByTestId('timer')).toBeNull()
    expect(timeline).toEqual([])
  })

  it('a failed list load leaves the decision to the per-task check', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    ;(questionnairesAPI.list as jest.Mock).mockImplementation(listFailure)
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('before-task-questionnaire')
    expect(mockStatus).toHaveBeenCalledWith('proj-1', 'before_task', {
      task_id: 'task-1',
    })
    expect(screen.queryByTestId('dynamic-annotation-interface')).toBeNull()
    expect(screen.queryByTestId('timer')).toBeNull()

    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })
    await screen.findByTestId('timer')
    expect(timeline).toEqual(['before_task-answered', 'timer-start'])
  })

  it('when the list and the per-task check both fail it shows an error with retry, never the task or the timer', async () => {
    mockList = [BEFORE]
    mockDue = { before_task: true }
    ;(questionnairesAPI.list as jest.Mock).mockImplementationOnce(listFailure)
    mockStatus.mockRejectedValueOnce(new Error('network down'))
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('before-task-questionnaire-error')
    expect(
      screen.getByText('The questionnaire could not be checked'),
    ).toBeInTheDocument()
    expect(screen.queryByTestId('dynamic-annotation-interface')).toBeNull()
    expect(screen.queryByTestId('timer')).toBeNull()
    expect(timeline).toEqual([])

    // The server answers again: the retry shows the questionnaire.
    await act(async () => {
      fireEvent.click(screen.getByText('Try again'))
    })
    await screen.findByTestId('before-task-questionnaire')
    expect(screen.queryByTestId('timer')).toBeNull()
    expect(timeline).toEqual([])
  })

  it('a timer start refused because the questionnaire is owed shows the questionnaire', async () => {
    // The list said none was switched on (it was switched on afterwards),
    // so the task came straight away; the server refuses the timer start.
    mockList = []
    mockSlots.TimerIntegration = function RefusingTimer({
      onBeforeTaskQuestionnairePending,
    }: any) {
      useEffect(() => {
        timeline.push('timer-refused')
        mockList = [BEFORE]
        mockDue = { before_task: true }
        onBeforeTaskQuestionnairePending()
      }, [onBeforeTaskQuestionnairePending])
      return <div data-testid="timer" />
    }
    setup()

    render(<LabelingInterface projectId="proj-1" />)

    await screen.findByTestId('before-task-questionnaire')
    expect(timeline).toEqual(['timer-refused'])
    expect(screen.queryByTestId('dynamic-annotation-interface')).toBeNull()
    expect(screen.queryByTestId('timer')).toBeNull()
    expect(mockStatus).toHaveBeenCalledWith('proj-1', 'before_task', {
      task_id: 'task-1',
    })
  })
})

describe('after-submit questionnaire', () => {
  it('opens only after the submission is final, with the countdown paused', async () => {
    mockList = [AFTER]
    mockDue = { after_submit: true }
    const store = setup()

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('dynamic-annotation-interface')
    expect(screen.queryByTestId('after-form')).toBeNull()

    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })

    await screen.findByTestId('after-form')
    // The submission went through first (it closes the timer session
    // server-side), then the questionnaire asked about it.
    expect(timeline).toEqual(['timer-start', 'submission-final'])
    expect(mockStatus).toHaveBeenCalledWith('proj-1', 'after_submit', {
      annotation_id: 'ann-1',
      task_id: 'task-1',
    })
    expect(store.createAnnotationInternal).toHaveBeenCalledWith(
      'task-1',
      expect.anything(),
      true, // the page waits for the questionnaire before moving on
    )
    expect(screen.getByTestId('timer')).toHaveAttribute('data-paused', 'true')

    await act(async () => {
      fireEvent.click(screen.getByTestId('after-form-submit'))
    })
    await waitFor(() => expect(store.completeCurrentTask).toHaveBeenCalled())
    expect(timeline).toEqual([
      'timer-start',
      'submission-final',
      'after_submit-answered',
    ])
  })

  it('moves on without a questionnaire when none is due for the submission', async () => {
    mockList = [AFTER]
    mockDue = { after_submit: false }
    const store = setup()
    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('dynamic-annotation-interface')
    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })
    await waitFor(() => expect(store.completeCurrentTask).toHaveBeenCalled())
    expect(screen.queryByTestId('after-form')).toBeNull()
  })
})

describe('questionnaire time never counts toward task or exam time', () => {
  afterEach(() => {
    jest.restoreAllMocks()
  })

  it('excludes before-task questionnaire time from lead_time, editor startTime, and activityTracker', async () => {
    let now = 1_000_000
    jest.spyOn(Date, 'now').mockImplementation(() => now)
    mockList = [BEFORE, AFTER]
    mockDue = { before_task: true, after_submit: true }
    const store = setup()

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')

    // Spend 3 minutes answering the initial questionnaire: neither TimerSlot
    // nor task activity tracking has started yet.
    expect(mockActivityStart).not.toHaveBeenCalled()
    expect(screen.queryByTestId('timer')).toBeNull()
    now += 180_000

    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })

    const editor = await screen.findByTestId('dynamic-annotation-interface')
    expect(editor).toHaveAttribute('data-start-time', '1180000')
    expect(mockActivityStart).toHaveBeenCalledTimes(1)
    expect(timeline).toEqual(['before_task-answered', 'timer-start'])

    // Spend 45 seconds solving the task, then submit.
    now += 45_000
    mockActivityGetData.mockReturnValueOnce({
      activeMs: 45_000,
      focusedMs: 42_000,
      tabSwitches: 0,
    })
    mockActivityReset.mockClear()

    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })

    // Submission records only the 45s on the task, never the 180s before-task
    // questionnaire; activityTracker stops before the after-submit modal.
    await screen.findByTestId('after-form')
    expect(store.createAnnotationInternal).toHaveBeenCalledWith(
      'task-1',
      expect.objectContaining({
        lead_time: 45,
        active_duration_ms: 45_000,
        focused_duration_ms: 42_000,
      }),
      true,
    )
    expect(mockActivityReset).toHaveBeenCalledTimes(1)

    // Spend another 2 minutes on the post-annotation questionnaire: the stored
    // submission payload is already final and cannot grow.
    now += 120_000
    await act(async () => {
      fireEvent.click(screen.getByTestId('after-form-submit'))
    })
    await waitFor(() => expect(store.completeCurrentTask).toHaveBeenCalled())
    expect(store.createAnnotationInternal).toHaveBeenCalledTimes(1)
  })

  it('an advancing submit leaves the next task timing running, so its own submit reports its own activity', async () => {
    let now = 4_000_000
    jest.spyOn(Date, 'now').mockImplementation(() => now)
    mockList = []
    const calls: string[] = []
    mockActivityStart.mockImplementation(() => calls.push('start'))
    mockActivityReset.mockImplementation(() => calls.push('reset'))
    mockActivityGetData.mockImplementation(() => {
      calls.push('getData')
      return calls.lastIndexOf('start') > calls.lastIndexOf('reset')
        ? { activeMs: 30_000, focusedMs: 28_000, tabSwitches: 0 }
        : { activeMs: 0, focusedMs: 0, tabSwitches: 0 }
    })

    // A subscribable store like zustand's: the advance inside the submit
    // re-renders the page with the next task before the submit resolves.
    const listeners = new Set<() => void>()
    const task2 = { id: 'task-2', project_id: 'proj-1', data: { text: 'T2' } }
    let state: any = setup({
      createAnnotationInternal: jest.fn(async (taskId: string) => {
        await Promise.resolve()
        if (taskId === 'task-1') {
          flushSync(() => {
            state = { ...state, currentTask: task2, currentTaskPosition: 2 }
            listeners.forEach((l) => l())
          })
        }
        return { id: `ann-${taskId}` }
      }),
    })
    const createAnnotationInternal = state.createAnnotationInternal
    ;(useProjectStore as unknown as jest.Mock).mockImplementation(() =>
      useSyncExternalStore(
        (l) => {
          listeners.add(l)
          return () => listeners.delete(l)
        },
        () => state,
      ),
    )

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('dynamic-annotation-interface')

    now += 20_000
    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })
    expect(createAnnotationInternal).toHaveBeenNthCalledWith(
      1,
      'task-1',
      expect.anything(),
      false,
    )
    await waitFor(() =>
      expect(screen.getByTestId('dynamic-annotation-interface')).toHaveAttribute(
        'data-start-time',
        '4020000',
      ),
    )

    // 30 seconds on the second task, then submit it.
    now += 30_000
    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })

    expect(createAnnotationInternal).toHaveBeenNthCalledWith(
      2,
      'task-2',
      expect.objectContaining({
        lead_time: 30,
        active_duration_ms: 30_000,
        focused_duration_ms: 28_000,
      }),
      false,
    )
  })

  it('in a strict exam excludes both before-task questionnaire time and pre-start wait time', async () => {
    let now = 2_000_000
    jest.spyOn(Date, 'now').mockImplementation(() => now)
    mockList = [BEFORE]
    mockDue = { before_task: true }
    const store = setup({
      currentProject: { ...timedProject, strict_timer_enabled: true },
    })

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')
    expect(mockActivityStart).not.toHaveBeenCalled()

    // 2 minutes on the initial questionnaire.
    now += 120_000
    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })

    // Strict pre-start screen: still untimed.
    await screen.findByTestId('klausur-pre-start')
    expect(mockActivityStart).not.toHaveBeenCalled()
    expect(screen.queryByTestId('timer')).toBeNull()

    // 30 seconds before clicking Start.
    now += 30_000
    fireEvent.click(screen.getByText('Start'))

    const editor = await screen.findByTestId('dynamic-annotation-interface')
    expect(editor).toHaveAttribute('data-start-time', '2150000')
    expect(mockActivityStart).toHaveBeenCalledTimes(1)

    // 60 seconds solving the exam.
    now += 60_000
    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })

    expect(store.createAnnotationInternal).toHaveBeenCalledWith(
      'task-1',
      expect.objectContaining({ lead_time: 60 }),
      false,
    )
  })

  it('restarts task timing cleanly if the server refuses timer start with before_task_questionnaire_pending', async () => {
    let now = 3_000_000
    jest.spyOn(Date, 'now').mockImplementation(() => now)
    mockList = []
    let refused = false
    mockSlots.TimerIntegration = function RefusingOnceTimer({
      onBeforeTaskQuestionnairePending,
    }: any) {
      useEffect(() => {
        if (!refused) {
          refused = true
          mockList = [BEFORE]
          mockDue = { before_task: true }
          onBeforeTaskQuestionnairePending()
          return
        }
        timeline.push('timer-start')
      }, [onBeforeTaskQuestionnairePending])
      return <div data-testid="timer" />
    }
    const store = setup()

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('before-task-questionnaire')

    // Spend 90 seconds answering the newly required questionnaire.
    now += 90_000
    mockActivityStart.mockClear()

    await act(async () => {
      fireEvent.click(screen.getByTestId('before-form-submit'))
    })

    const editor = await screen.findByTestId('dynamic-annotation-interface')
    expect(editor).toHaveAttribute('data-start-time', '3090000')
    expect(mockActivityStart).toHaveBeenCalledTimes(1)

    // Solve for 25 seconds.
    now += 25_000
    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })

    expect(store.createAnnotationInternal).toHaveBeenCalledWith(
      'task-1',
      expect.objectContaining({ lead_time: 25 }),
      false,
    )
  })

  it('ignores a late non-strict timer tick while the after-submit questionnaire is open', async () => {
    let triggerAutoSubmit: ((r: any[]) => Promise<void>) | null = null
    mockSlots.TimerIntegration = function CapturingTimer({
      paused,
      onAutoSubmit,
    }: any) {
      triggerAutoSubmit = onAutoSubmit
      return <div data-testid="timer" data-paused={String(!!paused)} />
    }
    mockList = [AFTER]
    mockDue = { after_submit: true }
    setup()

    render(<LabelingInterface projectId="proj-1" />)
    await screen.findByTestId('dynamic-annotation-interface')

    await act(async () => {
      fireEvent.click(screen.getByTestId('dynamic-annotation-interface-submit'))
    })
    await screen.findByTestId('after-form')
    expect(screen.getByTestId('timer')).toHaveAttribute('data-paused', 'true')

    await act(async () => {
      await triggerAutoSubmit?.([])
    })
    expect(screen.queryByTestId('timer-overtime-hint')).toBeNull()
  })
})
