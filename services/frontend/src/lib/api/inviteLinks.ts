/**
 * Invite links into an organization or one of its groups
 * (`routers/invite_links.py`): managers create, list and revoke them; anyone
 * holding a link sees what it joins and, signed in, joins. A new person signs
 * up with `invite_link_token` and joins once their address is confirmed.
 * Managers may give a link an alias, a short name people type instead of
 * the token (`/join/<alias>`); every public call takes either.
 */

import apiClient from '@/lib/api'
import type { OrganizationRole } from './types'

/** `invalid`: not ended, but its creator may no longer invite or its group
 *  was deactivated, so nobody can join through it. */
export type InviteLinkStatus =
  'active' | 'expired' | 'revoked' | 'used_up' | 'invalid'

/** Why a link cannot be used; the landing page explains each one. */
export type InviteLinkUnavailableReason =
  'invalid' | 'expired' | 'revoked' | 'used_up'

export interface InviteLink {
  id: string
  organization_id: string
  group_id: string | null
  group_name: string | null
  role: OrganizationRole
  group_role: OrganizationRole | null
  label: string | null
  /** Only while the link is active. */
  token: string | null
  /** Short name for `/join/<alias>`, if the link has one. */
  alias: string | null
  status: InviteLinkStatus
  /** Null: no expiry date (valid until revoked or used up). */
  expires_at: string | null
  max_uses: number | null
  use_count: number
  joined_count: number
  pending_count: number
  created_at: string
  created_by_name: string | null
  revoked_at: string | null
}

export interface InviteLinkCreateRequest {
  organization_id: string
  group_id?: string | null
  role?: OrganizationRole
  group_role?: OrganizationRole | null
  /**
   * ISO date-time at least a day ahead, or null for a link without an
   * expiry date.
   */
  expires_at: string | null
  max_uses?: number | null
  label?: string | null
  alias?: string | null
}

export interface InviteLinkPublic {
  organization_name: string
  group_name: string | null
  role: OrganizationRole
  group_role: OrganizationRole | null
  /** Null: no expiry date. */
  expires_at: string | null
}

export interface InviteLinkJoinResult {
  status: 'joined' | 'already_member'
  organization_id: string
  group_id: string | null
}

/**
 * The address people open: `/join/<token>` (or `/join/<alias>`) on the
 * current host.
 */
export function inviteLinkUrl(token: string, origin?: string): string {
  const base =
    origin ?? (typeof window !== 'undefined' ? window.location.origin : '')
  return `${base}/join/${encodeURIComponent(token)}`
}

/** The API's alias rules (`invite_link_service.normalize_alias`). */
export const INVITE_LINK_ALIAS_MIN_LENGTH = 3
export const INVITE_LINK_ALIAS_MAX_LENGTH = 40
const ALIAS_PATTERN = /^[a-z0-9]+(?:-[a-z0-9]+)*$/

/** Whether `alias` (trimmed, non-empty) has the shape the API accepts. */
export function isWellFormedInviteLinkAlias(alias: string): boolean {
  return (
    alias.length >= INVITE_LINK_ALIAS_MIN_LENGTH &&
    alias.length <= INVITE_LINK_ALIAS_MAX_LENGTH &&
    ALIAS_PATTERN.test(alias)
  )
}

/** Why the API refused an alias. */
export type InviteLinkAliasRefusal = 'invalid' | 'reserved' | 'taken' | 'ended'

/** The refusal of an alias from an API error, or null for any other error. */
export function inviteLinkAliasRefusal(
  error: unknown,
): InviteLinkAliasRefusal | null {
  const code = (
    error as { response?: { data?: { detail?: { code?: string } } } }
  )?.response?.data?.detail?.code
  switch (code) {
    case 'invite_link_alias_invalid':
      return 'invalid'
    case 'invite_link_alias_reserved':
      return 'reserved'
    case 'invite_link_alias_taken':
      return 'taken'
    case 'invite_link_ended':
      return 'ended'
    default:
      return null
  }
}

/**
 * What a link joins, as people read it: the organization, or for a group
 * link "Group (Organization)". `t` is the page's translate function.
 */
export function inviteLinkTargetName(
  link: { organization_name: string; group_name: string | null },
  t: (key: string, vars?: Record<string, string | number>) => string,
): string {
  return link.group_name
    ? t('joinLink.targetGroup', {
        group: link.group_name,
        organization: link.organization_name,
      })
    : link.organization_name
}

/**
 * The reason of an unusable link from an API error (`detail.code ===
 * 'invite_link_unavailable'`), or null for any other error.
 */
export function inviteLinkUnavailableReason(
  error: unknown,
): InviteLinkUnavailableReason | null {
  const detail = (error as { response?: { data?: { detail?: unknown } } })
    ?.response?.data?.detail as { code?: string; reason?: string } | undefined
  if (detail?.code !== 'invite_link_unavailable') return null
  const reason = detail.reason
  return reason === 'expired' || reason === 'revoked' || reason === 'used_up'
    ? reason
    : 'invalid'
}

export const inviteLinksAPI = {
  list: async (
    organizationId: string,
    groupId?: string | null,
  ): Promise<InviteLink[]> => {
    const params = new URLSearchParams({ organization_id: organizationId })
    if (groupId) params.set('group_id', groupId)
    const path = `/invite-links?${params.toString()}`
    apiClient.invalidateCache(path)
    const rows = await apiClient.get(path)
    return Array.isArray(rows) ? rows : []
  },

  create: async (body: InviteLinkCreateRequest): Promise<InviteLink> =>
    apiClient.post('/invite-links', body),

  revoke: async (linkId: string): Promise<InviteLink> =>
    apiClient.post(`/invite-links/${linkId}/revoke`, {}),

  /** Set the link's alias, or remove it with null. */
  setAlias: async (linkId: string, alias: string | null): Promise<InviteLink> =>
    apiClient.patch(`/invite-links/${linkId}`, { alias }),

  /** `token`: the link's token or its alias. */
  lookup: async (token: string): Promise<InviteLinkPublic> =>
    apiClient.get(`/invite-links/public/${encodeURIComponent(token)}`),

  join: async (token: string): Promise<InviteLinkJoinResult> =>
    apiClient.post(
      `/invite-links/public/${encodeURIComponent(token)}/join`,
      {},
    ),
}

export default inviteLinksAPI
