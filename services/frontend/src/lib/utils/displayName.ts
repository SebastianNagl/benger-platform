/**
 * Display name utilities for pseudonymization support
 *
 * Provides helper functions to display user names based on their pseudonym preference.
 * Implements GDPR-compliant privacy protection (Issue #790).
 */

import type { User } from '@/lib/api/types'
import { translate } from '@/lib/utils/translate'

/**
 * Get the appropriate display name for a user based on their pseudonym preference.
 *
 * Respects user's privacy preference:
 * - If use_pseudonym is true and pseudonym exists: returns pseudonym
 * - Otherwise: returns real name
 *
 * @param user - User object with name, pseudonym, and use_pseudonym fields
 * @returns The display name (pseudonym or real name) or 'Unknown User' if user is null
 *
 * @example
 * ```ts
 * const user = { name: 'John Doe', pseudonym: 'WiseScholar', use_pseudonym: true }
 * getUserDisplayName(user) // Returns: 'WiseScholar'
 *
 * const user2 = { name: 'Jane Smith', pseudonym: 'BoldJudge', use_pseudonym: false }
 * getUserDisplayName(user2) // Returns: 'Jane Smith'
 * ```
 */
export function getUserDisplayName(user: User | null | undefined): string {
  if (!user) {
    return translate('common.unknownUser')
  }

  // Respect user's privacy preference
  if (user.use_pseudonym && user.pseudonym) {
    return user.pseudonym
  }

  // Fall back to real name
  return user.name || user.username || translate('common.unknownUser')
}

/**
 * The name in the account menu of the expert header.
 *
 * LMS (LTI) accounts have a generated login name, so the header shows their
 * display name (pseudonym by default). Every other account keeps its login
 * name.
 */
export function getAccountMenuName(user: User): string {
  if (user.is_lms_account) {
    return getUserDisplayName(user)
  }
  return user.username
}

/**
 * Batch version for efficiently processing multiple users.
 *
 * Useful for displaying lists of users while respecting privacy preferences.
 *
 * @param users - Array of User objects
 * @returns Map of user IDs to display names
 *
 * @example
 * ```ts
 * const users = [
 *   { id: '1', name: 'John Doe', pseudonym: 'WiseScholar', use_pseudonym: true },
 *   { id: '2', name: 'Jane Smith', pseudonym: 'BoldJudge', use_pseudonym: false },
 * ]
 * const displayNames = getUserDisplayNames(users)
 * displayNames.get('1') // Returns: 'WiseScholar'
 * displayNames.get('2') // Returns: 'Jane Smith'
 * ```
 */
export function getUserDisplayNames(users: User[]): Map<string, string> {
  const displayNames = new Map<string, string>()

  users.forEach((user) => {
    displayNames.set(user.id, getUserDisplayName(user))
  })

  return displayNames
}

/**
 * Check if a user is currently using their pseudonym.
 *
 * @param user - User object
 * @returns true if user has pseudonym preference enabled, false otherwise
 */
export function isUsingPseudonym(user: User | null | undefined): boolean {
  if (!user) {
    return false
  }

  return Boolean(user.use_pseudonym && user.pseudonym)
}

/** Prefix the server puts before an annotator column's display name. */
const ANNOTATOR_NAME_PREFIX = 'Annotator: '

/**
 * The label of an annotator column (`annotator:<key>`) in evaluation views.
 *
 * The column id keys stored runs on the pseudonym-based label and never
 * changes; the server's display name can differ for a viewer an admin's
 * real-name switch covers. Prefer it, fall back to the id.
 */
export function annotatorLabel(
  modelId: string,
  modelName?: string | null,
): string {
  if (modelName && modelName.startsWith(ANNOTATOR_NAME_PREFIX)) {
    return modelName.slice(ANNOTATOR_NAME_PREFIX.length)
  }
  return modelId.replace(/^annotator:/, '')
}
