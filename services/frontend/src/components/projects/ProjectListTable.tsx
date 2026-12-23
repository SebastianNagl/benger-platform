/**
 * ProjectListTable component - Table-based project list following BenGer styling
 */

import { ProjectBulkActions } from '@/components/projects/ProjectBulkActions'
import {
  PRIVATE_IMPORT_TARGET,
  ProjectImportTargetDialog,
} from '@/components/projects/ProjectImportTargetDialog'
import { TableCheckbox } from '@/components/projects/TableCheckbox'
import { WizardDraftHint } from '@/components/projects/wizard/WizardDraftHint'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { FilterToolbar } from '@/components/shared/FilterToolbar'
import {
  LOCKED_ENTRY_CLASS,
  LockedBadge,
} from '@/components/shared/LockedBadge'
import { Pagination } from '@/components/shared/Pagination'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useToast } from '@/components/shared/Toast'
import { ToggleSwitch } from '@/components/shared/ToggleSwitch'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useProgress } from '@/contexts/ProgressContext'
import { useConfirm } from '@/hooks/useDialogs'
import {
  DEFAULT_PROJECT_LIST_FILTERS,
  isDefaultProjectListFilters,
  useProjectListFilters,
  type ProjectSortField,
  type ProjectSortOrder,
} from '@/hooks/useProjectListFilters'
import { projectsAPI } from '@/lib/api/projects'
import { useSlot } from '@/lib/extensions/slots'
import { dateFnsLocale, formatDecimal, intlTag } from '@/lib/i18n/locales'
import { repeatedImport } from '@/lib/import/repeatedImport'
import { canCreateInOrganization } from '@/lib/permissions/groupScope'
import { projectIcon } from '@/lib/projectKind'
import { formatDateTime } from '@/lib/reports/format'
import { useProjectStore } from '@/stores/projectStore'
import { Project } from '@/types/labelStudio'
import { canCreateProjects } from '@/utils/permissions'
import { computeWindowState, windowStateLabel } from '@/utils/projectWindow'
import { Menu } from '@headlessui/react'
import {
  ArchiveBoxIcon,
  ArrowUturnLeftIcon,
  ChevronDownIcon,
  ChevronUpIcon,
  ClockIcon,
  CloudArrowUpIcon,
  FolderIcon,
  GlobeAltIcon,
  MagnifyingGlassIcon,
  PlusIcon,
  PresentationChartLineIcon,
  RectangleStackIcon,
  ScaleIcon,
  TrashIcon,
  UserGroupIcon,
} from '@heroicons/react/24/outline'
import { formatDistanceToNow } from 'date-fns'
import { useRouter } from 'next/navigation'
import { useEffect, useMemo, useRef, useState } from 'react'

type SortField = ProjectSortField
type SortOrder = ProjectSortOrder

// Code the project importer puts in the job error when the file is a
// Projektdaten task export (services/shared/import_stream.py).
const TASK_EXPORT_NOT_PROJECT_CODE = 'task_export_not_project'

// What the create-new import reads: a full project export as JSON or NDJSON,
// gzipped (the async "ndjson_gz" export) or the .zip of the bulk export.
const IMPORT_EXTENSIONS = ['.json', '.ndjson', '.gz', '.zip']

interface ProjectListTableProps {
  /** Show only archived projects and enable unarchive functionality */
  showArchivedOnly?: boolean
  /**
   * Superadmin view of soft-deleted projects (migration 093): rows open the
   * project like any other list, and each row offers restore and the
   * permanent delete instead of the labeling shortcut.
   */
  showDeletedOnly?: boolean
}

export function ProjectListTable({
  showArchivedOnly = false,
  showDeletedOnly = false,
}: ProjectListTableProps) {
  const router = useRouter()
  const { addToast } = useToast()
  const { startProgress, completeProgress } = useProgress()
  const confirm = useConfirm()
  const { t, locale } = useI18n()
  const { user, organizations } = useAuth()
  const {
    projects,
    loading,
    fetchProjects,
    setSearchQuery,
    searchQuery,
    currentPage,
    pageSize,
    totalProjects,
    totalPages,
    setCurrentPage,
    setPageSize,
  } = useProjectStore()

  // Search, sort and the private-projects scope, restored per user and
  // shared by the active, archived and deleted lists, so they survive
  // opening a project and coming back. Nothing is fetched until they are
  // restored (`filtersReady`): the toolbar, its active-filter
  // dot and the request must all come from these same values.
  const {
    filters,
    ready: filtersReady,
    setFilters,
  } = useProjectListFilters(user?.id)
  const { sortField, sortOrder, search: localSearchQuery } = filters
  const setSortField = (sortField: SortField) => setFilters({ sortField })
  const setSortOrder = (sortOrder: SortOrder) => setFilters({ sortOrder })
  const setLocalSearchQuery = (search: string) => setFilters({ search })
  // Superadmin-only opt-in to broaden the response to every other user's
  // private projects. Default OFF (narrow view). Only a superadmin sees the
  // toggle, and the deleted view has none, so a stored value counts only
  // where the toggle is shown: the indicator never marks, and "clear all"
  // never clears, a filter the user cannot see.
  const showsPrivateToggle = Boolean(user?.is_superadmin) && !showDeletedOnly
  const includeAllPrivate = showsPrivateToggle && filters.includeAllPrivate
  const persistIncludeAllPrivate = (next: boolean) =>
    setFilters({ includeAllPrivate: next })
  const [selectedProjects, setSelectedProjects] = useState<Set<string>>(
    new Set(),
  )
  const fileInputRef = useRef<HTMLInputElement>(null)
  // Where a create-new import lands, asked before the file picker opens (the
  // way the wizard names its target): the orgs the user may create in, plus
  // private. The only such org is preselected; with none the dialog is skipped.
  // An org counts when the org role or one of the user's group roles there
  // allows creating projects; the dialog then offers the eligible groups.
  const importTargetOrgs = useMemo(
    () =>
      (organizations ?? [])
        .filter(canCreateInOrganization)
        .map((o) => ({ id: o.id, name: o.name, role: o.role })),
    [organizations],
  )
  const [importTargetOpen, setImportTargetOpen] = useState(false)
  const [importTarget, setImportTarget] = useState<string | null>(null)
  // Group of the target org the imported project is scoped to (null =
  // org-wide).
  const [importGroupId, setImportGroupId] = useState<string | null>(null)
  const openImport = () => {
    setImportGroupId(null)
    if (importTargetOrgs.length === 0) {
      setImportTarget(PRIVATE_IMPORT_TARGET)
      fileInputRef.current?.click()
      return
    }
    setImportTarget(
      importTargetOrgs.length === 1 ? importTargetOrgs[0].id : null,
    )
    setImportTargetOpen(true)
  }
  const confirmImportTarget = () => {
    setImportTargetOpen(false)
    fileInputRef.current?.click()
  }
  // Extended "Entdecken": browse listed share links / catalog projects you
  // do not have access to yet. Rendered as a modal; absent in community.
  const ProjectDiscoverModal = useSlot('ProjectDiscoverModal')
  const [discoverOpen, setDiscoverOpen] = useState(false)

  // Check if user has permissions to create/modify projects
  const userCanCreateProjects = canCreateProjects(user)
  // Bulk selection serves the active and archived lists; the deleted view
  // acts per row.
  const canSelect = userCanCreateProjects && !showDeletedOnly

  // Clear the selection when the rows shown change (another page, search or
  // scope): a bulk action must never act on a project no longer listed.
  useEffect(() => {
    setSelectedProjects(new Set())
  }, [currentPage, searchQuery, includeAllPrivate])

  // Hand the search to the store, which sends it with the request: a
  // restored search at once, so the first fetch already carries it, and
  // typing after a 300 ms pause.
  const searchRestoredRef = useRef(false)
  useEffect(() => {
    if (!filtersReady) {
      // Another user: hand their restored search over at once too.
      searchRestoredRef.current = false
      return
    }
    if (!searchRestoredRef.current) {
      searchRestoredRef.current = true
      if (searchQuery !== localSearchQuery) setSearchQuery(localSearchQuery)
      return
    }
    const delayDebounceFn = setTimeout(() => {
      setSearchQuery(localSearchQuery)
    }, 300)

    return () => clearTimeout(delayDebounceFn)
    // `searchQuery` is read once, at the restore; a store update must not
    // restart the debounce of what the user types.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtersReady, localSearchQuery, setSearchQuery])

  // The store's search matches the search box: the filters are restored and
  // no typed change is waiting for its debounce. The list is fetched only
  // then, so it never shows results for a search the box no longer holds.
  const searchSettled = filtersReady && searchQuery === localSearchQuery

  // Single fetch effect — collapses what used to be two effects that both
  // fired on mount (one for archive/private toggles, one for search). The
  // duplicate caused a back-to-back pair of `/api/projects` requests every
  // time the page loaded; one effect with the union of deps does the same
  // job without the second round-trip.
  useEffect(() => {
    if (!searchSettled) return
    fetchProjects(
      undefined,
      undefined,
      showArchivedOnly,
      includeAllPrivate,
      showDeletedOnly,
      searchQuery,
      // Exams and decks that open later, as locked rows.
      true,
    )
  }, [
    fetchProjects,
    searchSettled,
    searchQuery,
    showArchivedOnly,
    includeAllPrivate,
    showDeletedOnly,
  ])

  // Re-fetch the current view with its own scope after a row action.
  const refetch = () =>
    fetchProjects(
      undefined,
      undefined,
      showArchivedOnly,
      includeAllPrivate,
      showDeletedOnly,
      searchQuery,
      // Exams and decks that open later, as locked rows.
      true,
    )

  const [busyId, setBusyId] = useState<string | null>(null)
  // Progress (0-100) of the running purge of row `busyId`; a large project
  // takes minutes.
  const [purgeProgress, setPurgeProgress] = useState<number | null>(null)

  const handleRestore = async (project: Project) => {
    setBusyId(project.id)
    try {
      await projectsAPI.restoreProject(project.id)
      addToast(t('projects.deleted.restored'), 'success')
      await refetch()
    } catch (err: any) {
      addToast(err?.message || t('common.error'), 'error')
    } finally {
      setBusyId(null)
    }
  }

  const handlePurge = async (project: Project) => {
    const ok = await confirm({
      title: t('projects.deleted.purge'),
      message: t('projects.deleted.purgeConfirm', { title: project.title }),
      variant: 'danger',
      confirmText: t('projects.deleted.purge'),
      confirmButtonVariant: 'filled',
    })
    if (!ok) return
    setBusyId(project.id)
    try {
      await projectsAPI.purgeProject(project.id, {
        onStatus: (status) => setPurgeProgress(status.progress),
      })
      addToast(t('projects.deleted.purged'), 'success')
      await refetch()
    } catch (err: any) {
      addToast(err?.message || t('common.error'), 'error')
    } finally {
      setBusyId(null)
      setPurgeProgress(null)
    }
  }

  const handleSort = (field: SortField) => {
    if (sortField === field) {
      setSortOrder(sortOrder === 'asc' ? 'desc' : 'asc')
    } else {
      setSortField(field)
      setSortOrder('asc')
    }
  }

  const getProgress = (project: Project) => {
    // Use server-calculated progress_percentage if available (Issue #257)
    if (project.progress_percentage !== undefined) {
      return Math.round(project.progress_percentage)
    }
    // Fallback to old calculation for backward compatibility, capped at 100%
    const taskCount = project.task_count ?? 0
    const annotationCount = project.annotation_count ?? 0
    return taskCount > 0
      ? Math.min(100, Math.round((annotationCount / taskCount) * 100))
      : 0
  }

  // Handle project selection
  const handleSelectProject = (projectId: string) => {
    setSelectedProjects((prev) => {
      const newSet = new Set(prev)
      if (newSet.has(projectId)) {
        newSet.delete(projectId)
      } else {
        newSet.add(projectId)
      }
      return newSet
    })
  }

  const handleSelectAll = (checked: boolean) => {
    const currentPageProjectIds = selectableProjects.map((p) => p.id)

    if (checked) {
      // Select all projects on the current page
      setSelectedProjects((prev) => {
        const newSet = new Set(prev)
        currentPageProjectIds.forEach((id) => newSet.add(id))
        return newSet
      })
    } else {
      // Deselect all projects on the current page
      setSelectedProjects((prev) => {
        const newSet = new Set(prev)
        currentPageProjectIds.forEach((id) => newSet.delete(id))
        return newSet
      })
    }
  }

  // Bulk operation handlers
  const handleBulkDelete = async () => {
    if (selectedProjects.size === 0) return

    const confirmed = await confirm({
      title: t('projects.list.deleteProjectsTitle'),
      message: t('projects.list.deleteProjectsMessage', {
        count: selectedProjects.size,
      }),
      confirmText: t('projects.list.delete'),
      variant: 'danger',
    })
    if (!confirmed) return

    try {
      const projectIds = Array.from(selectedProjects)
      const result = await projectsAPI.bulkDeleteProjects(projectIds)

      if (result.deleted === 0) {
        addToast(t('projects.list.noProjectsDeleted'), 'warning')
      } else if (result.deleted < projectIds.length) {
        addToast(
          t('projects.list.partialDeleteWarning', {
            deleted: result.deleted,
            total: projectIds.length,
          }),
          'warning',
        )
      } else {
        addToast(
          t('toasts.projects.deleted', { count: result.deleted }),
          'success',
        )
      }

      setSelectedProjects(new Set())
      // Refresh projects list immediately after deletion completes with correct filter
      await refetch()
    } catch (error) {
      console.error('Failed to delete projects:', error)
      addToast(t('toasts.projects.deleteFailed'), 'error')
    }
  }

  const handleBulkExport = async (fullExport: boolean = false) => {
    if (selectedProjects.size === 0) return

    const loadingMessage = fullExport
      ? t('projects.list.exportingFullProjects', {
          count: selectedProjects.size,
        })
      : t('projects.list.exportingProjectData', {
          count: selectedProjects.size,
        })
    // Multi-project bulk export is a single synchronous request that returns the
    // whole archive as one blob — there's no per-step progress signal, so the bar
    // stays indeterminate until the download resolves (completeProgress then flips
    // it to a filled ✓/✗).
    const progressId = `bulk-export-projects-${Date.now()}`

    try {
      const projectIds = Array.from(selectedProjects)
      startProgress(progressId, loadingMessage, { indeterminate: true })

      const startTime = Date.now()
      const blob = fullExport
        ? await projectsAPI.bulkExportFullProjects(projectIds)
        : await projectsAPI.bulkExportProjects(projectIds, 'json', true)

      const exportTime = formatDecimal(
        (Date.now() - startTime) / 1000,
        locale,
        1,
      )

      // Validate that we received a proper Blob
      if (!blob || !(blob instanceof Blob)) {
        throw new Error(
          `Invalid response from server: expected Blob, got ${typeof blob}. ${
            blob ? `Response: ${JSON.stringify(blob).substring(0, 100)}...` : ''
          }`,
        )
      }

      // Check if the blob has a reasonable size (not just an error message)
      if (blob.size === 0) {
        throw new Error(t('projects.list.emptyExportFile'))
      }

      // Download the exported file
      const url = window.URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.style.display = 'none'
      a.href = url
      const dateStr = new Date().toISOString().split('T')[0]
      a.download = fullExport
        ? `benger-projects-full-${dateStr}.zip`
        : `projects-export-${dateStr}.json`
      document.body.appendChild(a)
      a.click()
      window.URL.revokeObjectURL(url)
      document.body.removeChild(a)

      completeProgress(progressId, 'success')

      // Success notification with timing (with normal duration)
      addToast(
        fullExport
          ? t('projects.list.exportFullSuccess', {
              count: selectedProjects.size,
              time: exportTime,
            })
          : t('projects.list.exportSuccess', {
              count: selectedProjects.size,
              time: exportTime,
            }),
        'success',
        5000, // Auto-dismiss after 5 seconds
      )
      setSelectedProjects(new Set())
    } catch (error) {
      console.error('Failed to export projects:', error)

      completeProgress(progressId, 'error')
      addToast(
        t('projects.list.exportFailed', {
          error:
            error instanceof Error
              ? error.message
              : t('projects.list.unknownError'),
        }),
        'error',
      )
    }
  }

  // Full export of each selected project through the async job flow: the
  // worker streams it to object storage and the browser downloads it from a
  // presigned URL, so a large project never passes through the API or a
  // browser Blob. NDJSON gzip is the format to move a benchmark project.
  const handleAsyncExport = async (format: 'ndjson_gz' | 'comprehensive') => {
    if (selectedProjects.size === 0) return
    const projectIds = Array.from(selectedProjects)
    const progressId = `async-export-projects-${Date.now()}`
    startProgress(
      progressId,
      t('projects.list.exportingFullProjects', { count: projectIds.length }),
      { indeterminate: true },
    )
    try {
      for (const projectId of projectIds) {
        await projectsAPI.runProjectExportJob(projectId, format)
      }
      completeProgress(progressId, 'success')
      addToast(
        t('projects.list.asyncExportSuccess', { count: projectIds.length }),
        'success',
        5000,
      )
      setSelectedProjects(new Set())
    } catch (error) {
      console.error('Failed to export projects:', error)
      completeProgress(progressId, 'error')
      addToast(
        t('projects.list.exportFailed', {
          error:
            error instanceof Error
              ? error.message
              : t('projects.list.unknownError'),
        }),
        'error',
      )
    }
  }

  const handleImportProject = async (
    event: React.ChangeEvent<HTMLInputElement>,
  ) => {
    const file = event.target.files?.[0]
    if (!file) return

    if (
      !IMPORT_EXTENSIONS.some((ext) => file.name.toLowerCase().endsWith(ext))
    ) {
      addToast(t('toasts.projects.selectJsonOrZip'), 'error')
      return
    }

    // Show file size for user awareness
    const fileSizeMB = formatDecimal(file.size / (1024 * 1024), locale, 2)

    try {
      addToast(
        t('projects.list.importingProject', {
          filename: file.name,
          size: fileSizeMB,
        }),
        'info',
      )

      const startTime = Date.now()
      // Async job flow: the file uploads straight to object storage via a
      // presigned URL, a worker stream-imports it (creating the project), and we
      // poll to completion. Keeps the multi-GB import off the API request path.
      const importOrgId =
        importTarget && importTarget !== PRIVATE_IMPORT_TARGET
          ? importTarget
          : null
      const job = await projectsAPI.runProjectImportJob(file, undefined, {
        organizationId: importOrgId,
        // Only a group-scoped import names the group (next to its org).
        ...(importOrgId && importGroupId
          ? { organizationGroupId: importGroupId }
          : {}),
      })
      const importTime = formatDecimal(
        (Date.now() - startTime) / 1000,
        locale,
        1,
      )

      const result = job.result || {}
      const counts = result.statistics?.imported_counts
      const statsMessage = counts
        ? t('projects.list.importStats', {
            tasks: counts.tasks || 0,
            annotations: counts.annotations || 0,
            generations: counts.generations || 0,
            evaluations: counts.evaluations || 0,
            rows: counts.task_evaluations || 0,
          })
        : ''

      // A file this user already imported the same way is a no-op on the
      // server: no new project, the earlier one is opened below.
      const repeated = repeatedImport(job)
      if (repeated) {
        addToast(
          t('projects.list.importAlreadyImported', {
            title: result.project_title || '',
            date: formatDateTime(repeated.completedAt, locale),
          }),
          'info',
        )
      } else {
        addToast(
          t('projects.list.importSuccess', {
            title: result.project_title || '',
            stats: statsMessage,
            time: importTime,
          }),
          'success',
        )
      }

      // The job completes even when answers could not be stored (authors the
      // deployment does not know collapse onto the importer, who may hold
      // one active answer per task). Say so instead of a bare success.
      const skippedAnnotations =
        result.statistics?.skipped_counts?.annotations || 0
      if (skippedAnnotations > 0) {
        addToast(
          t('projects.list.importSkippedAnnotations', {
            count: skippedAnnotations,
          }),
          'warning',
        )
      }
      const skippedSchedules =
        result.statistics?.skipped_task_schedules?.length || 0
      if (skippedSchedules > 0) {
        addToast(
          t('projects.list.importSkippedTaskSchedules', {
            count: skippedSchedules,
          }),
          'warning',
        )
      }

      // Clear file input
      if (fileInputRef.current) {
        fileInputRef.current.value = ''
      }

      // Refresh projects list
      await refetch()

      // Navigate to the imported project (worker back-fills the created id).
      const projectId = job.project_id || result.project_id
      if (projectId) {
        router.push(result.project_url || `/projects/${projectId}`)
      }
    } catch (error) {
      console.error('Failed to import project:', error)

      // Provide specific error message if available
      let errorMessage = t('projects.list.importFailed')
      if (error instanceof Error) {
        // Stable code from the importer: a Projektdaten task export was
        // uploaded here instead of a project export.
        if (error.message.includes(TASK_EXPORT_NOT_PROJECT_CODE)) {
          errorMessage = t('projects.list.taskExportNotProject')
        } else if (error.message.includes('JSON')) {
          errorMessage = t('projects.list.invalidJsonFormat')
        } else if (error.message.includes('format_version')) {
          errorMessage = t('projects.list.unsupportedFileFormat')
        } else if (error.message.includes('required')) {
          errorMessage = t('projects.list.missingRequiredFields')
        } else {
          errorMessage = error.message
        }
      }

      addToast(errorMessage, 'error')

      // Clear file input on error
      if (fileInputRef.current) {
        fileInputRef.current.value = ''
      }
    }
  }

  const handleBulkArchive = async () => {
    if (selectedProjects.size === 0) return

    const confirmed = await confirm({
      title: t('projects.bulkActions.archiveTitle'),
      message: t('projects.bulkActions.archiveMessage').replace(
        '{count}',
        selectedProjects.size.toString(),
      ),
      confirmText: t('projects.bulkActions.archive'),
      variant: 'warning',
    })
    if (!confirmed) return

    try {
      const projectIds = Array.from(selectedProjects)
      const result = await projectsAPI.bulkArchiveProjects(projectIds)
      addToast(
        t('projects.bulkActions.archiveSuccess').replace(
          '{count}',
          result.archived.toString(),
        ),
        'success',
      )
      setSelectedProjects(new Set())
      // Refresh projects list immediately after operation completes with correct filter
      await refetch()
    } catch (error) {
      console.error('Failed to archive projects:', error)
      addToast(t('toasts.projects.archiveFailed'), 'error')
    }
  }

  const handleBulkUnarchive = async () => {
    if (selectedProjects.size === 0) return

    const confirmed = await confirm({
      title: t('projects.bulkActions.unarchiveTitle'),
      message: t('projects.bulkActions.unarchiveMessage').replace(
        '{count}',
        selectedProjects.size.toString(),
      ),
      confirmText: t('projects.bulkActions.unarchive'),
      variant: 'info',
    })
    if (!confirmed) return

    try {
      const projectIds = Array.from(selectedProjects)
      const result = await projectsAPI.bulkUnarchiveProjects(projectIds)
      addToast(
        t('projects.bulkActions.unarchiveSuccess').replace(
          '{count}',
          result.unarchived.toString(),
        ),
        'success',
      )
      setSelectedProjects(new Set())
      // Refresh projects list immediately after operation completes with correct filter
      await refetch()
    } catch (error) {
      console.error('Failed to unarchive projects:', error)
      addToast(t('toasts.projects.unarchiveFailed'), 'error')
    }
  }

  // The backend filters by search + archive status, but the project store is
  // shared with the archived view and persists across SPA navigation. Filter by
  // archive status here too so a stale or in-flight store (e.g. the archived
  // list still loaded from a previous visit) never flashes archived rows on the
  // active page — or active rows on the archived page — before the fetch
  // resolves. Only an *explicit* mismatch is dropped (is_archived is a
  // non-nullable boolean in real data), so this filters nothing in steady state.
  // Comma-joined names of the orgs a project is attached to; empty for a
  // private project. The list is the union across the user's memberships,
  // so the column is what tells the rows apart.
  const organizationNames = (project: Project): string =>
    (project.organizations ?? []).map((o) => o.name).join(', ')

  // The date column: when the project was created, or in the deleted view
  // when it was deleted.
  const listDate = (project: Project): string =>
    (showDeletedOnly && project.deleted_at) || project.created_at

  // Deleted rows get the same guard: a project opened from the deleted view
  // lands in the shared store (fetchProject), so the active and archived
  // lists drop deleted rows and the deleted list keeps only them.
  const sortedProjects = [...(projects || [])]
    .filter((p) =>
      showDeletedOnly
        ? Boolean(p.deleted_at)
        : !p.deleted_at &&
          (showArchivedOnly ? p.is_archived !== false : p.is_archived !== true),
    )
    .sort((a, b) => {
      let aValue: any
      let bValue: any

      switch (sortField) {
        case 'title':
          aValue = a.title.toLowerCase()
          bValue = b.title.toLowerCase()
          break
        case 'organization':
          aValue = organizationNames(a).toLowerCase()
          bValue = organizationNames(b).toLowerCase()
          break
        case 'created_at':
          aValue = new Date(listDate(a)).getTime()
          bValue = new Date(listDate(b)).getTime()
          break
        case 'task_count':
          aValue = a.task_count
          bValue = b.task_count
          break
        case 'progress':
          aValue = getProgress(a)
          bValue = getProgress(b)
          break
      }

      if (sortOrder === 'asc') {
        return aValue > bValue ? 1 : -1
      } else {
        return aValue < bValue ? 1 : -1
      }
    })

  // Locked rows (not open to the caller yet) are never selected.
  const selectableProjects = sortedProjects.filter((p) => !p.locked)

  const SortIcon = ({ field }: { field: SortField }) => {
    if (sortField !== field) {
      return <div className="h-4 w-4" />
    }
    return sortOrder === 'asc' ? (
      <ChevronUpIcon className="h-4 w-4" />
    ) : (
      <ChevronDownIcon className="h-4 w-4" />
    )
  }

  // Spinner while loading (or before the first fetch, until the filters are
  // restored) unless rows of THIS view are already there: the store may
  // still hold the previous view's rows (archived, deleted), which the filter
  // above drops, and an empty table would claim "no projects".
  if ((loading || !filtersReady) && sortedProjects.length === 0) {
    return (
      <div className="flex min-h-[400px] items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-2 border-zinc-300 border-t-emerald-500 dark:border-zinc-600 dark:border-t-emerald-400"></div>
      </div>
    )
  }

  return (
    <div>
      {/* Header */}
      <div className="mb-8">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h1 className="text-3xl font-bold tracking-tight text-zinc-900 dark:text-white">
              {showDeletedOnly
                ? t('projects.deleted.title')
                : showArchivedOnly
                  ? t('projects.archivedTitle')
                  : t('projects.title')}
            </h1>
            {showDeletedOnly && (
              <p className="mt-2 text-zinc-600 dark:text-zinc-400">
                {t('projects.deleted.subtitle')}
              </p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {/* Actions over the selected rows, in the page's button row. It
                stays in place, disabled while nothing is selected, so
                selecting a row never moves the layout. */}
            {canSelect && (
              <ProjectBulkActions
                selectedCount={selectedProjects.size}
                onDelete={handleBulkDelete}
                onFullExport={() => handleBulkExport(true)}
                onAsyncExport={handleAsyncExport}
                onArchive={showArchivedOnly ? undefined : handleBulkArchive}
                onUnarchive={showArchivedOnly ? handleBulkUnarchive : undefined}
                isArchivedContext={showArchivedOnly}
              />
            )}
            {(showArchivedOnly || showDeletedOnly) && userCanCreateProjects && (
              <Button
                onClick={() => router.push('/projects')}
                variant="outline"
                data-testid="projects-active-button"
              >
                <FolderIcon className="h-4 w-4" />
                {t('projects.activeProjects')}
              </Button>
            )}
            {!showArchivedOnly && !showDeletedOnly && userCanCreateProjects && (
              <Button
                onClick={() => router.push('/projects/create')}
                variant="filled"
                data-testid="projects-create-button"
              >
                <PlusIcon className="h-4 w-4" />
                {t('projects.newProject')}
              </Button>
            )}
            {!showArchivedOnly &&
              !showDeletedOnly &&
              (ProjectDiscoverModal ||
                user?.is_superadmin ||
                userCanCreateProjects) && (
                <Menu as="div" className="relative inline-block text-left">
                  <Menu.Button
                    as={Button}
                    variant="outline"
                    data-testid="projects-more-button"
                  >
                    {t('projects.more')}
                    <ChevronDownIcon className="h-4 w-4" />
                  </Menu.Button>
                  <Menu.Items className="absolute right-0 z-10 mt-2 w-56 origin-top-right rounded-lg bg-white p-1 shadow-lg ring-1 ring-black/5 transition duration-100 ease-out focus:outline-none data-closed:scale-95 data-closed:transform data-closed:opacity-0 dark:bg-zinc-900">
                    {ProjectDiscoverModal && (
                      <Menu.Item>
                        {({ active }) => (
                          <button
                            className={`${
                              active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                            } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                            onClick={() => setDiscoverOpen(true)}
                            data-testid="projects-discover-button"
                          >
                            <MagnifyingGlassIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                            {t('projects.discover')}
                          </button>
                        )}
                      </Menu.Item>
                    )}
                    {user?.is_superadmin && (
                      <Menu.Item>
                        {({ active }) => (
                          <button
                            className={`${
                              active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                            } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                            onClick={() => router.push('/projects/deleted')}
                            data-testid="projects-deleted-button"
                          >
                            <TrashIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                            {t('projects.deleted.title')}
                          </button>
                        )}
                      </Menu.Item>
                    )}
                    {userCanCreateProjects && (
                      <Menu.Item>
                        {({ active }) => (
                          <button
                            className={`${
                              active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                            } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                            onClick={() => router.push('/projects/archived')}
                            data-testid="projects-archived-button"
                          >
                            <ArchiveBoxIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                            {t('projects.archived')}
                          </button>
                        )}
                      </Menu.Item>
                    )}
                    {userCanCreateProjects && (
                      <Menu.Item>
                        {({ active }) => (
                          <button
                            className={`${
                              active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                            } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                            onClick={openImport}
                            data-testid="projects-import-button"
                          >
                            <CloudArrowUpIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                            {t('projects.importProject')}
                          </button>
                        )}
                      </Menu.Item>
                    )}
                  </Menu.Items>
                </Menu>
              )}
          </div>
        </div>
      </div>

      {ProjectDiscoverModal && (
        <ProjectDiscoverModal
          isOpen={discoverOpen}
          onClose={() => setDiscoverOpen(false)}
          onJoined={(projectId: string) => {
            setDiscoverOpen(false)
            refetch()
            router.push(`/projects/${projectId}`)
          }}
        />
      )}

      {/* The caller's unfinished wizard drafts, which the list never shows */}
      {!showArchivedOnly && !showDeletedOnly && userCanCreateProjects && (
        <WizardDraftHint />
      )}

      {/* Search and Bulk Actions */}
      <div className="space-y-4">
        <FilterToolbar
          searchValue={localSearchQuery}
          onSearchChange={setLocalSearchQuery}
          searchPlaceholder={t('projects.list.searchPlaceholder')}
          searchLabel={t('common.filters.search')}
          filtersLabel={t('common.filters.filters')}
          hasActiveFilters={
            !isDefaultProjectListFilters({ ...filters, includeAllPrivate })
          }
          onClearFilters={() =>
            setFilters({
              ...DEFAULT_PROJECT_LIST_FILTERS,
              includeAllPrivate:
                !showsPrivateToggle && filters.includeAllPrivate,
            })
          }
          clearLabel={t('common.filters.clearAll')}
          rightExtras={
            <span className="text-sm text-zinc-600 dark:text-zinc-400">
              {selectedProjects.size > 0 ? (
                <span
                  className="font-medium text-zinc-900 dark:text-white"
                  data-testid="projects-selection-count"
                >
                  {t('projects.list.projectsSelected', {
                    count: selectedProjects.size,
                  })}
                </span>
              ) : (
                t('projects.list.showingResults', {
                  shown: sortedProjects.length,
                  total: totalProjects,
                })
              )}
            </span>
          }
        >
          <FilterToolbar.Field label={t('common.filters.sortBy')}>
            <Select
              value={sortField}
              onValueChange={(v) => setSortField(v as SortField)}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="title">
                  {t('projects.list.sortTitle')}
                </SelectItem>
                <SelectItem value="organization">
                  {t('projects.list.sortOrganization')}
                </SelectItem>
                <SelectItem value="created_at">
                  {t('projects.list.sortCreated')}
                </SelectItem>
                <SelectItem value="task_count">
                  {t('projects.list.sortTaskCount')}
                </SelectItem>
                <SelectItem value="progress">
                  {t('projects.list.sortProgress')}
                </SelectItem>
              </SelectContent>
            </Select>
          </FilterToolbar.Field>
          <FilterToolbar.Field label={t('common.filters.order')}>
            <Select
              value={sortOrder}
              onValueChange={(v) => setSortOrder(v as SortOrder)}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="asc">{t('common.filters.asc')}</SelectItem>
                <SelectItem value="desc">{t('common.filters.desc')}</SelectItem>
              </SelectContent>
            </Select>
          </FilterToolbar.Field>
          {showsPrivateToggle && (
            <FilterToolbar.Field label={t('projects.list.showAllPrivate')}>
              <ToggleSwitch
                enabled={includeAllPrivate}
                onChange={persistIncludeAllPrivate}
              />
            </FilterToolbar.Field>
          )}
        </FilterToolbar>
      </div>

      {/* Table */}
      {sortedProjects.some((project) => project.locked) && (
        <Alert variant="info" className="mt-6">
          <p className="text-sm" data-testid="projects-locked-hint">
            {t('shared.locked.listHint')}
          </p>
        </Alert>
      )}

      <Card className="mt-6 overflow-hidden p-0">
        <div className="overflow-x-auto">
          <table
            className="min-w-full divide-y divide-zinc-200 dark:divide-zinc-700"
            data-testid="projects-table"
          >
            <thead className="bg-zinc-50 dark:bg-zinc-800">
              <tr>
                {canSelect && (
                  <th
                    scope="col"
                    className="w-12 px-4 py-3 text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                  >
                    <TableCheckbox
                      checked={
                        selectableProjects.length > 0 &&
                        selectableProjects.every((p) =>
                          selectedProjects.has(p.id),
                        )
                      }
                      indeterminate={
                        selectableProjects.length > 0 &&
                        selectableProjects.some((p) =>
                          selectedProjects.has(p.id),
                        ) &&
                        !selectableProjects.every((p) =>
                          selectedProjects.has(p.id),
                        )
                      }
                      onChange={(checked) => handleSelectAll(checked)}
                      aria-label={t('projects.table.selectAll')}
                      data-testid="projects-table-header-checkbox"
                    />
                  </th>
                )}
                <th
                  scope="col"
                  className="min-w-48 px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  <button
                    onClick={() => handleSort('title')}
                    className="group inline-flex items-center space-x-1 hover:text-zinc-900 dark:hover:text-zinc-100"
                  >
                    <span>{t('projects.table.project')}</span>
                    <SortIcon field="title" />
                  </button>
                </th>
                <th
                  scope="col"
                  className="px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  <button
                    onClick={() => handleSort('organization')}
                    className="group inline-flex items-center space-x-1 hover:text-zinc-900 dark:hover:text-zinc-100"
                  >
                    <span>{t('projects.table.organization')}</span>
                    <SortIcon field="organization" />
                  </button>
                </th>
                <th
                  scope="col"
                  className="px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  <button
                    onClick={() => handleSort('task_count')}
                    className="group inline-flex items-center space-x-1 hover:text-zinc-900 dark:hover:text-zinc-100"
                  >
                    <span>{t('projects.table.tasks')}</span>
                    <SortIcon field="task_count" />
                  </button>
                </th>
                <th
                  scope="col"
                  className="px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  {t('projects.table.annotations')}
                </th>
                <th
                  scope="col"
                  className="px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  <button
                    onClick={() => handleSort('progress')}
                    className="group inline-flex items-center space-x-1 hover:text-zinc-900 dark:hover:text-zinc-100"
                  >
                    <span>{t('projects.table.progress')}</span>
                    <SortIcon field="progress" />
                  </button>
                </th>
                <th
                  scope="col"
                  className="px-4 py-3 text-left text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                >
                  <button
                    onClick={() => handleSort('created_at')}
                    className="group inline-flex items-center space-x-1 hover:text-zinc-900 dark:hover:text-zinc-100"
                  >
                    <span>
                      {showDeletedOnly
                        ? t('projects.deleted.deletedColumn')
                        : t('projects.list.created')}
                    </span>
                    <SortIcon field="created_at" />
                  </button>
                </th>
                {showDeletedOnly && (
                  <th
                    scope="col"
                    className="relative px-4 py-3 text-xs font-medium tracking-wider text-zinc-500 uppercase dark:text-zinc-400"
                  >
                    <span className="sr-only">
                      {t('projects.list.actions')}
                    </span>
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-200 bg-white dark:divide-zinc-700 dark:bg-zinc-900">
              {sortedProjects.length === 0 ? (
                <tr>
                  <td
                    colSpan={(canSelect ? 7 : 6) + (showDeletedOnly ? 1 : 0)}
                    className="px-6 py-12 text-center"
                  >
                    <div
                      className="text-zinc-500 dark:text-zinc-400"
                      data-testid="projects-empty-state"
                    >
                      {showDeletedOnly && !searchQuery ? (
                        <p className="text-sm" data-testid="deleted-empty">
                          {t('projects.deleted.empty')}
                        </p>
                      ) : showArchivedOnly && !searchQuery ? (
                        <p className="text-sm" data-testid="archived-empty">
                          {t('projects.noArchivedProjects')}
                        </p>
                      ) : searchQuery ? (
                        <>
                          <p className="text-sm">
                            {t('projects.noProjectsMatchFilters')}
                          </p>
                          <p className="mt-1 text-xs">
                            {t('projects.adjustFilters')}
                          </p>
                        </>
                      ) : (
                        <>
                          <p className="text-sm">{t('projects.noProjects')}</p>
                          {userCanCreateProjects && (
                            <button
                              onClick={() => router.push('/projects/create')}
                              className="mt-2 text-sm text-emerald-600 hover:text-emerald-500 dark:text-emerald-400 dark:hover:text-emerald-300"
                            >
                              {t('projects.noProjectsDescription')}
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ) : (
                sortedProjects.map((project) => {
                  const progress = getProgress(project)
                  // A project that has not opened to the caller yet: listed
                  // greyed out with its opening time, never opened from here.
                  const locked = project.locked === true
                  const openProject = locked
                    ? undefined
                    : () => router.push(`/projects/${project.id}`)
                  const cellCursor = locked ? '' : 'cursor-pointer '

                  return (
                    <tr
                      key={project.id}
                      className={
                        locked
                          ? LOCKED_ENTRY_CLASS
                          : 'transition-colors hover:bg-zinc-50 dark:hover:bg-zinc-800/50'
                      }
                      aria-disabled={locked || undefined}
                      data-testid={`projects-table-row-${project.id}`}
                    >
                      {canSelect && (
                        <td
                          className="px-4 py-3"
                          onClick={(e) => e.stopPropagation()}
                        >
                          {!locked &&
                            project.access_tier !== 'participant' &&
                            project.access_tier !== 'attempted' &&
                            project.can_administer !== false && (
                              <TableCheckbox
                                checked={selectedProjects.has(project.id)}
                                onChange={() => handleSelectProject(project.id)}
                                aria-label={t('projects.table.selectProject', {
                                  title: project.title,
                                })}
                                data-testid={`projects-table-checkbox-${project.id}`}
                              />
                            )}
                        </td>
                      )}
                      <td
                        className={`${cellCursor}px-4 py-3`}
                        onClick={openProject}
                      >
                        <div>
                          {/* One line: a long title ends in "…" at the
                              description's width, full title on hover.
                              The minmax(0,max-content) track keeps the
                              title from setting the column's minimum
                              width, so the table shrinks this column to
                              fit instead of overflowing; badges that no
                              longer fit beside the title wrap below it. */}
                          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm font-medium whitespace-nowrap text-zinc-900 dark:text-zinc-100">
                            <span className="grid min-w-0 grid-cols-[auto_minmax(0,max-content)] items-center gap-2">
                              <span
                                className="mr-0.5"
                                aria-hidden
                                data-testid={`project-icon-${project.id}`}
                              >
                                {projectIcon(project)}
                              </span>
                              <span
                                className="max-w-md truncate"
                                title={project.title}
                                data-testid={`project-title-${project.id}`}
                              >
                                {project.title}
                              </span>
                            </span>
                            {showDeletedOnly && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2.5 py-0.5 text-xs font-medium text-rose-700 dark:bg-rose-400/10 dark:text-rose-400"
                                data-testid={`project-deleted-badge-${project.id}`}
                              >
                                <TrashIcon className="h-3.5 w-3.5" />
                                {t('projects.deleted.badge')}
                              </span>
                            )}
                            {project.is_wizard_draft && (
                              <span
                                className="inline-flex items-center rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-400"
                                data-testid={`project-wizard-draft-badge-${project.id}`}
                              >
                                {t('projects.list.wizardDraftBadge')}
                              </span>
                            )}
                            {project.is_archived && !showArchivedOnly && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-400"
                                data-testid={`project-archived-badge-${project.id}`}
                              >
                                <ArchiveBoxIcon className="h-3.5 w-3.5" />
                                {t('projects.list.archivedBadge')}
                              </span>
                            )}
                            {project.is_public && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700 dark:bg-emerald-400/10 dark:text-emerald-400"
                                data-testid={`project-public-badge-${project.id}`}
                                title={t(
                                  project.public_role === 'CONTRIBUTOR'
                                    ? 'projects.list.publicContributorBadge'
                                    : 'projects.list.publicAnnotatorBadge',
                                )}
                              >
                                <GlobeAltIcon className="h-3.5 w-3.5" />
                                {project.public_role === 'CONTRIBUTOR'
                                  ? t('projects.list.publicContributorBadge')
                                  : t('projects.list.publicAnnotatorBadge')}
                              </span>
                            )}
                            {(project.access_tier === 'participant' ||
                              project.access_tier === 'attempted') && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                                data-testid={`project-participant-badge-${project.id}`}
                                title={t(
                                  `projects.list.participantVia.${
                                    project.access_tier === 'attempted'
                                      ? 'attempted'
                                      : (project.participant_via ?? 'share')
                                  }`,
                                )}
                              >
                                <UserGroupIcon className="h-3.5 w-3.5" />
                                {project.access_tier === 'attempted'
                                  ? t('projects.list.attemptedBadge')
                                  : t('projects.list.participantBadge')}
                              </span>
                            )}
                            {project.kind === 'flashcard_collection' && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-400"
                                data-testid={`project-kind-badge-${project.id}`}
                              >
                                <RectangleStackIcon className="h-3.5 w-3.5" />
                                {t('projects.list.kindDeck')}
                              </span>
                            )}
                            {project.kind === 'exam' && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-400"
                                data-testid={`project-kind-badge-${project.id}`}
                              >
                                <ScaleIcon className="h-3.5 w-3.5" />
                                {t('projects.list.kindExam')}
                              </span>
                            )}
                            {(project.analysis_count ?? 0) > 0 && (
                              <span
                                className="inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                                data-testid={`project-analyses-badge-${project.id}`}
                              >
                                <PresentationChartLineIcon className="h-3.5 w-3.5" />
                                {project.analysis_count === 1
                                  ? t('projects.list.analysesBadgeOne')
                                  : t('projects.list.analysesBadge', {
                                      count: project.analysis_count ?? 0,
                                    })}
                              </span>
                            )}
                            {locked && (
                              <LockedBadge
                                opensAt={project.opens_at}
                                data-testid={`project-locked-badge-${project.id}`}
                              />
                            )}
                            {(() => {
                              const ws = computeWindowState(
                                (project as any).window_start_at,
                                (project as any).window_end_at,
                              )
                              if (ws === 'none') return null
                              const cls =
                                ws === 'upcoming'
                                  ? 'bg-amber-50 text-amber-700 dark:bg-amber-400/10 dark:text-amber-400'
                                  : ws === 'closed'
                                    ? 'bg-zinc-100 text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300'
                                    : 'bg-emerald-50 text-emerald-700 dark:bg-emerald-400/10 dark:text-emerald-400'
                              const label = windowStateLabel(
                                ws,
                                (project as any).window_start_at,
                                t,
                                locale,
                              )
                              return (
                                <span
                                  className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-medium ${cls}`}
                                  data-testid={`project-window-badge-${project.id}`}
                                >
                                  <ClockIcon className="h-3.5 w-3.5" />
                                  {label}
                                </span>
                              )
                            })()}
                          </div>
                          {project.description && (
                            <div className="grid grid-cols-[minmax(0,max-content)] text-sm text-zinc-500 dark:text-zinc-400">
                              <span className="max-w-md truncate">
                                {project.description}
                              </span>
                            </div>
                          )}
                        </div>
                      </td>
                      <td
                        className={`${cellCursor}px-4 py-3 text-sm whitespace-nowrap text-zinc-700 dark:text-zinc-300`}
                        onClick={openProject}
                        data-testid={`project-organizations-${project.id}`}
                      >
                        <div className="grid grid-cols-[minmax(0,max-content)]">
                          <span
                            className="max-w-[14rem] truncate"
                            title={organizationNames(project)}
                          >
                            {organizationNames(project)}
                          </span>
                        </div>
                      </td>
                      <td
                        className={`${cellCursor}px-4 py-3 text-sm whitespace-nowrap text-zinc-900 dark:text-zinc-100`}
                        onClick={openProject}
                      >
                        {!locked && project.task_count}
                      </td>
                      <td
                        className={`${cellCursor}px-4 py-3 text-sm whitespace-nowrap text-zinc-900 dark:text-zinc-100`}
                        onClick={openProject}
                      >
                        {!locked && project.annotation_count}
                      </td>
                      <td
                        className={`${cellCursor}px-4 py-3 whitespace-nowrap`}
                        onClick={openProject}
                      >
                        {!locked && (
                          <div className="flex items-center">
                            <div className="max-w-[100px] flex-1">
                              <div className="mb-1 text-sm text-zinc-900 dark:text-zinc-100">
                                {progress}%
                              </div>
                              <div className="h-1.5 w-full rounded-full bg-zinc-200 dark:bg-zinc-700">
                                <div
                                  className="h-1.5 rounded-full bg-emerald-600 transition-all dark:bg-emerald-500"
                                  style={{
                                    width: `${Math.min(100, progress)}%`,
                                  }}
                                />
                              </div>
                            </div>
                          </div>
                        )}
                      </td>
                      <td
                        className={`${cellCursor}px-4 py-3 text-sm text-zinc-500 dark:text-zinc-400`}
                        onClick={openProject}
                      >
                        <span
                          title={new Date(listDate(project)).toLocaleString(
                            intlTag(locale),
                          )}
                        >
                          {formatDistanceToNow(new Date(listDate(project)), {
                            addSuffix: true,
                            locale: dateFnsLocale(locale),
                          })}
                        </span>
                      </td>
                      {showDeletedOnly && (
                        <td className="px-4 py-3 text-right text-sm font-medium whitespace-nowrap">
                          <div className="flex items-center justify-end gap-2">
                            <Button
                              variant="outline"
                              className="gap-1.5"
                              disabled={busyId === project.id}
                              onClick={(e) => {
                                e.stopPropagation()
                                handleRestore(project)
                              }}
                              data-testid={`deleted-restore-${project.id}`}
                            >
                              <ArrowUturnLeftIcon className="h-4 w-4" />
                              {t('projects.deleted.restore')}
                            </Button>
                            <Button
                              variant="danger"
                              className="gap-1.5"
                              disabled={busyId === project.id}
                              onClick={(e) => {
                                e.stopPropagation()
                                handlePurge(project)
                              }}
                              data-testid={`deleted-purge-${project.id}`}
                            >
                              <TrashIcon className="h-4 w-4" />
                              {busyId === project.id && purgeProgress !== null
                                ? t('projects.deleted.purging', {
                                    progress: purgeProgress,
                                  })
                                : t('projects.deleted.purge')}
                            </Button>
                          </div>
                        </td>
                      )}
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Pagination */}
      <div className="mt-6">
        <Pagination
          currentPage={currentPage}
          totalPages={totalPages}
          totalItems={totalProjects}
          pageSize={pageSize}
          onPageChange={setCurrentPage}
          onPageSizeChange={setPageSize}
          pageSizeOptions={[25, 50, 100, 200]}
        />
      </div>

      <ProjectImportTargetDialog
        isOpen={importTargetOpen}
        organizations={importTargetOrgs}
        value={importTarget}
        onChange={setImportTarget}
        groupId={importGroupId}
        onGroupChange={setImportGroupId}
        isSuperadmin={Boolean(user?.is_superadmin)}
        onConfirm={confirmImportTarget}
        onClose={() => setImportTargetOpen(false)}
      />

      {/* Hidden file input for project import */}
      <input
        ref={fileInputRef}
        type="file"
        accept={IMPORT_EXTENSIONS.join(',')}
        onChange={handleImportProject}
        style={{ display: 'none' }}
        data-testid="project-import-file-input"
      />
    </div>
  )
}
