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
 * fr "Tâche") with its number from {@link shortTaskLabel}.
 */
export function taskDisplayLabel(
  task: { id: string; inner_id?: number | null; title?: string | null },
  t: (key: string, vars?: Record<string, any>) => any,
): string {
  const title = task.title?.trim()
  if (title) return title
  return String(t('tasks.detail.taskLabel', { id: shortTaskLabel(task) }))
}

/** The title as shown: one line, trimmed, null when blank. */
export function cleanTaskTitle(
  title: string | null | undefined,
): string | null {
  if (typeof title !== 'string') return null
  const clean = title.split(/\s+/).filter(Boolean).join(' ')
  return clean || null
}

/**
 * The value of the `{n}` in "Aufgabe {n}" where a list or heading names a
 * task by its number: the number followed by the title ("3: BGB AT"), or
 * the number alone ("3") when it has none, so the number a grading sheet or
 * an import matches stays in sight. The backend builds the same label for
 * exports (`task_labels.numbered_task_label`).
 */
export function numberWithTitle(
  number: number | string | null | undefined,
  title: string | null | undefined,
): string {
  const n = number === null || number === undefined ? '' : String(number)
  const own = cleanTaskTitle(title)
  if (!own) return n
  return n ? `${n}: ${own}` : own
}
