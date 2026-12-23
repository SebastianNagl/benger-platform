/**
 * LabelingInterface component - Label Studio aligned single-task annotation
 *
 * This component provides a keyboard-driven interface for annotating individual
 * tasks, following Label Studio patterns while integrating BenGER's LLM features.
 */

import { ServerDraftSyncWarning } from '@/components/labeling/ServerDraftSyncWarning'
import { LegalMarkdownProvider } from '@/components/labeling/annotations/LegalMarkdownContext'
import { ExamNotReadyNotice } from '@/components/projects/ExamNotReadyNotice'
import { ProjectLockedCard } from '@/components/projects/ProjectLockedCard'
import {
  BeforeTaskQuestionnaireError,
  BeforeTaskQuestionnaireScreen,
  useBeforeTaskQuestionnaire,
} from '@/components/questionnaires/BeforeTaskQuestionnaire'
import { QuestionnairePrompt } from '@/components/questionnaires/QuestionnairePrompt'
import { Alert } from '@/components/shared/Alert'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { Separator } from '@/components/shared/Separator'
import { Textarea } from '@/components/shared/Textarea'
import { useToast } from '@/components/shared/Toast'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useActivityTracker } from '@/hooks/useActivityTracker'
import { CloseOnEscape } from '@/hooks/useEscapeKey'
import { useExternalPasteGuard } from '@/hooks/useExternalPasteGuard'
import { useModernExamLayout } from '@/hooks/useModernExamLayout'
import { useServerDraftSync } from '@/hooks/useServerDraftSync'
import { apiErrorCode } from '@/lib/api/errorCode'
import { isMaximumAnnotationsError } from '@/lib/api/errors'
import { projectsAPI } from '@/lib/api/projects'
import {
  questionnairesAPI,
  type ProjectQuestionnaire,
} from '@/lib/api/questionnaires'
import { apiErrorStatus, withTransientRetry } from '@/lib/api/transientRetry'
import { useSlot } from '@/lib/extensions/slots'
import { dateFnsLocale, intlTag } from '@/lib/i18n/locales'
import type { ExamToolsVariant } from '@/lib/labelConfig/examLayout'
import { logger } from '@/lib/utils/logger'
import { selectVariant } from '@/lib/utils/variantHash'
import { useProjectStore } from '@/stores/projectStore'
import { AnnotationResult } from '@/types/labelStudio'
import { getEffectiveProjectRole } from '@/utils/permissions'
import { computeWindowState } from '@/utils/projectWindow'
import {
  ArrowLeftIcon,
  BookOpenIcon,
  CheckIcon,
  ClockIcon,
  ExclamationTriangleIcon,
  SparklesIcon,
} from '@heroicons/react/24/outline'
import { formatDistanceToNow } from 'date-fns'
import { useRouter, useSearchParams } from 'next/navigation'
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { DynamicAnnotationInterface } from './DynamicAnnotationInterface'
import { buildSubmissionPayload } from './submissionPayload'

interface LabelingInterfaceProps {
  projectId: string
}

// The time-over screen looks for the server's auto-submit every 10 s for a
// minute (it lands at time limit + 30 s).
const TIME_OVER_RELOAD_INTERVAL_MS = 10_000
const TIME_OVER_RELOADS = 6
// A clock ahead of the server's asks before the close: read again every 3 s,
// up to 5 times, while the server's time is still before the closing time.
const CLOSE_STATUS_REREAD_MS = 3_000
const CLOSE_STATUS_REREADS = 5
// setTimeout fires at once for a longer delay.
const MAX_TIMEOUT_MS = 2 ** 31 - 1

export function LabelingInterface({ projectId }: LabelingInterfaceProps) {
  const router = useRouter()
  const searchParams = useSearchParams()
  const { t, locale } = useI18n()
  const { addToast } = useToast()
  const { user, apiClient } = useAuth()
  const TimerSlot = useSlot('TimerIntegration')
  const ImmediateEvalSlot = useSlot('ImmediateEvaluation')
  // Restorable draft checkpoints are an extended feature (exams). The periodic
  // snapshot save + the restore dropdown both live in the extended
  // DraftCheckpointPanel slot; null in the community edition, so the community
  // labeling page carries no checkpoint save/restore logic.
  const CheckpointPanel = useSlot('DraftCheckpointPanel')
  // Exam tools (calculator, calendar, law texts, ...) are an extended
  // feature; null in the community edition.
  const ExamToolDock = useSlot('ExamToolDock')
  // Wraps the labeling interface so the exam answer inputs (Angabe /
  // Notizen / Gliederung / Loesung) see a real LegalMarkdownContext (heading
  // sync, modal navigation); without one, each input's effect would close
  // its modal on the render that opens it. An overlay that ships its own
  // inputs fills the slot with its provider; otherwise the platform's.
  const OverlayLegalMarkdownProvider = useSlot('LegalMarkdownProvider')
  const AnnotationContextWrapper =
    OverlayLegalMarkdownProvider ?? LegalMarkdownProvider
  const {
    currentProject,
    currentTask,
    currentTaskPosition,
    currentTaskTotal,
    loading,
    getNextTask,
    createAnnotationInternal,
    leaveFullTask,
    skipTask,
    fetchProject,
    fetchProjectTasks,
    taskCycle,
    currentTaskIndex,
    setTaskByIndex,
    advanceToNextTask,
    completeCurrentTask,
    labelConfigVersion,
    allTasksCompleted,
    resetAnnotationCompletion,
    examNotReadyProjectId,
    nextTaskUserCompleted,
    lockedProject,
  } = useProjectStore()
  // Modern exam layout (extended, per-user preference): widens the content
  // column and opts the interface into the ModernExamLayout slot. Inactive
  // (community, classic preference, non-exam config) -> unchanged classic page.
  // A state-specific interface (prefs mode 'state') additionally replaces
  // this page's header: timer, back and checkpoints move into its own bar.
  const { active: modernExamLayoutActive, state: stateExamLayoutActive } =
    useModernExamLayout(currentProject?.label_config)

  const [annotations, setAnnotations] = useState<AnnotationResult[]>([])
  const [loadedAnnotations, setLoadedAnnotations] = useState<
    AnnotationResult[]
  >([])
  // Bumped when a checkpoint is restored, to force a clean remount of the
  // annotation editor so the restored snapshot wins over current in-editor state.
  const [restoreKey, setRestoreKey] = useState(0)
  const [startTime, setStartTime] = useState<number>(() => Date.now())
  const taskStartTimeRef = useRef<number>(startTime)
  const timingStartedForRef = useRef<string | null>(null)
  const [initializationError, setInitializationError] = useState<string | null>(
    null,
  )
  // The project whose first load has answered (a task, or none left). Until
  // then a missing task means "not there yet", not "all tasks completed":
  // the store's loading flag drops between the steps of that load, and the
  // completion screen flashed up in those gaps before the task arrived.
  const [initializedFor, setInitializedFor] = useState<string | null>(null)
  const [showSkipModal, setShowSkipModal] = useState(false)
  const [skipComment, setSkipComment] = useState('')

  const hasSubmittedRef = useRef(false)

  // The server refused the submission because the task already holds its
  // maximum number of answers: say so (the answer was not saved) and leave
  // the task, so it no longer looks open.
  const refuseFullTask = async () => {
    hasSubmittedRef.current = false
    addToast(t('labeling.annotationCreator.taskFull'), 'error', 10000)
    await leaveFullTask()
  }

  // Instructions modal state
  const [showInstructionsModal, setShowInstructionsModal] = useState(false)
  const [dontShowAgain, setDontShowAgain] = useState(false)
  const [manualInstructionsOpen, setManualInstructionsOpen] = useState(false)
  const INSTRUCTIONS_DISMISSED_KEY = `benger-instructions-dismissed-${projectId}`

  // Conditional instruction variant (determined by hash of userId + taskId)
  const [selectedVariantId, setSelectedVariantId] = useState<string | null>(
    null,
  )

  // Strict-timer state machine. The timer endpoints live in extended; in
  // community edition the GET 404s and we stay in 'annotating' (the early
  // returns below are gated on isStrictMode anyway, which requires both
  // strict_timer_enabled and annotation_time_limit_enabled — both extended).
  type StrictTimerPhase =
    | 'loading'
    | 'pre_start'
    | 'annotating'
    | 'time_over'
    // The timer status could not be read (5xx / network after the
    // retries) in a strict-timer project: never start the timer blind,
    // show a retry instead.
    | 'status_error'
  // Start in 'loading' so TimerSlot doesn't briefly mount and fire a
  // premature POST /start-timer before the init useEffect can route the
  // user to pre_start. The init effect always resolves this to one of
  // pre_start | annotating | time_over | status_error ('annotating' in the
  // community edition and, without a strict timer, when the status cannot
  // be read).
  const [strictTimerPhase, setStrictTimerPhase] =
    useState<StrictTimerPhase>('loading')
  // Bumped to read the timer status again (the retry button, and leaving
  // the time-over screen).
  const [timerStatusRequest, setTimerStatusRequest] = useState(0)
  // The timer status says this user's session still runs after the task's
  // access window closed (late_submission_open, extended): the editor,
  // drafts and the manual submit stay on and the hand-in is marked late.
  const [lateSubmissionOpen, setLateSubmissionOpen] = useState(false)
  // When that status was read (ms). A status read before the closing time
  // says nothing about after it: it is read again at the closing time, and
  // until that answer the open editor stays writable.
  const [lateStatusReadAt, setLateStatusReadAt] = useState<number | null>(null)
  // Bumped to load the user's latest submission again (the time-over
  // screen shows what was handed in).
  const [annotationsReload, setAnnotationsReload] = useState(0)
  // Non-strict overtime: set once a non-strict countdown crosses 0. Purely
  // informational — the editor stays open and submission stays manual (an
  // auto-submitted snapshot would fire a KI-Votum grading on a half-finished
  // draft). Strict mode never sets this; it has the 'time_over' phase instead.
  const [nonStrictOvertime, setNonStrictOvertime] = useState(false)
  // True when the most recent submit was a strict-timer auto-submit. Read by
  // the ImmediateEvalSlot's onClose to decide whether closing the eval modal
  // should advance to the next task (auto-submit case) or just clear the
  // modal (manual-submit case, where the user may want to keep editing).
  const autoSubmittedRef = useRef(false)
  // Attempted tier: the user keeps read access to their own submission after
  // the window closed / the project was archived / the membership ended. The
  // backend scopes the task list to their annotated tasks and 403s every
  // write, so the interface is view-only: no timer, no drafts, no submit.
  const attemptedReadOnly = currentProject?.access_tier === 'attempted'
  // Per-task schedule: a task of this project carries the window and the
  // time limit that govern it (its own or the project's,
  // project_window.task_schedule_payload). Before a task is loaded, and for
  // payloads without them, the project's own values apply.
  const scheduledTask =
    currentTask != null &&
    currentTask.window_state !== undefined &&
    String(currentTask.project_id) === String(projectId)
      ? currentTask
      : null
  const timeLimitSeconds: number | null = scheduledTask
    ? (scheduledTask.effective_time_limit_seconds ?? null)
    : currentProject?.annotation_time_limit_enabled
      ? // The backend's fallback for a limit without a number
        // (project_window.FALLBACK_TIME_LIMIT_SECONDS).
        currentProject.annotation_time_limit_seconds || 300
      : null
  const hasTimeLimit = timeLimitSeconds != null
  const isStrictMode =
    !attemptedReadOnly &&
    !!(currentProject?.strict_timer_enabled && hasTimeLimit)
  // Reset phase synchronously during render when the task changes — otherwise
  // the previous task's 'annotating' phase carries through the render that
  // bumps currentTask.id, TimerSlot stays mounted, and its own useEffect
  // fires POST /start-timer for the NEW task before the init effect below
  // can route to pre_start. setState-during-render is the React-blessed way
  // to derive state from props without a render lag.
  const lastSeenTaskIdRef = useRef<string | null>(null)
  if (currentTask?.id && currentTask.id !== lastSeenTaskIdRef.current) {
    lastSeenTaskIdRef.current = currentTask.id
    if (strictTimerPhase !== 'loading') {
      setStrictTimerPhase('loading')
    }
    if (nonStrictOvertime) {
      setNonStrictOvertime(false)
    }
    if (lateSubmissionOpen) {
      setLateSubmissionOpen(false)
    }
    if (lateStatusReadAt !== null) {
      setLateStatusReadAt(null)
    }
  }

  // The task whose submission loadedAnnotations holds: a failed reload of
  // the same task keeps it on screen.
  const loadedAnnotationsTaskRef = useRef<string | null>(null)

  // Load existing annotations when task changes
  useEffect(() => {
    const loadExistingAnnotations = async () => {
      if (!currentTask?.id) {
        setLoadedAnnotations([])
        return
      }

      try {
        // The labeling interface only ever reads the current user's latest
        // annotation. Pass `latestOnly` so the backend deduplicates server-side
        // instead of returning every revision/annotator for a task — that
        // could be 50+ rows on collaborative projects, loaded every 2-3 s as
        // the annotator moves between tasks.
        const existingAnnotations = await projectsAPI.getTaskAnnotations(
          currentTask.id.toString(),
          false,
          undefined,
          true,
        )

        if (existingAnnotations && existingAnnotations.length > 0) {
          // Get the most recent annotation's results
          const latestAnnotation = existingAnnotations[0]
          if (
            latestAnnotation.result &&
            Array.isArray(latestAnnotation.result)
          ) {
            setLoadedAnnotations(latestAnnotation.result)
            logger.debug(
              'Loaded existing annotations for task:',
              currentTask.id,
              latestAnnotation.result,
            )
          } else {
            setLoadedAnnotations([])
          }
        } else {
          setLoadedAnnotations([])
        }
        loadedAnnotationsTaskRef.current = currentTask.id
      } catch (error) {
        logger.warn('Failed to load existing annotations:', error)
        if (loadedAnnotationsTaskRef.current !== currentTask.id) {
          setLoadedAnnotations([])
        }
      }
    }

    loadExistingAnnotations()
  }, [currentTask?.id, annotationsReload])

  // Strict-timer phase init: runs on every task change. Decides whether to
  // show pre_start (block on a Start button), time_over (just auto-submitted),
  // or annotating (normal flow). Mirrors BenGer_old/services/frontend/src/
  // components/labeling/LabelingInterface.tsx:268-345.
  useEffect(() => {
    if (!currentProject || !currentTask) return

    if (!hasTimeLimit || attemptedReadOnly) {
      setStrictTimerPhase('annotating')
      return
    }

    let cancelled = false

    const initPhase = async () => {
      setStrictTimerPhase('loading')
      setNonStrictOvertime(false)
      setLateSubmissionOpen(false)
      setLateStatusReadAt(null)
      let status: {
        session: any | null
        server_time: string
        late_submission_open?: boolean
      }
      try {
        // A restarting API or a dropped connection is retried (1, 2, 4 s)
        // before anything is decided.
        status = (await withTransientRetry(
          () =>
            apiClient.get(
              `/projects/${currentProject.id}/tasks/${currentTask.id}/timer-status`,
            ),
          { shouldStop: () => cancelled },
        )) as typeof status
      } catch (err) {
        if (cancelled) return
        // 404 = no timer endpoints (community edition, or the package is
        // off for this project): the plain flow without a server timer.
        if (apiErrorStatus(err) === 404) {
          setStrictTimerPhase('annotating')
          return
        }
        // Anything else: a strict timer must not start without knowing the
        // session (it may already have run out), so the student gets a
        // retry. Without a strict timer they annotate as before.
        logger.warn('Timer status unavailable:', err)
        setStrictTimerPhase(isStrictMode ? 'status_error' : 'annotating')
        return
      }
      if (cancelled) return
      setLateSubmissionOpen(status?.late_submission_open === true)
      setLateStatusReadAt(Date.now())
      if (status?.session) {
        if (status.session.completed_at) {
          // already submitted (auto or manual). In strict mode, the user
          // shouldn't be back here — but if they navigate manually, show
          // time_over rather than letting them re-annotate.
          setStrictTimerPhase(isStrictMode ? 'time_over' : 'annotating')
        } else if (status.session.is_expired) {
          // zombie: never auto-submitted (e.g. server-side Celery missed it).
          // Strict mode: send them back to pre_start; the next start_timer
          // call will replace the zombie session.
          setStrictTimerPhase(isStrictMode ? 'pre_start' : 'annotating')
        } else {
          setStrictTimerPhase('annotating')
        }
      } else {
        // No session yet. In strict mode, gate on the Start button so
        // reading the instructions doesn't burn timer seconds.
        setStrictTimerPhase(isStrictMode ? 'pre_start' : 'annotating')
      }
    }

    initPhase()

    return () => {
      cancelled = true
    }
  }, [
    currentTask?.id,
    currentProject?.id,
    hasTimeLimit,
    attemptedReadOnly,
    isStrictMode,
    apiClient,
    timerStatusRequest,
  ])

  // The time-over screen shows what was handed in: load the user's latest
  // submission again (the server's auto-submit may have handed in first).
  useEffect(() => {
    if (strictTimerPhase === 'time_over') setAnnotationsReload((n) => n + 1)
  }, [strictTimerPhase])

  // Nothing handed in yet: the server's auto-submit (time limit + 30 s)
  // may still land, so the time-over screen looks again for a minute.
  const timeOverHandedIn = loadedAnnotations.length > 0
  useEffect(() => {
    if (strictTimerPhase !== 'time_over' || timeOverHandedIn) return
    let reloads = 0
    const interval = setInterval(() => {
      reloads += 1
      setAnnotationsReload((n) => n + 1)
      if (reloads >= TIME_OVER_RELOADS) clearInterval(interval)
    }, TIME_OVER_RELOAD_INTERVAL_MS)
    return () => clearInterval(interval)
  }, [strictTimerPhase, timeOverHandedIn])

  // Activity tracker for enhanced timing (Issue #1208)
  const activityTracker = useActivityTracker()

  // Strict-mode pre_start "Start" handler. Just flips the phase; the
  // TimerSlot's own POST /start-timer fires when it mounts, which is
  // gated below on strictTimerPhase === 'annotating'.
  const handleStrictTimerStart = useCallback(() => {
    if (currentTask?.id) {
      const now = Date.now()
      timingStartedForRef.current = String(currentTask.id)
      taskStartTimeRef.current = now
      setStartTime(now)
      activityTracker.start()
    }
    setStrictTimerPhase('annotating')
  }, [activityTracker, currentTask?.id])

  // The project's switched-on questionnaires (shared questionnaire model):
  // undefined while they load. Loaded alongside the project, so a project
  // without questionnaires adds no wait. If the load fails, `failed` makes
  // the before-task check ask the server per task instead of treating the
  // project as having none (fail closed).
  const [projectQuestionnaires, setProjectQuestionnaires] = useState<
    | {
        projectId: string
        byTrigger: Record<string, ProjectQuestionnaire>
        failed: boolean
      }
    | undefined
  >(undefined)
  useEffect(() => {
    let cancelled = false
    questionnairesAPI
      .list(projectId)
      .then((r) => {
        if (cancelled) return
        const byTrigger: Record<string, ProjectQuestionnaire> = {}
        for (const q of r.questionnaires || []) {
          if (q.active) byTrigger[q.trigger] = q
        }
        setProjectQuestionnaires({ projectId, byTrigger, failed: false })
      })
      .catch(() => {
        if (cancelled) return
        setProjectQuestionnaires({ projectId, byTrigger: {}, failed: true })
      })
    return () => {
      cancelled = true
    }
  }, [projectId])
  const questionnairesCurrent =
    projectQuestionnaires?.projectId === projectId
      ? projectQuestionnaires
      : undefined
  const questionnairesLoaded = questionnairesCurrent?.byTrigger

  // After-submit questionnaire: asked once the submission is final (the
  // submit closes the exam timer session first), so it never counts toward
  // the time limit.
  const [showQuestionnaireModal, setShowQuestionnaireModal] = useState(false)
  const [questionnaireAnnotationId, setQuestionnaireAnnotationId] = useState<
    string | null
  >(null)
  // Last submitted annotation ID (for immediate evaluation slot)
  const [lastSubmittedAnnotationId, setLastSubmittedAnnotationId] = useState<
    string | null
  >(null)
  const isQuestionnaireEnabled = !!questionnairesLoaded?.after_submit

  // localStorage keys for saving current task state (persists through page reload)
  const TASK_POSITION_KEY = `benger_task_position_${projectId}_${user?.id ?? 'anon'}`
  const TASK_ID_KEY = `benger_task_id_${projectId}_${user?.id ?? 'anon'}`

  // Load project and task data when projectId changes
  useEffect(() => {
    const initializeAnnotationInterface = async () => {
      try {
        // Clear any stale state first
        setAnnotations([])
        setInitializationError(null)
        resetAnnotationCompletion() // Reset completion flag from previous sessions

        // Always load fresh data for the new project
        logger.debug(
          `Initializing annotation interface for project ${projectId}`,
        )
        const fetched = await fetchProject(projectId)
        if (
          fetched === null &&
          useProjectStore.getState().lockedProject?.id === projectId
        )
          return
        const loadedProject = fetched ?? currentProject

        // Check for task parameter in URL (e.g., ?task=2)
        const taskParam = searchParams?.get('task')

        // Also check localStorage for saved task ID and position (persists through page reload)
        const savedTaskId =
          typeof window !== 'undefined'
            ? localStorage.getItem(TASK_ID_KEY)
            : null

        // Attempted tier: the task list already is the user's own annotated
        // tasks and /next hands out no work, so open that list directly
        // (the saved task if it is in there, else the first) instead of
        // excluding completed tasks and falling through to /next.
        if (loadedProject?.access_tier === 'attempted') {
          const tasks = await fetchProjectTasks(projectId, false)
          const savedIndex = savedTaskId
            ? tasks.findIndex((t) => t.id === savedTaskId)
            : -1
          if (tasks.length > 0) {
            setTaskByIndex(savedIndex >= 0 ? savedIndex : 0)
            return
          }
          setInitializationError(t('annotation.errors.noTasksAvailable'))
          return
        }
        const savedTaskPosition =
          typeof window !== 'undefined'
            ? localStorage.getItem(TASK_POSITION_KEY)
            : null

        // URL parameter takes priority, then localStorage
        const targetTaskNumber = taskParam
          ? parseInt(taskParam, 10)
          : savedTaskPosition
            ? parseInt(savedTaskPosition, 10)
            : null

        if (taskParam || savedTaskId || targetTaskNumber) {
          try {
            // Load tasks and navigate to specific task
            // When restoring from localStorage (not URL param), exclude completed tasks
            const useExcludeFilter = !taskParam
            const tasks = await fetchProjectTasks(projectId, useExcludeFilter)
            if (tasks && tasks.length > 0) {
              let taskIndex = -1

              if (taskParam && targetTaskNumber) {
                // URL param: use position directly (1-based)
                taskIndex = targetTaskNumber - 1
              } else if (savedTaskId) {
                // localStorage: find by task ID (stable across filtered list changes)
                taskIndex = tasks.findIndex((t) => t.id === savedTaskId)
                if (taskIndex === -1 && targetTaskNumber) {
                  // Task ID not found (already completed/excluded), fall back to position
                  taskIndex = targetTaskNumber - 1
                }
              } else if (targetTaskNumber) {
                // Fall back to position
                taskIndex = targetTaskNumber - 1
              }

              if (taskIndex >= 0 && taskIndex < tasks.length) {
                logger.debug(
                  `Navigating to task at index ${taskIndex}${savedTaskId && !taskParam ? ` (by ID ${savedTaskId.substring(0, 8)})` : ''}`,
                )
                setTaskByIndex(taskIndex)
                if (taskParam) {
                  addToast(
                    t('annotation.taskLoadedFromUrl', {
                      taskNumber: targetTaskNumber,
                    }),
                    'success',
                  )
                }
                return
              } else if (taskParam) {
                addToast(
                  t('annotation.taskNotFound', {
                    taskNumber: targetTaskNumber,
                    maxTasks: tasks.length,
                  }),
                  'error',
                )
                localStorage.removeItem(TASK_POSITION_KEY)
                localStorage.removeItem(TASK_ID_KEY)
              }
              // If saved ID/position not found, fall through to getNextTask
            }
          } catch (error) {
            console.error('Failed to load specific task:', error)
            if (taskParam) {
              addToast(t('annotation.errors.failedToLoadTask'), 'error')
            }
          }
        }

        // Fallback to normal task loading
        logger.debug('Loading next available task...')
        const task = await getNextTask(projectId)

        // Handle case where no tasks are available
        if (!task) {
          // Clear stale saved task so re-entry doesn't loop back
          localStorage.removeItem(TASK_ID_KEY)
          localStorage.removeItem(TASK_POSITION_KEY)
          // A project with tasks but none left for this user: the view below
          // says they are done, or that none is available to them if they
          // annotated nothing. A failed /next
          // or a project without any task is an error here.
          if (useProjectStore.getState().error || !loadedProject?.task_count) {
            setInitializationError(t('annotation.errors.noTasksAvailable'))
          }
          return
        }
      } catch (error) {
        console.error('Annotation interface initialization failed:', error)
        const errorMessage =
          error instanceof Error
            ? error.message
            : t('annotation.errors.initFailed')

        setInitializationError(errorMessage)
        addToast(errorMessage, 'error')
      }
    }

    initializeAnnotationInterface().finally(() => setInitializedFor(projectId))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, searchParams]) // Include searchParams to react to URL changes

  // Reset state when task changes
  useEffect(() => {
    setAnnotations([])
    setShowInstructionsModal(false) // Force reset so instructions useEffect can re-trigger
    hasSubmittedRef.current = false
  }, [currentTask?.id])

  // Save task position and ID to localStorage whenever task changes (Issue #1110 - page reload persistence)
  useEffect(() => {
    if (currentTaskPosition && currentTaskPosition > 0) {
      try {
        localStorage.setItem(TASK_POSITION_KEY, currentTaskPosition.toString())
      } catch {
        // Ignore localStorage errors
      }
    }
    if (currentTask?.id) {
      try {
        localStorage.setItem(TASK_ID_KEY, currentTask.id)
      } catch {
        // Ignore localStorage errors
      }
    }
  }, [currentTaskPosition, currentTask?.id, TASK_POSITION_KEY, TASK_ID_KEY])

  // Timed access window (owner/admins exempt): a gated member sees "not open
  // yet" before it opens (task reads are 403'd server-side) and a read-only view
  // after it closes. The backend is authoritative; this mirrors it for UX.
  const _winRole = currentProject
    ? getEffectiveProjectRole(
        user as any,
        currentProject as any,
        (user as any)?.role,
      )
    : null
  const _isWindowEditor =
    !!(user as any)?.is_superadmin ||
    _winRole === 'ORG_ADMIN' ||
    _winRole === 'CONTRIBUTOR'
  // The window that governs the current task (its own or the project's);
  // before a task is loaded, the project's.
  const _winStart = scheduledTask
    ? scheduledTask.effective_window_start_at
    : (currentProject as any)?.window_start_at
  const _winEnd = scheduledTask
    ? scheduledTask.effective_window_end_at
    : (currentProject as any)?.window_end_at
  const _winState = computeWindowState(_winStart, _winEnd)
  const windowUpcoming = !_isWindowEditor && _winState === 'upcoming'
  const windowClosed = !_isWindowEditor && _winState === 'closed'
  // A session that still runs after the closing time keeps the task
  // writable: the hand-in is accepted and marked late (the server decides,
  // allows_late_submission; this mirrors it).
  const _winEndMs = _winEnd ? new Date(_winEnd).getTime() : NaN
  const lateStatusPending =
    windowClosed &&
    strictTimerPhase === 'annotating' &&
    lateStatusReadAt !== null &&
    lateStatusReadAt <= _winEndMs
  const lateSubmission = windowClosed && lateSubmissionOpen
  const windowReadOnly =
    windowClosed && !lateSubmissionOpen && !lateStatusPending
  // View-only rendering: closed window or attempted tier. Both hide submit /
  // skip and stop every draft write (local and server).
  const readOnlyView = windowReadOnly || attemptedReadOnly

  // The closing time passes while the student annotates: read the timer
  // status again (late_submission_open) without leaving the editor.
  useEffect(() => {
    if (
      !currentProject ||
      !currentTask ||
      _isWindowEditor ||
      strictTimerPhase !== 'annotating' ||
      lateStatusReadAt === null ||
      !(lateStatusReadAt <= _winEndMs)
    ) {
      return
    }
    let cancelled = false
    let retryTimeout: ReturnType<typeof setTimeout> | undefined
    const refresh = async () => {
      let open = false
      for (let read = 0; ; read++) {
        let serverBeforeClose = false
        try {
          const status = (await withTransientRetry(
            () =>
              apiClient.get(
                `/projects/${currentProject.id}/tasks/${currentTask.id}/timer-status`,
              ),
            { shouldStop: () => cancelled },
          )) as { late_submission_open?: boolean; server_time?: string }
          open = status?.late_submission_open === true
          const serverMs = status?.server_time
            ? new Date(status.server_time).getTime()
            : NaN
          serverBeforeClose = serverMs <= _winEndMs
        } catch (err) {
          if (apiErrorStatus(err) !== 404) {
            logger.warn('Timer status unavailable at the closing time:', err)
          }
        }
        if (cancelled) return
        if (open || !serverBeforeClose || read >= CLOSE_STATUS_REREADS) break
        await new Promise<void>((resolve) => {
          retryTimeout = setTimeout(resolve, CLOSE_STATUS_REREAD_MS)
        })
        if (cancelled) return
      }
      setLateSubmissionOpen(open)
      setLateStatusReadAt(Date.now())
    }
    const timeout = setTimeout(
      refresh,
      Math.min(Math.max(0, _winEndMs - Date.now() + 1), MAX_TIMEOUT_MS),
    )
    return () => {
      cancelled = true
      clearTimeout(timeout)
      clearTimeout(retryTimeout)
    }
  }, [
    currentProject?.id,
    currentTask?.id,
    _isWindowEditor,
    strictTimerPhase,
    lateStatusReadAt,
    _winEndMs,
    apiClient,
  ])

  // Before-task questionnaire: after the instructions, before the task. While
  // it is owed (phase !== 'done') the page shows it INSTEAD of the task: no
  // task text, no editor and no TimerSlot, so the exam timer (started by the
  // slot's mount) never runs while it is answered. A new task starts in
  // 'checking' in the very render that shows it.
  const beforeTask = useBeforeTaskQuestionnaire(projectId, currentTask?.id, {
    known:
      questionnairesCurrent === undefined
        ? undefined
        : questionnairesCurrent.failed
          ? 'unknown'
          : (questionnairesCurrent.byTrigger.before_task ?? null),
    disabled: readOnlyView,
  })

  // A task held from another project (the store keeps the last one) is
  // not this project's task: wait for this project's answer instead.
  const taskOfOtherProject =
    currentTask != null &&
    currentTask.project_id != null &&
    String(currentTask.project_id) !== String(projectId)

  // Task timing (lead_time and activityTracker) runs only once the task itself
  // opens — never while the before-task questionnaire is checked or answered,
  // and in strict-timer exams never while waiting on the pre-start screen.
  const taskTimingKey =
    currentTask?.id &&
    !taskOfOtherProject &&
    !windowUpcoming &&
    !readOnlyView &&
    !allTasksCompleted &&
    beforeTask.phase === 'done' &&
    (!isStrictMode || strictTimerPhase === 'annotating')
      ? String(currentTask.id)
      : null

  useEffect(() => {
    if (!taskTimingKey) {
      timingStartedForRef.current = null
      activityTracker.reset?.()
      return
    }
    if (timingStartedForRef.current !== taskTimingKey) {
      const now = Date.now()
      timingStartedForRef.current = taskTimingKey
      taskStartTimeRef.current = now
      setStartTime(now)
      activityTracker.start()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- activityTracker returns a new wrapper object per render
  }, [taskTimingKey])

  const handleBeforeTaskDone = useCallback(() => {
    if (
      currentTask?.id &&
      !taskOfOtherProject &&
      !windowUpcoming &&
      !readOnlyView &&
      !allTasksCompleted &&
      (!isStrictMode || strictTimerPhase === 'annotating')
    ) {
      const now = Date.now()
      timingStartedForRef.current = String(currentTask.id)
      taskStartTimeRef.current = now
      setStartTime(now)
      activityTracker.start()
    }
    beforeTask.markDone()
  }, [
    activityTracker,
    allTasksCompleted,
    beforeTask,
    currentTask?.id,
    isStrictMode,
    readOnlyView,
    strictTimerPhase,
    taskOfOtherProject,
    windowUpcoming,
  ])

  // Project setting allow_external_paste: when switched off, only text copied
  // inside BenGER can be pasted (or dropped) while annotating. The listeners
  // sit on document, so overlay editors and portalled modals are covered.
  useExternalPasteGuard(
    currentProject?.allow_external_paste === false && !readOnlyView,
    () => addToast(t('toasts.clipboard.externalPasteBlocked'), 'warning'),
  )

  // Periodic server draft sync for all projects (shared with the student exam
  // attempt via useServerDraftSync — one implementation, no duplicate logic).
  const serverDraftSync = useServerDraftSync(
    currentProject?.id,
    currentTask?.id,
    annotations,
    { enabled: !readOnlyView },
  )

  // Reset state when label configuration changes
  useEffect(() => {
    if (labelConfigVersion > 0) {
      logger.debug(
        'Label configuration changed, reinitializing annotation interface',
      )
      // Clear current annotations
      setAnnotations([])
      // Reset any initialization errors
      setInitializationError(null)
      // Re-fetch current task to ensure fresh data
      if (currentTask && projectId) {
        fetchProjectTasks(projectId, true)
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- Intentional: only react to labelConfigVersion changes, currentTask is read-only trigger
  }, [labelConfigVersion, projectId, fetchProjectTasks])

  // Auto-redirect when all tasks are completed
  useEffect(() => {
    if (allTasksCompleted) {
      // Reset the flag first to prevent redirect loops
      resetAnnotationCompletion()
      // Clear saved task position/ID since all tasks are done (Issue #1110)
      try {
        localStorage.removeItem(TASK_POSITION_KEY)
        localStorage.removeItem(TASK_ID_KEY)
      } catch {
        // Ignore localStorage errors
      }
      // Redirect to project detail page
      router.push(`/projects/${projectId}`)
    }
  }, [
    allTasksCompleted,
    projectId,
    router,
    resetAnnotationCompletion,
    TASK_POSITION_KEY,
    TASK_ID_KEY,
  ])

  // Compute conditional-instruction variant for this user. Bucket on
  // (user, project) — NOT on task — so the assignment is stable for the
  // whole project. Per-task bucketing would re-roll on every task and
  // break the A/B experiment design (each user is expected to stay in
  // exactly one cohort across all tasks).
  useEffect(() => {
    if (
      !user?.id ||
      !currentProject?.id ||
      !currentProject?.conditional_instructions?.length
    ) {
      setSelectedVariantId(null)
      return
    }
    const variantId = selectVariant(
      user.id,
      currentProject.id,
      currentProject.conditional_instructions as {
        id: string
        weight: number
      }[],
    )
    setSelectedVariantId(variantId)
  }, [user?.id, currentProject?.id, currentProject?.conditional_instructions])

  // Show instructions modal on first load if enabled and not dismissed
  useEffect(() => {
    const hasConditional = currentProject?.conditional_instructions?.length
    const hasRegular = currentProject?.instructions

    // Conditional instructions always show (experiment protocol)
    // Regular instructions require show_instruction to be enabled
    if (!hasConditional && !currentProject?.show_instruction) return
    if (!hasConditional && !hasRegular) return

    // If always visible, show on every task load
    if (currentProject?.instructions_always_visible) {
      setShowInstructionsModal(true)
      return
    }

    // Conditional instructions always show per-task (no dismiss)
    if (hasConditional) {
      setShowInstructionsModal(true)
      return
    }

    // Check if user dismissed instructions for this project
    try {
      const dismissed = localStorage.getItem(INSTRUCTIONS_DISMISSED_KEY)
      if (!dismissed) {
        setShowInstructionsModal(true)
      }
    } catch {
      // localStorage not available, show modal anyway
      setShowInstructionsModal(true)
    }
  }, [
    currentProject?.show_instruction,
    currentProject?.instructions,
    currentProject?.instructions_always_visible,
    currentProject?.conditional_instructions,
    INSTRUCTIONS_DISMISSED_KEY,
    currentTask?.id,
  ])

  // Handle task skip
  const handleSkip = useCallback(async () => {
    if (!currentTask || !currentProject) return

    // If comment is required, show modal
    if (currentProject.require_comment_on_skip) {
      setShowSkipModal(true)
      return
    }

    // Otherwise skip without comment
    try {
      await skipTask()
      // Next task is loaded automatically by the store
    } catch (error) {
      console.error('Failed to skip task:', error)
    }
  }, [currentTask, currentProject, skipTask])

  // Handle skip with comment from modal
  const handleSkipWithComment = useCallback(async () => {
    if (!currentTask) return

    try {
      await skipTask(skipComment)
      setShowSkipModal(false)
      setSkipComment('')
      // Next task is loaded automatically by the store
    } catch (error) {
      console.error('Failed to skip task:', error)
    }
  }, [currentTask, skipTask, skipComment])

  // Handle instructions modal close
  const handleInstructionsModalClose = useCallback(() => {
    if (dontShowAgain) {
      try {
        localStorage.setItem(INSTRUCTIONS_DISMISSED_KEY, 'true')
      } catch {
        // Ignore localStorage errors
      }
    }
    setShowInstructionsModal(false)
    setDontShowAgain(false)
    setManualInstructionsOpen(false)
  }, [dontShowAgain, INSTRUCTIONS_DISMISSED_KEY])

  // Proceed after questionnaire (Issue #1208).
  //
  // If the project also has immediate evaluation enabled, the ImmediateEvalSlot
  // is already mounted (lastSubmittedAnnotationId was set at submit time). We
  // must NOT advance the task here — that would remount the slot against the
  // next task and the user would never see the just-finished eval. Hand off
  // to the eval modal: its onClose will advance once the user dismisses it.
  const proceedAfterQuestionnaire = useCallback(async () => {
    setShowQuestionnaireModal(false)
    setQuestionnaireAnnotationId(null)

    if (
      currentProject?.immediate_evaluation_enabled &&
      lastSubmittedAnnotationId
    ) {
      // Tell the eval modal's onClose to advance once the user dismisses it.
      autoSubmittedRef.current = true
      return
    }

    addToast(t('annotation.saved'), 'success')
    completeCurrentTask()
  }, [
    t,
    addToast,
    completeCurrentTask,
    currentProject?.immediate_evaluation_enabled,
    lastSubmittedAnnotationId,
  ])

  if (lockedProject?.id === projectId) {
    return <ProjectLockedCard opensAt={lockedProject.opensAt} />
  }

  if (windowUpcoming) {
    const opensAt = _winStart
      ? new Date(_winStart).toLocaleString(intlTag(locale))
      : ''
    return (
      <div
        className="flex min-h-screen flex-col"
        data-testid="project-window-upcoming"
      >
        <div className="border-b px-6 py-4">
          <Button
            variant="text"
            onClick={() => router.push(`/projects/${projectId}`)}
          >
            <ArrowLeftIcon className="mr-2 h-4 w-4" />
            {t('annotation.backToProject')}
          </Button>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <Card className="mx-auto max-w-lg text-center">
            <div className="space-y-6 p-8">
              <ClockIcon className="mx-auto h-16 w-16 text-emerald-600" />
              <h2 className="text-2xl font-bold text-zinc-900 dark:text-white">
                {t('annotation.window.notOpenTitle')}
              </h2>
              <p className="text-zinc-500 dark:text-zinc-400">
                {t('annotation.window.notOpenDescription', {
                  date: opensAt,
                })}
              </p>
            </div>
          </Card>
        </div>
      </div>
    )
  }

  // The server refused the task reads with 403 exam_not_ready: the exam is
  // held closed until its grading sheet is checked. Say so instead of "no
  // tasks available" (the store turns that refusal into an empty task list).
  if (examNotReadyProjectId === projectId) {
    return <ExamNotReadyNotice projectId={projectId} />
  }

  // Show initialization error if it occurred
  if (initializationError) {
    return (
      <div className="container mx-auto px-4 py-8">
        <Card className="mx-auto max-w-2xl">
          <div className="py-12 text-center">
            <ExclamationTriangleIcon className="mx-auto mb-4 h-12 w-12 text-red-500" />
            <h2 className="mb-2 text-2xl font-bold text-red-600">
              {t('annotation.errors.initializationError')}
            </h2>
            <p className="mb-6 text-zinc-500 dark:text-zinc-400">
              {initializationError}
            </p>
            <div className="space-x-4">
              <Button onClick={() => window.location.reload()}>
                {t('annotation.errors.tryAgain')}
              </Button>
              <Button
                variant="secondary"
                onClick={() => router.push(`/projects/${projectId}`)}
              >
                {t('annotation.backToProject')}
              </Button>
            </div>
          </div>
        </Card>
      </div>
    )
  }

  if (
    taskOfOtherProject ||
    (!currentTask && (loading || initializedFor !== projectId))
  ) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
      </div>
    )
  }

  if (!currentTask) {
    return (
      <div className="container mx-auto px-4 py-8">
        <Card className="mx-auto max-w-2xl">
          <div className="py-12 text-center">
            {nextTaskUserCompleted === 0 ? (
              <h2 className="mb-6 text-2xl font-bold text-zinc-900 dark:text-white">
                {t('project.quickActions.noTasksForYou')}
              </h2>
            ) : (
              <>
                <CheckIcon className="mx-auto mb-4 h-12 w-12 text-emerald-500" />
                <h2 className="mb-2 text-2xl font-bold text-zinc-900 dark:text-white">
                  {t('annotation.allTasksCompleted')}
                </h2>
                <p className="mb-6 text-zinc-500 dark:text-zinc-400">
                  {t('annotation.allTasksCompletedDescription')}
                </p>
              </>
            )}
            <Button onClick={() => router.push(`/projects/${projectId}`)}>
              {t('annotation.backToProject')}
            </Button>
          </div>
        </Card>
      </div>
    )
  }

  // Instructions modal (shown on first load if enabled and not dismissed),
  // over the task or over the before-task questionnaire.
  const instructionsModal =
    showInstructionsModal &&
    (currentProject?.instructions || selectedVariantId) &&
    (() => {
      const conditionalVariants = currentProject?.conditional_instructions as
        { id: string; content: string; weight: number }[] | undefined
      const variantContent = conditionalVariants?.find(
        (v) => v.id === selectedVariantId,
      )?.content
      const isAlwaysVisible = currentProject?.instructions_always_visible

      return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 dark:bg-black/50">
          <CloseOnEscape onEscape={handleInstructionsModalClose} />
          <div className="mx-4 max-w-2xl rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <h3 className="flex items-center gap-2 text-lg font-semibold text-zinc-900 dark:text-white">
              <ExclamationTriangleIcon className="h-5 w-5 text-emerald-600" />
              {t('annotation.instructions.title')}
            </h3>
            <div className="mt-4 max-h-[60vh] overflow-y-auto">
              <div className="prose prose-sm max-w-none text-zinc-700 dark:text-zinc-300 dark:prose-invert">
                {variantContent && currentProject?.instructions && (
                  <p className="whitespace-pre-wrap">
                    {currentProject.instructions}
                  </p>
                )}
                <p className="whitespace-pre-wrap">
                  {variantContent || currentProject?.instructions}
                </p>
              </div>
            </div>
            {!isAlwaysVisible && !variantContent && !manualInstructionsOpen && (
              <div className="mt-6 border-t border-zinc-200 pt-4 dark:border-zinc-700">
                <label className="flex items-center gap-2 text-sm text-zinc-600 dark:text-zinc-400">
                  <input
                    type="checkbox"
                    checked={dontShowAgain}
                    onChange={(e) => setDontShowAgain(e.target.checked)}
                    className="h-4 w-4 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500 dark:border-zinc-600"
                  />
                  {t('annotation.instructions.dontShowAgain')}
                </label>
              </div>
            )}
            <div className="mt-4 flex justify-end">
              <Button onClick={handleInstructionsModalClose} variant="filled">
                {manualInstructionsOpen
                  ? t('annotation.instructions.close')
                  : t('annotation.instructions.startAnnotating')}
              </Button>
            </div>
          </div>
        </div>
      )
    })()

  // Before-task questionnaire (see useBeforeTaskQuestionnaire above): shown
  // instead of the task, after the instructions, before any timer.
  if (beforeTask.phase !== 'done' && !allTasksCompleted) {
    const instructionsAvailable = !!(
      currentProject?.instructions ||
      currentProject?.conditional_instructions?.length
    )
    const actions = (
      <div className="flex items-center justify-between gap-4">
        <Button
          variant="text"
          onClick={() => router.push(`/projects/${projectId}`)}
        >
          <ArrowLeftIcon className="mr-2 h-4 w-4" />
          {t('annotation.backToProject')}
        </Button>
        {instructionsAvailable && (
          <Button
            variant="text"
            onClick={() => {
              setManualInstructionsOpen(true)
              setShowInstructionsModal(true)
            }}
          >
            <BookOpenIcon className="mr-2 h-4 w-4" />
            {t('annotation.instructions.showInstructions')}
          </Button>
        )}
      </div>
    )
    return (
      <>
        {beforeTask.phase === 'due' && beforeTask.questionnaire ? (
          <BeforeTaskQuestionnaireScreen
            projectId={projectId}
            taskId={currentTask.id}
            questionnaire={beforeTask.questionnaire}
            onDone={handleBeforeTaskDone}
            actions={actions}
          />
        ) : beforeTask.phase === 'error' ? (
          <BeforeTaskQuestionnaireError
            onRetry={beforeTask.retry}
            actions={actions}
          />
        ) : (
          <div
            className="flex min-h-screen items-center justify-center"
            data-testid="before-task-questionnaire-checking"
          >
            <div className="h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
          </div>
        )}
        {instructionsModal}
      </>
    )
  }

  // Waiting for the timer status where it decides what the page may show:
  // a strict timer (start screen, running or already over) and a closed
  // window (a session that still runs keeps it writable, and the editor
  // restores the local draft only when it mounts writable).
  if (
    hasTimeLimit &&
    !attemptedReadOnly &&
    !allTasksCompleted &&
    (isStrictMode || windowClosed) &&
    strictTimerPhase === 'loading'
  ) {
    return (
      <div
        className="flex min-h-screen items-center justify-center"
        data-testid="timer-status-loading"
      >
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
      </div>
    )
  }

  // The timer status could not be read in a strict-timer project: the timer
  // never starts blind. The student retries once the connection is back.
  if (isStrictMode && strictTimerPhase === 'status_error') {
    return (
      <div
        className="flex min-h-screen flex-col"
        data-testid="timer-status-error"
      >
        <div className="border-b px-6 py-4">
          <Button
            variant="text"
            onClick={() => router.push(`/projects/${projectId}`)}
          >
            <ArrowLeftIcon className="mr-2 h-4 w-4" />
            {t('annotation.backToProject')}
          </Button>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <Card className="mx-auto max-w-lg text-center">
            <div className="space-y-6 p-8">
              <ExclamationTriangleIcon className="mx-auto h-16 w-16 text-amber-500" />
              <h2 className="text-2xl font-bold text-zinc-900 dark:text-white">
                {t('annotation.strictTimer.statusErrorTitle')}
              </h2>
              <p className="text-zinc-500 dark:text-zinc-400">
                {t('annotation.strictTimer.statusErrorDescription')}
              </p>
              <Button
                variant="filled"
                onClick={() => setTimerStatusRequest((n) => n + 1)}
              >
                {t('annotation.strictTimer.statusErrorRetry')}
              </Button>
            </div>
          </Card>
        </div>
      </div>
    )
  }

  // Strict-timer pre-start screen: in strict mode, hold the timer at zero
  // until the user explicitly clicks Start. Mirrors BenGer_old/services/
  // frontend/src/components/labeling/LabelingInterface.tsx:788-850.
  if (isStrictMode && strictTimerPhase === 'pre_start') {
    const conditionalVariants = currentProject?.conditional_instructions as
      { id: string; content: string; weight: number }[] | undefined
    const variantContent = conditionalVariants?.find(
      (v) => v.id === selectedVariantId,
    )?.content
    const minutes = Math.round((timeLimitSeconds || 0) / 60)
    return (
      <div
        className="flex min-h-screen flex-col"
        data-testid="klausur-pre-start"
      >
        <div className="border-b px-6 py-4">
          <Button
            variant="text"
            onClick={() => router.push(`/projects/${projectId}`)}
          >
            <ArrowLeftIcon className="mr-2 h-4 w-4" />
            {t('annotation.backToProject')}
          </Button>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <Card className="mx-auto max-w-lg text-center">
            <div className="space-y-6 p-8">
              <ClockIcon className="mx-auto h-16 w-16 text-emerald-600" />
              <h2 className="text-2xl font-bold text-zinc-900 dark:text-white">
                {t('annotation.strictTimer.readyTitle')}
              </h2>
              {variantContent && (
                <Alert variant="info" className="text-left">
                  <p className="text-sm font-medium text-zinc-900 dark:text-zinc-100">
                    {t('annotation.instructions.title')}
                  </p>
                  <p className="mt-2 text-sm whitespace-pre-wrap text-zinc-700 dark:text-zinc-300">
                    {variantContent}
                  </p>
                </Alert>
              )}
              <p className="text-zinc-500 dark:text-zinc-400">
                {t('annotation.strictTimer.readyDescription', {
                  minutes,
                })}
              </p>
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                {t('annotation.strictTimer.readyWarning')}
              </p>
              <Button variant="filled" onClick={handleStrictTimerStart}>
                {t('annotation.strictTimer.startButton')}
              </Button>
            </div>
          </Card>
        </div>
      </div>
    )
  }

  // Strict-timer time-over screen: shown after the timer expires and the
  // auto-submit fires. Gated on !showQuestionnaireModal so the questionnaire
  // flow takes precedence. Mirrors BenGer_old/.../LabelingInterface.tsx:853-908.
  if (
    isStrictMode &&
    strictTimerPhase === 'time_over' &&
    !showQuestionnaireModal &&
    !allTasksCompleted
  ) {
    // What was handed in, read-only below the card, so the student sees
    // their text is there. Empty while the server's own auto-submit (time
    // limit + 30 s) has not handed the saved text in yet.
    const handedIn = loadedAnnotations.length > 0
    return (
      <div
        className="flex min-h-screen flex-col"
        data-testid="strict-time-over"
      >
        <div className="border-b px-6 py-4">
          <Button
            variant="text"
            onClick={() => router.push(`/projects/${projectId}`)}
          >
            <ArrowLeftIcon className="mr-2 h-4 w-4" />
            {t('annotation.backToProject')}
          </Button>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <Card className="mx-auto max-w-lg text-center">
            <div className="space-y-6 p-8">
              <ExclamationTriangleIcon className="mx-auto h-16 w-16 text-amber-500" />
              <h2 className="text-2xl font-bold text-zinc-900 dark:text-white">
                {t('annotation.strictTimer.timeOverTitle')}
              </h2>
              <p className="text-zinc-500 dark:text-zinc-400">
                {handedIn
                  ? t('annotation.strictTimer.timeOverDescription')
                  : t('annotation.strictTimer.timeOverPendingDescription')}
              </p>
              <div className="flex flex-col gap-3">
                <Button
                  variant="filled"
                  onClick={() => {
                    hasSubmittedRef.current = false
                    setStrictTimerPhase('loading')
                    completeCurrentTask()
                  }}
                >
                  {t('annotation.strictTimer.continueButton')}
                </Button>
                <Button
                  variant="outline"
                  onClick={() => router.push(`/projects/${projectId}`)}
                >
                  {t('annotation.backToProject')}
                </Button>
              </div>
            </div>
          </Card>
        </div>
        {handedIn && currentProject?.label_config && (
          <div
            className="mx-auto w-full max-w-4xl space-y-4 px-6 pb-10"
            data-testid="strict-time-over-submission"
          >
            <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
              {t('annotation.strictTimer.submittedTitle')}
            </h3>
            <AnnotationContextWrapper>
              <DynamicAnnotationInterface
                key={`${currentTask.id}-submitted`}
                labelConfig={currentProject.label_config}
                taskData={currentTask.data || {}}
                taskId={currentTask.id}
                projectId={projectId}
                initialValues={loadedAnnotations}
                readOnly
                enableAutoSave={false}
                showSubmitButton={false}
                // Nothing to submit here: no buttons, no shortcut.
                hostOwnsSubmit
                onSubmit={() => {}}
              />
            </AnnotationContextWrapper>
          </div>
        )}
      </div>
    )
  }

  // Header controls, shared with a state-specific exam interface, which
  // renders them in its own bar instead (examChrome).
  const checkpointPanel = CheckpointPanel &&
    currentProject &&
    currentTask &&
    !attemptedReadOnly && (
      <CheckpointPanel
        projectId={currentProject.id}
        taskId={currentTask.id}
        annotations={annotations}
        enabled={currentProject.restorable_checkpoints_enabled}
        intervalSeconds={currentProject.checkpoint_interval_seconds}
        onRestore={(snapshot: any[]) => {
          setLoadedAnnotations(snapshot)
          setRestoreKey((k) => k + 1)
          addToast(t('annotation.checkpoints.restored'), 'success')
        }}
      />
    )

  // The project's exam tools, one instance: the classic render shows the
  // 'default' variant, the modern layout the 'modern' variant and a
  // state-specific interface the 'state' variant (examChrome.renderTools).
  const renderTools =
    ExamToolDock && currentProject && currentTask && !readOnlyView
      ? (variant: ExamToolsVariant) => (
          <ExamToolDock
            variant={variant}
            projectId={currentProject.id}
            taskId={currentTask.id}
            examTools={currentProject.exam_tools ?? null}
          />
        )
      : undefined

  // The header timer: the TimerIntegration slot (server session, pause,
  // strict auto-submit) or, without a limit, the elapsed-time readout. A
  // state-specific exam interface renders it inside its own bar instead
  // (examChrome.renderTimer), still this one instance and its handlers.
  const renderTimer = (variant: 'default' | 'state') =>
    TimerSlot &&
    hasTimeLimit &&
    !attemptedReadOnly &&
    beforeTask.phase === 'done' &&
    strictTimerPhase === 'annotating' ? (
      <TimerSlot
        variant={variant}
        project={currentProject}
        task={currentTask}
        annotations={annotations}
        paused={showQuestionnaireModal}
        // The server refused the timer start because the before-task
        // questionnaire is owed (409 before_task_questionnaire_pending):
        // ask again, which shows the questionnaire instead of the task.
        onBeforeTaskQuestionnairePending={beforeTask.recheck}
        onAutoSubmit={async (result: any[]) => {
          if (hasSubmittedRef.current) return
          if (!isStrictMode) {
            // Non-strict: 0:00 starts overtime. No auto-submit — a
            // half-finished snapshot would burn a KI-Votum grading
            // (and, for vertretbar subscribers, the weekly free
            // one). The student keeps writing and submits manually;
            // the timer keeps counting up.
            setNonStrictOvertime(true)
            return
          }
          hasSubmittedRef.current = true
          const timing = activityTracker.getData()
          activityTracker.reset?.()

          const shouldRunImmediate =
            !!currentProject?.immediate_evaluation_enabled
          const hasQuestionnaire = !!isQuestionnaireEnabled

          const payload = {
            ...buildSubmissionPayload({
              result,
              // The full time limit ran out.
              leadTimeSeconds: timeLimitSeconds || 0,
              timing,
              instructionVariant: selectedVariantId,
            }),
            auto_submitted: true,
          } as any
          let annotation: any
          try {
            // The hand-in must survive a restarting API or a dropped
            // connection: repeated after 1, 2 and 4 s on a 5xx or a
            // network error.
            annotation = await withTransientRetry(() =>
              projectsAPI.createAnnotation(currentTask.id, payload),
            )
          } catch (err) {
            if (isMaximumAnnotationsError(err)) {
              await refuseFullTask()
              return
            }
            const code = apiErrorCode(err)
            if (
              apiErrorStatus(err) === 409 &&
              (code === 'timer_completed' || code === 'timer_expired')
            ) {
              // The server's own auto-submit handed the attempt in first.
              logger.debug('Auto-submit: the server already handed it in')
            } else {
              logger.error('Auto-submit failed:', err)
              // Leave the newest text where the server's auto-submit
              // (time limit + 30 s) takes it from.
              try {
                await projectsAPI.saveDraft(projectId, currentTask.id, result)
              } catch (draftErr) {
                logger.error(
                  'Draft flush after the auto-submit failed:',
                  draftErr,
                )
              }
            }
            setStrictTimerPhase('time_over')
            return
          }

          // Track the annotation for the eval slot BEFORE the
          // questionnaire branch (mirrors the manual-submit path).
          // Without this, a project with BOTH a questionnaire AND
          // immediate eval would return into the questionnaire with
          // lastSubmittedAnnotationId still null, so proceedAfterQuestionnaire
          // can't hand off and the KI-Votum never shows in-page on
          // auto-submit. (The grade is still produced server-side via
          // the on_annotation_created hook regardless; this only
          // restores the live in-page score for the present student.)
          if (shouldRunImmediate && annotation) {
            setLastSubmittedAnnotationId(annotation.id)
          }

          // Questionnaire takes precedence: it's the explicit closure UX.
          // proceedAfterQuestionnaire hands off to the (now-tracked)
          // eval slot once the questionnaire closes.
          if (hasQuestionnaire && annotation) {
            setQuestionnaireAnnotationId(annotation.id)
            setShowQuestionnaireModal(true)
            return
          }

          // Immediate eval: ImmediateEvalSlot is mounted via the
          // setLastSubmittedAnnotationId above. autoSubmittedRef tells
          // the slot's onClose to advance once dismissed, mirroring the
          // old monolith's inline auto-submit-then-eval flow.
          if (shouldRunImmediate && annotation) {
            autoSubmittedRef.current = true
            return
          }

          // Neither modal will intercept — show time_over directly so the user
          // sees an explicit "your time ran out" screen before advancing.
          // It shows the text just handed in at once (the reload follows).
          if (Array.isArray(annotation?.result)) {
            setLoadedAnnotations(annotation.result)
            loadedAnnotationsTaskRef.current = currentTask.id
          }
          if (isStrictMode) setStrictTimerPhase('time_over')
        }}
      />
    ) : variant === 'state' ? null : (
      <div className="flex items-center gap-2 text-sm text-zinc-500 dark:text-zinc-400">
        <ClockIcon className="h-4 w-4" />
        {formatDistanceToNow(startTime, {
          locale: dateFnsLocale(locale),
        })}
      </div>
    )

  return (
    <div
      className={
        // Modern exam layout solves in a full-viewport surface layered over
        // the app shell (sidebar + nav invisible) — the same immersion the
        // classic full-screen field modals provide, with the page's own
        // header (back, title, timer) as the only chrome. z-40 keeps the
        // page's true modals (skip/instructions/eval, z-50) above it.
        modernExamLayoutActive
          ? 'fixed inset-0 z-40 flex overflow-hidden bg-white dark:bg-zinc-900'
          : 'flex min-h-screen'
      }
      data-testid={modernExamLayoutActive ? 'labeling-fullscreen' : undefined}
    >
      {/* Main content */}
      <div className="flex min-h-0 flex-1 flex-col">
        {/* Header (a state-specific exam interface brings its own bar) */}
        {!stateExamLayoutActive && (
          <div className="border-b px-6 py-4">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-4">
                <Button
                  variant="text"
                  onClick={() => router.push(`/projects/${projectId}`)}
                >
                  <ArrowLeftIcon className="mr-2 h-4 w-4" />
                  {t('annotation.backToProject')}
                </Button>
                <Separator orientation="vertical" className="h-6" />
                <div>
                  <h1 className="text-lg font-semibold text-zinc-900 dark:text-white">
                    {currentProject?.title}
                  </h1>
                  <p className="text-sm text-zinc-500 dark:text-zinc-400">
                    {(() => {
                      // Show "absolute" progress: <completed-so-far + 1> of
                      // <project total>. The store's currentTaskTotal shrinks
                      // as tasks are completed (it's the size of the remaining
                      // cycle) — using project.num_tasks as the denominator
                      // keeps the total stable so the annotator sees forward
                      // progress (1/13 → 2/13 → ... → 13/13).
                      //
                      // Treat 0/missing num_tasks as "no project total known"
                      // (e.g. legacy projects, clones that never re-counted)
                      // and fall back to the cycle-relative position so we
                      // never produce negative numbers.
                      //
                      // With per-task windows some tasks are not open to
                      // the caller yet, so the project total would count
                      // them as done; the cycle position applies then.
                      const rawProjectTotal = currentProject?.num_tasks
                      const projectTotal =
                        typeof rawProjectTotal === 'number' &&
                        rawProjectTotal > 0 &&
                        !currentProject?.has_task_windows
                          ? rawProjectTotal
                          : null
                      const remaining = currentTaskTotal ?? null
                      const positionInCycle = currentTaskPosition ?? null
                      const total = projectTotal ?? remaining
                      const current =
                        projectTotal != null &&
                        remaining != null &&
                        positionInCycle != null
                          ? projectTotal - remaining + positionInCycle
                          : positionInCycle
                      return t('annotation.interface.taskPosition', {
                        current: current ?? '?',
                        total: total ?? '?',
                      })
                    })()}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-4">
                {/* Instructions button - allows re-viewing dismissed instructions */}
                {(currentProject?.instructions ||
                  currentProject?.conditional_instructions?.length) && (
                  <Button
                    variant="text"
                    onClick={() => {
                      setManualInstructionsOpen(true)
                      setShowInstructionsModal(true)
                    }}
                  >
                    <BookOpenIcon className="mr-2 h-4 w-4" />
                    {t('annotation.instructions.showInstructions')}
                  </Button>
                )}
                {checkpointPanel}
                {renderTimer('default')}
              </div>
            </div>
          </div>
        )}

        {/* Task content. Modern: x-overflow hidden so the edge drawers'
            off-screen resting position never grows a horizontal scrollbar. */}
        <div
          className={
            stateExamLayoutActive
              ? 'flex-1 overflow-x-hidden overflow-y-auto'
              : modernExamLayoutActive
                ? 'flex-1 overflow-x-hidden overflow-y-auto p-6'
                : 'flex-1 overflow-auto p-6'
          }
        >
          <div
            className={
              modernExamLayoutActive
                ? 'w-full space-y-6'
                : 'mx-auto max-w-4xl space-y-6'
            }
          >
            {readOnlyView && (
              <div data-testid="labeling-read-only-notice">
                <Alert variant="info">
                  <p className="text-sm text-zinc-600 dark:text-zinc-300">
                    {attemptedReadOnly
                      ? t('annotation.window.attemptedReadOnly')
                      : t('annotation.window.closedReadOnly')}
                  </p>
                </Alert>
              </div>
            )}
            {lateSubmission && (
              <div data-testid="labeling-late-submission-notice">
                <Alert variant="warning">
                  <p className="text-sm text-amber-900 dark:text-amber-200">
                    {t('annotation.window.lateSubmissionOpen')}
                  </p>
                </Alert>
              </div>
            )}
            <ServerDraftSyncWarning sync={serverDraftSync} />
            {nonStrictOvertime && !readOnlyView && (
              <div data-testid="timer-overtime-hint">
                <Alert variant="error">
                  <p className="text-sm text-red-700 dark:text-red-300">
                    {t('annotation.timer.overtimeHint')}
                  </p>
                </Alert>
              </div>
            )}
            {/* Dynamic annotation interface - label config is required */}
            {currentProject?.label_config ? (
              <AnnotationContextWrapper>
                <DynamicAnnotationInterface
                  // Remount per task so no editor keeps previous-task content in
                  // local state (extended editors guard against transient empty
                  // external values and would otherwise carry text across tasks).
                  key={`${currentTask.id}-${restoreKey}`}
                  labelConfig={currentProject.label_config}
                  taskData={currentTask.data || {}}
                  taskId={currentTask.id} // Pass task ID for proper state clearing
                  projectId={projectId}
                  initialValues={loadedAnnotations} // Load existing annotations (Issue #1082)
                  // Closed window or attempted tier: view-only, no submit, no
                  // local draft (owner exempt from the window).
                  readOnly={readOnlyView}
                  enableAutoSave={!readOnlyView}
                  showSubmitButton={
                    currentProject?.show_submit_button !== false &&
                    !readOnlyView
                  }
                  requireConfirmBeforeSubmit={
                    currentProject?.require_confirm_before_submit === true
                  }
                  startTime={startTime} // Pass start time for auto-save lead_time tracking
                  allowModernLayout // Interactive labeling host: modern exam layout may apply
                  examChrome={{
                    renderTimer,
                    onLeave: () => router.push(`/projects/${projectId}`),
                    extra: checkpointPanel || undefined,
                    title: currentProject?.title,
                    renderTools,
                  }}
                  onChange={(results) => {
                    serverDraftSync.track(results)
                    setAnnotations(results)
                  }}
                  onSubmit={async (results) => {
                    try {
                      if (hasSubmittedRef.current) {
                        addToast(
                          t('annotation.errors.alreadySubmitted'),
                          'error',
                        )
                        return
                      }
                      // Handle dynamic annotation results
                      setAnnotations(results)

                      const hasQuestionnaire = isQuestionnaireEnabled
                      const hasImmediateEval =
                        !!currentProject?.immediate_evaluation_enabled

                      // Calculate lead_time from when the task itself opened
                      // (excluding any before-task questionnaire or strict pre-start wait).
                      const leadTime = Math.max(
                        0,
                        Math.round(
                          (Date.now() - taskStartTimeRef.current) / 1000,
                        ),
                      )

                      // Get activity tracker data (Issue #1208)
                      const timing = activityTracker.getData()

                      // Skip auto-advance when either modal flow will surface
                      // (questionnaire OR immediate eval). Auto-advancing here
                      // races: by the time ImmediateEvalSlot mounts and POSTs
                      // /immediate, currentTask.id is already the NEXT task —
                      // and the eval router queries for annotations on the new
                      // task, finds none, and returns "no annotation found".
                      // The eval modal's onClose handles advancement once the
                      // user dismisses it.
                      const skipAdvance = !!hasQuestionnaire || hasImmediateEval
                      hasSubmittedRef.current = true
                      const annotation = await createAnnotationInternal(
                        currentTask.id,
                        buildSubmissionPayload({
                          result: results,
                          leadTimeSeconds: leadTime,
                          timing,
                          instructionVariant: selectedVariantId,
                        }),
                        skipAdvance,
                      )

                      // Stop task activity tracking while the after-submit
                      // questionnaire or immediate evaluation modal is open.
                      if (skipAdvance) activityTracker.reset?.()

                      // Track annotation ID for immediate evaluation slot
                      if (annotation) {
                        setLastSubmittedAnnotationId(annotation.id)
                      }

                      // Show questionnaire first if enabled (Issue #1208)
                      if (hasQuestionnaire && annotation) {
                        setQuestionnaireAnnotationId(annotation.id)
                        setShowQuestionnaireModal(true)
                        return
                      }

                      // Tell the eval modal's onClose to advance once dismissed
                      // (mirrors the auto-submit + questionnaire paths).
                      if (hasImmediateEval && annotation) {
                        autoSubmittedRef.current = true
                      }

                      // Normal flow - show success toast
                      addToast(t('annotation.saved'), 'success')
                    } catch (error) {
                      console.error('Failed to submit annotation:', error)
                      hasSubmittedRef.current = false
                      if (isMaximumAnnotationsError(error)) {
                        await refuseFullTask()
                        return
                      }
                      addToast(
                        t('labeling.annotationCreator.submitFailed'),
                        'error',
                      )
                    }
                  }}
                  onSkip={
                    currentProject?.show_skip_button !== false && !readOnlyView
                      ? handleSkip
                      : undefined
                  }
                />
              </AnnotationContextWrapper>
            ) : (
              <Card>
                <div className="p-6">
                  <Alert variant="error">
                    <div className="text-sm text-red-800 dark:text-red-200">
                      <p className="font-medium">
                        {t('annotation.errors.noLabelConfigTitle')}
                      </p>
                      <p className="mt-1">
                        {t('annotation.errors.noLabelConfigText')}
                      </p>
                    </div>
                  </Alert>
                </div>
              </Card>
            )}

            {/* LLM Responses (if available) */}
            {(currentTask as any).llm_responses &&
              Object.keys((currentTask as any).llm_responses).length > 0 && (
                <Card>
                  <div className="p-6 pb-0">
                    <h3 className="flex items-center gap-2 text-lg font-semibold text-zinc-900 dark:text-white">
                      <SparklesIcon className="h-5 w-5" />
                      {t('tasks.generationTab.llmResponses')}
                    </h3>
                  </div>
                  <div className="space-y-4 p-6">
                    {Object.entries((currentTask as any).llm_responses).map(
                      ([modelId, response]) => (
                        <div key={modelId} className="space-y-2">
                          <div className="flex items-center gap-2">
                            <Badge variant="secondary">{modelId}</Badge>
                          </div>
                          <div className="rounded-lg bg-zinc-100 p-3 dark:bg-zinc-800">
                            <p className="text-sm">{String(response)}</p>
                          </div>
                        </div>
                      ),
                    )}
                  </div>
                </Card>
              )}
          </div>
        </div>
      </div>

      {/* Skip Comment Modal */}
      {showSkipModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 dark:bg-black/50">
          <div className="mx-4 max-w-md rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <h3 className="text-lg font-semibold text-zinc-900 dark:text-white">
              {t('annotation.interface.skipCommentTitle')}
            </h3>
            <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
              {t('annotation.interface.skipCommentMessage')}
            </p>
            <Textarea
              value={skipComment}
              onChange={(e) => setSkipComment(e.target.value)}
              placeholder={t('annotation.interface.skipCommentPlaceholder')}
              className="mt-4"
              rows={4}
            />
            <div className="mt-6 flex justify-end gap-3">
              <Button
                onClick={() => {
                  setShowSkipModal(false)
                  setSkipComment('')
                }}
                variant="outline"
              >
                {t('annotation.interface.cancel')}
              </Button>
              <Button
                onClick={handleSkipWithComment}
                disabled={!skipComment.trim()}
                variant="filled"
              >
                {t('annotation.interface.skip')}
              </Button>
            </div>
          </div>
        </div>
      )}

      {instructionsModal}

      {/* After-submit questionnaire: asked once the submission is final,
          when one is due for it (frequency), then the page moves on. */}
      {isQuestionnaireEnabled && questionnaireAnnotationId && currentTask && (
        <QuestionnairePrompt
          projectId={projectId}
          trigger="after_submit"
          subject={{
            annotation_id: questionnaireAnnotationId,
            task_id: currentTask.id,
          }}
          open={showQuestionnaireModal}
          onDone={proceedAfterQuestionnaire}
        />
      )}

      {/* Immediate evaluation (extended feature) */}
      {ImmediateEvalSlot &&
        currentProject?.immediate_evaluation_enabled &&
        lastSubmittedAnnotationId && (
          <ImmediateEvalSlot
            isOpen={true}
            onClose={() => {
              setLastSubmittedAnnotationId(null)
              // After auto-submit-triggered eval, dismissing the modal is the
              // user's signal to move on — advance to the next task. After a
              // manual submit, leave them on the current task (they may want
              // to keep editing).
              if (autoSubmittedRef.current) {
                autoSubmittedRef.current = false
                completeCurrentTask()
              }
            }}
            projectId={projectId}
            taskId={currentTask?.id}
            annotationId={lastSubmittedAnnotationId}
          />
        )}
    </div>
  )
}
