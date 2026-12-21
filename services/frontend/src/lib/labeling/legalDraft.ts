/**
 * Shared localStorage draft persistence for the legal annotation editors
 * (Loesung, Gliederung, Angabe, Notiz).
 *
 * Keys MUST be built from the DB task UUID (the `taskId` prop forwarded by
 * DynamicAnnotationInterface), never from `taskData.id`: `taskData` is the
 * task's raw data payload, and imported datasets carry non-unique ids
 * ("1", "2", …) that repeat in every project created from the same source
 * file. Keying on them leaked drafts across projects (the cross-project
 * prefill bug). The v2 prefix retired those keys.
 *
 * Keys ALSO carry the signed-in user (v3): v2 keys had no user segment, so
 * on a shared browser user B opening a fresh task inherited user A's text
 * (the editors seed from the draft first and keep it while the server value
 * is empty), and it went out in B's submission. The user id is the platform
 * session marker (`benger_last_session_user`, written by sessionManager);
 * `anon` before the first login. v2 keys are purged wholesale on first use.
 *
 * Each draft is a timestamped JSON payload with a 7-day TTL; storage
 * failures are silent.
 */

'use client'

const DRAFT_KEY_PREFIX = 'benger_legal_draft_v3_'
// Older prefixes — v2 (no user segment), pre-v2 (keyed on taskData.id) and
// the old Angabe store — purged wholesale on first use. The v3 prefix is
// checked first in runMaintenance, so the bare `benger_legal_draft_` entry
// never matches a live key.
const LEGACY_PREFIXES = [
  'benger_legal_draft_v2_',
  'benger_legal_draft_',
  'benger_angabe_draft_',
]
const SESSION_USER_KEY = 'benger_last_session_user'
const TTL_MS = 7 * 24 * 60 * 60 * 1000 // 7 days

interface StoredDraft {
  value: string
  savedAt: number
}

/** The signed-in user the platform session manager last recorded, or `anon`. */
function sessionUserId(): string {
  if (typeof window === 'undefined') return 'anon'
  try {
    return window.localStorage.getItem(SESSION_USER_KEY) || 'anon'
  } catch {
    return 'anon'
  }
}

// Read per call (not at module load): the user changes on login/logout
// while the page and its editors stay mounted.
function buildKey(taskId: string, fieldName: string): string {
  return `${DRAFT_KEY_PREFIX}${sessionUserId()}_${taskId}_${fieldName}`
}

function isStored(value: unknown): value is StoredDraft {
  if (!value || typeof value !== 'object') return false
  const v = value as Record<string, unknown>
  return typeof v.savedAt === 'number' && typeof v.value === 'string'
}

let maintenanceDone = false

/**
 * One-shot per page load: drop every legacy-prefixed key (they may hold
 * another project's content) and expired/malformed v2 entries.
 */
function runMaintenance(): void {
  if (maintenanceDone || typeof window === 'undefined') return
  maintenanceDone = true
  try {
    const now = Date.now()
    const doomed: string[] = []
    for (let i = 0; i < window.localStorage.length; i++) {
      const k = window.localStorage.key(i)
      if (!k) continue
      if (k.startsWith(DRAFT_KEY_PREFIX)) {
        try {
          const parsed = JSON.parse(window.localStorage.getItem(k) ?? '')
          if (!isStored(parsed) || now - parsed.savedAt > TTL_MS) doomed.push(k)
        } catch {
          doomed.push(k)
        }
      } else if (LEGACY_PREFIXES.some((p) => k.startsWith(p))) {
        doomed.push(k)
      }
    }
    for (const k of doomed) window.localStorage.removeItem(k)
  } catch {
    // storage unavailable — nothing to clean
  }
}

/** Read a draft. Returns null if taskId is missing, or the entry is absent/expired/malformed. */
export function loadLegalDraft(
  taskId: string | undefined,
  fieldName: string,
): string | null {
  if (!taskId || typeof window === 'undefined') return null
  runMaintenance()
  try {
    const raw = window.localStorage.getItem(buildKey(taskId, fieldName))
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!isStored(parsed)) return null
    if (Date.now() - parsed.savedAt > TTL_MS) {
      window.localStorage.removeItem(buildKey(taskId, fieldName))
      return null
    }
    return parsed.value
  } catch {
    return null
  }
}

/** Write a draft; an empty/whitespace value clears the entry instead. Silent on failure. */
export function saveLegalDraft(
  taskId: string | undefined,
  fieldName: string,
  value: string,
): void {
  if (!taskId || typeof window === 'undefined') return
  runMaintenance()
  try {
    if (value.trim()) {
      const payload: StoredDraft = { value, savedAt: Date.now() }
      window.localStorage.setItem(
        buildKey(taskId, fieldName),
        JSON.stringify(payload),
      )
    } else {
      window.localStorage.removeItem(buildKey(taskId, fieldName))
    }
  } catch {
    // localStorage may be disabled or full; drafts are best-effort
  }
}
