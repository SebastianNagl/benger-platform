/**
 * useProjectListFilters - the filters of a project list (search, sort and
 * the superadmin "show all private projects" scope), kept per user and per
 * list view in localStorage so they survive navigating into a project and
 * back, or a reload.
 *
 * The list must not fetch before `ready` is true: until the stored filters
 * are read, `filters` holds the defaults, and a fetch with them would show a
 * different list than the restored toolbar and its active-filter indicator.
 */

import { useCallback, useEffect, useRef, useState } from 'react'

export type ProjectSortField =
  'title' | 'organization' | 'created_at' | 'task_count' | 'progress'
export type ProjectSortOrder = 'asc' | 'desc'
export type ProjectListView = 'active' | 'archived' | 'deleted'

export interface ProjectListFilters {
  search: string
  sortField: ProjectSortField
  sortOrder: ProjectSortOrder
  includeAllPrivate: boolean
}

export const DEFAULT_PROJECT_LIST_FILTERS: ProjectListFilters = {
  search: '',
  sortField: 'created_at',
  sortOrder: 'desc',
  includeAllPrivate: false,
}

const SORT_FIELDS: readonly ProjectSortField[] = [
  'title',
  'organization',
  'created_at',
  'task_count',
  'progress',
]
const SORT_ORDERS: readonly ProjectSortOrder[] = ['asc', 'desc']

// The private-projects toggle was once stored alone, for every user of the
// browser. It is read as a fallback for the active and archived lists until
// the first write under the new key removes it.
export const LEGACY_INCLUDE_ALL_PRIVATE_KEY = 'projects-include-all-private'

export function projectListFiltersStorageKey(
  userId: string,
  view: ProjectListView,
): string {
  return `project-list-filters:${userId}:${view}`
}

/** Stored value -> valid filters; anything unknown falls back to the default. */
function sanitize(raw: unknown): ProjectListFilters {
  const value = (raw && typeof raw === 'object' ? raw : {}) as Record<
    string,
    unknown
  >
  return {
    search:
      typeof value.search === 'string'
        ? value.search
        : DEFAULT_PROJECT_LIST_FILTERS.search,
    sortField: SORT_FIELDS.includes(value.sortField as ProjectSortField)
      ? (value.sortField as ProjectSortField)
      : DEFAULT_PROJECT_LIST_FILTERS.sortField,
    sortOrder: SORT_ORDERS.includes(value.sortOrder as ProjectSortOrder)
      ? (value.sortOrder as ProjectSortOrder)
      : DEFAULT_PROJECT_LIST_FILTERS.sortOrder,
    includeAllPrivate: value.includeAllPrivate === true,
  }
}

export function readProjectListFilters(
  userId: string,
  view: ProjectListView,
): ProjectListFilters {
  try {
    const stored = window.localStorage.getItem(
      projectListFiltersStorageKey(userId, view),
    )
    if (stored !== null) return sanitize(JSON.parse(stored))
    if (
      view !== 'deleted' &&
      window.localStorage.getItem(LEGACY_INCLUDE_ALL_PRIVATE_KEY) === 'true'
    ) {
      return { ...DEFAULT_PROJECT_LIST_FILTERS, includeAllPrivate: true }
    }
  } catch {
    // Storage blocked (private mode, disabled site data) or a corrupt
    // entry: fall back to the defaults.
  }
  return DEFAULT_PROJECT_LIST_FILTERS
}

function writeProjectListFilters(
  userId: string,
  view: ProjectListView,
  filters: ProjectListFilters,
) {
  try {
    const key = projectListFiltersStorageKey(userId, view)
    if (isDefaultProjectListFilters(filters)) {
      window.localStorage.removeItem(key)
    } else {
      window.localStorage.setItem(key, JSON.stringify(filters))
    }
    window.localStorage.removeItem(LEGACY_INCLUDE_ALL_PRIVATE_KEY)
  } catch {
    // Persistence is a convenience; the filters still apply in this visit.
  }
}

export function isDefaultProjectListFilters(
  filters: ProjectListFilters,
): boolean {
  return (
    filters.search.trim() === '' &&
    filters.sortField === DEFAULT_PROJECT_LIST_FILTERS.sortField &&
    filters.sortOrder === DEFAULT_PROJECT_LIST_FILTERS.sortOrder &&
    !filters.includeAllPrivate
  )
}

export function useProjectListFilters(
  userId: string | undefined,
  view: ProjectListView,
) {
  const key = userId ? projectListFiltersStorageKey(userId, view) : null
  // `restoredFor` names the user/view whose stored filters `filters` holds
  // (undefined before the first read), so a user switch is not ready until
  // that user's filters are read.
  const [state, setState] = useState<{
    restoredFor: string | null | undefined
    filters: ProjectListFilters
  }>({ restoredFor: undefined, filters: DEFAULT_PROJECT_LIST_FILTERS })
  // The latest filters for the setter, which merges partial updates; kept in
  // step by the restore below and by every update.
  const filtersRef = useRef(DEFAULT_PROJECT_LIST_FILTERS)

  // Read after mount, not during render: the server render has no storage,
  // and reading it in the first client render would break hydration.
  useEffect(() => {
    const filters = userId
      ? readProjectListFilters(userId, view)
      : DEFAULT_PROJECT_LIST_FILTERS
    filtersRef.current = filters
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: hydration-safe restore from localStorage
    setState({ restoredFor: key, filters })
  }, [key, userId, view])

  const setFilters = useCallback(
    (update: Partial<ProjectListFilters>) => {
      const filters = { ...filtersRef.current, ...update }
      filtersRef.current = filters
      if (userId) writeProjectListFilters(userId, view, filters)
      setState((prev) => ({ ...prev, filters }))
    },
    [userId, view],
  )

  const resetFilters = useCallback(() => {
    setFilters(DEFAULT_PROJECT_LIST_FILTERS)
  }, [setFilters])

  return {
    filters: state.filters,
    ready: state.restoredFor === key,
    setFilters,
    resetFilters,
  }
}
