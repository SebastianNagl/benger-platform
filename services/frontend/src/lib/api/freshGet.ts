/**
 * A GET that bypasses the platform apiClient's 30 s response cache.
 *
 * Pollers (rubric job status, synthetic generation status, the own-review
 * read while a grading is pending) re-read the same path every few seconds;
 * served from the cache they would report the first answer for half a
 * minute. Idiom from studentAPI.getDiscoverability: flush the path, then
 * read it.
 */

import apiClient from '@/lib/api'

export async function freshGet<T = unknown>(path: string): Promise<T> {
  ;(
    apiClient as { invalidateCache?: (pattern: string) => void }
  ).invalidateCache?.(path)
  return apiClient.get(path)
}
