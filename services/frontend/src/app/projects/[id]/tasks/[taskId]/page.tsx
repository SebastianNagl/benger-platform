/**
 * Task Detail/Annotation page - Label Studio aligned task annotation interface
 *
 * This page provides the interface for annotating a specific task
 */

'use client'

import { ProtectedRoute } from '@/components/auth/ProtectedRoute'
import { ExamNotReadyNotice } from '@/components/projects/ExamNotReadyNotice'
import { TaskScheduleBadge } from '@/components/projects/TaskScheduleBadge'
import { TaskScheduleDialog } from '@/components/projects/TaskScheduleDialog'
import { Breadcrumb } from '@/components/shared/Breadcrumb'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { InlineTextEdit } from '@/components/shared/InlineTextEdit'
import { Textarea } from '@/components/shared/Textarea'
import { useToast } from '@/components/shared/Toast'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useRouteProject } from '@/hooks/useRouteProject'
import { isExamNotReadyError } from '@/lib/api/errors'
import { projectsAPI } from '@/lib/api/projects'
import { useSlot } from '@/lib/extensions/slots'
import { useFeatureFlag } from '@/lib/featureFlags'
import { TASK_SCHEDULES } from '@/lib/featureFlags/platformFlags'
import { logger } from '@/lib/utils/logger'
import { TASK_TITLE_MAX_LENGTH, taskDisplayLabel } from '@/lib/utils/taskLabel'
import { Task } from '@/types/labelStudio'
import { CheckIcon, PencilIcon, XMarkIcon } from '@heroicons/react/24/outline'
import { useRouter } from 'next/navigation'
import { useEffect, useState } from 'react'

interface TaskDetailPageProps {
  params: Promise<{
    id: string
    taskId: string
  }>
}

export default function TaskDetailPage({ params }: TaskDetailPageProps) {
  const router = useRouter()
  const [resolvedParams, setResolvedParams] = useState<{
    id: string
    taskId: string
  } | null>(null)
  const { addToast } = useToast()
  const { user } = useAuth()
  const { t } = useI18n()
  // Extended edition mounts the per-task Bewertungsbogen viewer/editor here
  // (candidate rubrics, activation, regenerate). Null in community edition.
  const TaskRubricPanel = useSlot('TaskRubricPanel')
  // Extended: typed Klausur part editor as an alternative to raw JSON.
  const TaskStructuredEditor = useSlot('TaskStructuredEditor')

  // Resolve params in useEffect to avoid potential issues with use() hook
  useEffect(() => {
    const resolveParams = async () => {
      try {
        const resolved = await params
        logger.debug('Resolved params:', resolved)
        setResolvedParams(resolved)
      } catch (error) {
        console.error('Error resolving params:', error)
      }
    }
    resolveParams()
  }, [params])

  const projectId = resolvedParams?.id
  const taskId = resolvedParams?.taskId

  // Debug logging
  logger.debug('TaskDetailPage - taskId:', taskId, 'type:', typeof taskId)
  logger.debug(
    'TaskDetailPage - projectId:',
    projectId,
    'type:',
    typeof projectId,
  )

  // Only this URL's project: the store may still hold another one, whose
  // title and skip setting must not show here.
  const { project: currentProject, notFound: projectNotFound } =
    useRouteProject(projectId)
  const [task, setTask] = useState<Task | null>(null)
  const [loading, setLoading] = useState(true)
  // The read was refused with 403 exam_not_ready (a participant of an exam
  // that still lacks a grading sheet), not a missing task.
  const [examNotReady, setExamNotReady] = useState(false)
  const [showAnnotations, setShowAnnotations] = useState(false)
  const [annotations, setAnnotations] = useState<any[]>([])
  const [loadingAnnotations, setLoadingAnnotations] = useState(false)

  // Project editors name the task here (and in the data table's Titel
  // column); the API re-checks the same edit right. A soft-deleted project
  // is read-only.
  const canEditTitle =
    !currentProject?.deleted_at &&
    (!!user?.is_superadmin || currentProject?.can_edit === true)

  // The task's schedule (flag task_schedules): every reader sees its window
  // state, project editors change it in the dialog.
  const taskSchedules = useFeatureFlag(TASK_SCHEDULES)
  const [scheduleOpen, setScheduleOpen] = useState(false)

  const saveTitle = async (title: string | null) => {
    if (!projectId || !task) return
    try {
      const saved = await projectsAPI.updateTaskTitle(projectId, task.id, title)
      setTask((prev) => (prev ? { ...prev, title: saved.title } : prev))
      addToast(t('tasks.detail.titleSaved'), 'success')
    } catch (error) {
      logger.error('Failed to save the task title', error)
      addToast(t('tasks.detail.titleSaveFailed'), 'error')
      throw error
    }
  }

  // Editing state
  const [isEditing, setIsEditing] = useState(false)
  const [editedData, setEditedData] = useState('')
  const [isSaving, setIsSaving] = useState(false)

  // Load task details
  useEffect(() => {
    const loadTask = async () => {
      if (!taskId) {
        console.error('taskId is required but not provided')
        setLoading(false)
        return
      }

      logger.debug(
        'loadTask called with taskId:',
        taskId,
        'type:',
        typeof taskId,
      )
      setLoading(true)
      setExamNotReady(false)
      try {
        logger.debug('About to call projectsAPI.getTask with:', taskId)
        const taskData = await projectsAPI.getTask(taskId)
        logger.debug('Task data received:', taskData)
        setTask(taskData)
      } catch (error) {
        if (isExamNotReadyError(error)) {
          setExamNotReady(true)
          return
        }
        console.error('Failed to load task:', error)
        addToast(t('tasks.detail.loadFailed'), 'error')
      } finally {
        setLoading(false)
      }
    }

    logger.debug(
      'useEffect [taskId] - taskId value:',
      taskId,
      'truthy:',
      !!taskId,
      'resolvedParams:',
      resolvedParams,
    )
    if (taskId && resolvedParams) {
      loadTask()
    } else if (!taskId && resolvedParams) {
      console.warn('taskId is falsy but resolvedParams exist:', resolvedParams)
      setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t only words the error toast; a language switch must not reload the task
  }, [taskId, resolvedParams, addToast])

  // Load annotations for the task
  const loadAnnotations = async () => {
    if (!task || task.total_annotations === 0) {
      addToast(t('tasks.detail.noAnnotationsAvailable'), 'info')
      return
    }

    if (!taskId) {
      addToast(t('tasks.detail.taskIdNotAvailable'), 'error')
      return
    }

    setLoadingAnnotations(true)
    try {
      const annotationData = await projectsAPI.getTaskAnnotations(taskId)
      setAnnotations(annotationData)
      setShowAnnotations(true)
    } catch (error) {
      console.error('Failed to load annotations:', error)
      addToast(t('tasks.detail.loadAnnotationsFailed'), 'error')
    } finally {
      setLoadingAnnotations(false)
    }
  }

  // Handle starting edit mode
  const handleStartEdit = () => {
    if (task) {
      setEditedData(JSON.stringify((task as any).data, null, 2))
      setIsEditing(true)
    }
  }

  // Handle canceling edit
  const handleCancelEdit = () => {
    setIsEditing(false)
    setEditedData('')
  }

  // Handle saving edited data
  const handleSaveEdit = async () => {
    if (!task) return

    if (!projectId || !taskId) {
      addToast(t('tasks.detail.projectOrTaskIdNotAvailable'), 'error')
      return
    }

    try {
      // Parse the edited JSON
      const parsedData = JSON.parse(editedData)

      setIsSaving(true)

      // Update task data via API
      const updatedTask = await projectsAPI.updateTaskData(
        projectId,
        taskId,
        parsedData,
      )

      // Update local state
      setTask({
        ...task,
        data: parsedData,
      })

      setIsEditing(false)
      addToast(t('tasks.detail.dataUpdated'), 'success')
    } catch (error: any) {
      if (error instanceof SyntaxError) {
        addToast(t('tasks.detail.invalidJson'), 'error')
      } else {
        console.error('Failed to update task data:', error)
        addToast(error.message || t('tasks.detail.dataUpdateFailed'), 'error')
      }
    } finally {
      setIsSaving(false)
    }
  }

  // The header shows the project's title and the actions its settings: wait
  // for both the task and the project (unless the project read failed).
  if (loading || (!currentProject && !projectNotFound)) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <div className="mx-auto h-12 w-12 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
          <p className="mt-4 text-zinc-600 dark:text-zinc-400">
            {t('tasks.detail.loading')}
          </p>
        </div>
      </div>
    )
  }

  if (examNotReady) {
    return (
      <ProtectedRoute>
        <ExamNotReadyNotice projectId={projectId} />
      </ProtectedRoute>
    )
  }

  if (!task) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="text-center">
          <h2 className="mb-2 text-xl font-semibold text-zinc-900 dark:text-white">
            {t('tasks.detail.notFound')}
          </h2>
          <p className="mb-4 text-zinc-600 dark:text-zinc-400">
            {t('tasks.detail.notFoundDescription')}
          </p>
          <Button onClick={() => router.push(`/projects/${projectId}/data`)}>
            {t('tasks.detail.backToDataManager')}
          </Button>
        </div>
      </div>
    )
  }

  return (
    <ProtectedRoute>
      <div className="min-h-screen bg-zinc-50 dark:bg-zinc-900">
        {/* Header */}
        <div className="border-b border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900">
          <div className="px-4 py-4 sm:px-6">
            {/* Breadcrumb */}
            <Breadcrumb
              items={[
                { label: t('navigation.projects'), href: '/projects' },
                {
                  label: currentProject?.title || 'Project',
                  href: `/projects/${projectId}`,
                },
                {
                  label: t('navigation.projectData'),
                  href: `/projects/${projectId}/data`,
                },
                {
                  label: taskDisplayLabel(task, t),
                  href: `/projects/${projectId}/tasks/${task.id}`,
                },
              ]}
            />
          </div>
        </div>

        {/* Task Content */}
        {/* At phone width every row below wraps and the task UUID breaks
            anywhere, so nothing widens the page (rubric e2e D02). */}
        <div className="p-4 sm:p-6">
          <div className="mx-auto max-w-4xl">
            {/* Per-task Bewertungsbogen (extended edition), above the task
                data: its create and generate actions stay in view instead of
                under the full case and reference solution. */}
            {TaskRubricPanel && projectId && taskId && (
              <div className="mb-6" data-testid="task-rubric-panel-slot">
                <TaskRubricPanel projectId={projectId} taskId={taskId} />
              </div>
            )}

            <Card className="p-4 sm:p-6">
              <div className="mb-4">
                <h2 className="text-xl font-semibold wrap-anywhere text-zinc-900 dark:text-white">
                  <InlineTextEdit
                    value={task.title}
                    placeholder={taskDisplayLabel({ ...task, title: null }, t)}
                    editable={canEditTitle}
                    maxLength={TASK_TITLE_MAX_LENGTH}
                    onSave={saveTitle}
                    editLabel={t('tasks.detail.titleEdit')}
                    saveLabel={t('tasks.detail.titleSave')}
                    cancelLabel={t('tasks.detail.titleCancel')}
                    textClassName="text-xl font-semibold"
                    data-testid="task-detail-title"
                  />
                </h2>
                <p
                  className="mt-0.5 font-mono text-xs wrap-anywhere text-zinc-500 dark:text-zinc-400"
                  data-testid="task-detail-id"
                >
                  {t('tasks.detail.taskId', { id: task.id })}
                </p>
                {taskSchedules && (
                  <div className="mt-2" data-testid="task-detail-schedule">
                    <TaskScheduleBadge
                      task={task}
                      onClick={
                        canEditTitle ? () => setScheduleOpen(true) : undefined
                      }
                      data-testid="task-detail-schedule-badge"
                    />
                  </div>
                )}
              </div>
              {taskSchedules &&
                canEditTitle &&
                projectId &&
                currentProject &&
                scheduleOpen && (
                  <TaskScheduleDialog
                    open
                    onClose={() => setScheduleOpen(false)}
                    projectId={projectId}
                    task={task}
                    project={currentProject}
                    onSaved={(saved) => {
                      setTask((prev) => (prev ? { ...prev, ...saved } : prev))
                      addToast(t('tasks.schedule.saved'), 'success')
                    }}
                    onError={(error) => {
                      logger.error('Failed to save the task schedule', error)
                      addToast(t('tasks.schedule.saveFailed'), 'error')
                    }}
                  />
                )}

              {/* Task Data Display */}
              <div className="mb-6">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('tasks.detail.taskData')}
                  </h3>
                  {user?.is_superadmin && !isEditing && (
                    <div className="flex flex-wrap items-center gap-2">
                      {TaskStructuredEditor && task && (
                        <span data-testid="task-structured-editor">
                          <TaskStructuredEditor
                            projectId={projectId}
                            task={task}
                            canEdit
                            onSaved={(data: any) =>
                              setTask({ ...(task as any), data })
                            }
                          />
                        </span>
                      )}
                      <Button
                        variant="outline"
                        onClick={handleStartEdit}
                        className="flex items-center gap-1"
                      >
                        <PencilIcon className="h-4 w-4" />
                        {t('tasks.detail.edit')}
                      </Button>
                    </div>
                  )}
                  {isEditing && (
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        variant="primary"
                        onClick={handleSaveEdit}
                        disabled={isSaving}
                        className="flex items-center gap-1"
                      >
                        <CheckIcon className="h-4 w-4" />
                        {isSaving
                          ? t('tasks.detail.saving')
                          : t('tasks.detail.save')}
                      </Button>
                      <Button
                        variant="outline"
                        onClick={handleCancelEdit}
                        disabled={isSaving}
                        className="flex items-center gap-1"
                      >
                        <XMarkIcon className="h-4 w-4" />
                        {t('tasks.detail.cancel')}
                      </Button>
                    </div>
                  )}
                </div>
                {isEditing ? (
                  <div>
                    <Textarea
                      value={editedData}
                      onChange={(e) => setEditedData(e.target.value)}
                      rows={10}
                      className="font-mono"
                      placeholder={t('tasks.detail.editDataPlaceholder')}
                    />
                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                      {t('tasks.detail.editHelpText')}
                    </p>
                  </div>
                ) : (
                  <div className="rounded-lg bg-zinc-50 p-4 dark:bg-zinc-800">
                    <pre className="text-sm wrap-anywhere whitespace-pre-wrap text-zinc-900 dark:text-white">
                      {JSON.stringify((task as any).data, null, 2)}
                    </pre>
                  </div>
                )}
              </div>

              {/* Task Status */}
              <div className="mb-6 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="text-sm text-zinc-600 dark:text-zinc-400">
                    {t('tasks.detail.status')}:{' '}
                  </span>
                  <span
                    className={`inline-flex items-center rounded-md px-2 py-1 text-xs font-medium ${
                      task.is_labeled
                        ? 'bg-emerald-50 text-emerald-700 ring-1 ring-emerald-600/20 ring-inset dark:bg-emerald-400/10 dark:text-emerald-400 dark:ring-emerald-400/30'
                        : 'bg-amber-50 text-amber-700 ring-1 ring-amber-600/20 ring-inset dark:bg-amber-400/10 dark:text-amber-400 dark:ring-amber-400/30'
                    }`}
                  >
                    {task.is_labeled
                      ? t('tasks.detail.labeled')
                      : t('tasks.detail.unlabeled')}
                  </span>
                </div>

                <div className="text-sm text-zinc-600 dark:text-zinc-400">
                  <span>
                    {t('tasks.detail.annotations')}: {task.total_annotations}
                  </span>
                  <span className="mx-2">•</span>
                  <span>
                    {t('tasks.detail.generations')}: {task.total_generations}
                  </span>
                </div>
              </div>

              {/* Action Buttons */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Button
                  variant="primary"
                  onClick={() => router.push(`/projects/${projectId}/label`)}
                >
                  {t('tasks.detail.startLabeling')}
                </Button>

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="outline"
                    onClick={loadAnnotations}
                    disabled={
                      loadingAnnotations ||
                      !task ||
                      task.total_annotations === 0
                    }
                  >
                    {loadingAnnotations
                      ? t('tasks.detail.loading')
                      : t('tasks.detail.viewAnnotations')}
                  </Button>
                  {currentProject?.show_skip_button !== false && (
                    <Button variant="outline">
                      {t('tasks.detail.skipTask')}
                    </Button>
                  )}
                </div>
              </div>
            </Card>

            {/* Annotations Section (if any) */}
            {task.total_annotations > 0 && (
              <Card className="mt-6 p-4 sm:p-6">
                <h3 className="mb-4 text-lg font-semibold text-zinc-900 dark:text-white">
                  {t('tasks.detail.existingAnnotations')}
                </h3>
                <p className="text-sm text-zinc-600 dark:text-zinc-400">
                  {t('tasks.detail.annotationCount', {
                    count: task.total_annotations,
                  })}
                </p>
                {/* TODO: Load and display actual annotations */}
              </Card>
            )}
          </div>
        </div>
      </div>
    </ProtectedRoute>
  )
}
