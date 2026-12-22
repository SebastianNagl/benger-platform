/**
 * Pending-draft flush registry: everything that holds typed text not yet
 * saved registers a flush here, so code that is about to leave the page on
 * its own (the reload after a deploy, lib/deploy/chunkLoadRecovery.ts) can
 * save it first.
 *
 * The editors' debounced markdown (markdownChangePlugin, into the
 * localStorage draft) registers itself, and so does every server draft sync
 * (useServerDraftSync). Flushes run one after the other in registration
 * order: the editors publish their text first, so the server sync after
 * them sends the latest content.
 */

'use client'

type PendingDraftFlush = () => void | Promise<unknown>

const flushes = new Set<PendingDraftFlush>()

/** Register a flush; returns the function that removes it again. */
export function registerPendingDraftFlush(
  flush: PendingDraftFlush,
): () => void {
  flushes.add(flush)
  return () => {
    flushes.delete(flush)
  }
}

/** How long a flush before a reload may take at most. */
export const PENDING_DRAFT_FLUSH_TIMEOUT_MS = 3000

/**
 * Run every registered flush. Resolves once all have finished or after
 * `timeoutMs`, whichever comes first, and never rejects: a failing flush
 * does not stop the others.
 */
export async function flushPendingDrafts(
  timeoutMs: number = PENDING_DRAFT_FLUSH_TIMEOUT_MS,
): Promise<void> {
  const all = (async () => {
    for (const flush of [...flushes]) {
      try {
        await flush()
      } catch {
        // Best effort: the localStorage draft still holds the text.
      }
    }
  })()
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, timeoutMs)
  })
  try {
    await Promise.race([all, timeout])
  } finally {
    clearTimeout(timer)
  }
}
