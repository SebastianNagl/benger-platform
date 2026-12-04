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
