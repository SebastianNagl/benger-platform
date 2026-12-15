/**
 * A short, readable label for a task in breadcrumbs and headings: its number
 * in the project (`inner_id`, as the data table shows it) or, for a task
 * without one, the first eight characters of its UUID. The full UUID stays
 * available in the URL and in the task's ID line.
 */
export function shortTaskLabel(task: {
  id: string
  inner_id?: number | null
}): string {
  if (typeof task.inner_id === 'number') return String(task.inner_id)
  return task.id.slice(0, 8)
}

/** Longest title the API stores (`tasks.title`, core 2.125). */
export const TASK_TITLE_MAX_LENGTH = 200

/**
 * The name a task is shown under: its title, else "Aufgabe {n}" (en "Task",
 * fr "Tâche") with its number from {@link shortTaskLabel}. The backend's
 * `task_labels.task_label` applies the same rule to exports.
 */
export function taskDisplayLabel(
  task: { id: string; inner_id?: number | null; title?: string | null },
  t: (key: string, vars?: Record<string, any>) => any,
): string {
  const title = task.title?.trim()
  if (title) return title
  return String(t('tasks.detail.taskLabel', { id: shortTaskLabel(task) }))
}
