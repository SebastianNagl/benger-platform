/**
 * Project share links + participants — generic CRUD client for the platform
 * share endpoints (`routers/projects/shares.py`). A share link is a
 * project invitation, optionally password-protected; joiners become participants
 * (consented `ProjectShareMember` rows). Used by the expert project page and
 * the extended student surface alike.
 */

import apiClient from '@/lib/api'

export interface ShareLink {
  id: string
  token: string
  project_id: string
  /** The owner's name for the link; null when none was given. */
  label: string | null
  expires_at: string | null
  max_uses: number | null
  revoked_at: string | null
  is_listed: boolean
  /** Off: anyone holding the link joins without a password. */
  password_required: boolean
  /** People who joined through this link (what `max_uses` counts). */
  use_count: number
  created_at: string
}

export interface ShareCreateRequest {
  /** Needed while `password_required` is on; ignored when it is off. */
  password?: string
  /**
   * Omitted: on exactly when a password is given, so a new link needs no
   * password unless one is set.
   */
  password_required?: boolean
  expires_at?: string | null
  max_uses?: number | null
  /**
   * Opt in to the student discovery directory (student-created kinds only).
   * Needs `password_required` on (422 `listed_share_needs_password`).
   */
  is_listed?: boolean
  /** Up to 200 characters; blank means no label. */
  label?: string | null
}

export interface ShareUpdateRequest {
  password?: string
  /** Switching it on needs a password (in this request or already set). */
  password_required?: boolean
  expires_at?: string | null
  max_uses?: number | null
  /** Needs `password_required` on (422 `listed_share_needs_password`). */
  is_listed?: boolean
  /** Sent: the new label, null or blank removes it. Omitted: unchanged. */
  label?: string | null
}

export interface RosterEntry {
  user_id: string
  display_name: string
  attempts: number
  best_score: number | null
  last_score: number | null
  joined_at: string | null
}

const asList = <T>(res: unknown): T[] =>
  Array.isArray(res)
    ? (res as T[])
    : ((res as { items?: T[] } | null)?.items ?? [])

export interface Participation {
  tier: 'full' | 'participant' | 'attempted'
  via: 'share' | 'entitlement' | 'org_exam' | 'attempted' | null
  can_leave: boolean
  cannot_leave_reason:
    'entitlement_not_leavable' | 'org_membership' | 'attempted' | null
  share_tokens: string[]
  entitlement_source: string | null
}

export interface DiscoverShareItem {
  token: string
  project_id: string
  title: string
  kind: string | null
  owner_name: string | null
  already_member: boolean
  origin?: string | null
  is_org_project?: boolean
}

/** What a share link shows before signing in: its project's title. */
export interface SharePublicPreview {
  title: string
  kind: string | null
}

export const sharesAPI = {
  /**
   * The project a share link leads to, without signing in (for the
   * check-your-inbox page after a sign-up through the link). Rejects for an
   * unknown or ended link.
   */
  publicPreview: async (token: string): Promise<SharePublicPreview> =>
    apiClient.get(`/shares/${encodeURIComponent(token)}/public`),

  /** Every share link of the project, including revoked ones. */
  listShares: async (projectId: string): Promise<ShareLink[]> =>
    asList<ShareLink>(await apiClient.get(`/projects/${projectId}/shares`)),

  createShare: async (
    projectId: string,
    body: ShareCreateRequest,
  ): Promise<ShareLink> =>
    apiClient.post(`/projects/${projectId}/shares`, body),

  /** Rotate the password / adjust expiry, cap or listing — the token stays. */
  updateShare: async (
    projectId: string,
    shareId: string,
    body: ShareUpdateRequest,
  ): Promise<ShareLink> =>
    apiClient.put(`/projects/${projectId}/shares/${shareId}`, body),

  /** Revoke: blocks further joins; existing participants keep access. */
  revokeShare: async (projectId: string, shareId: string): Promise<void> => {
    await apiClient.delete(`/projects/${projectId}/shares/${shareId}`)
  },

  getRoster: async (projectId: string): Promise<RosterEntry[]> =>
    asList<RosterEntry>(
      await apiClient.get(`/projects/${projectId}/shares/roster`),
    ),

  /** Remove a participant (their membership row); attempts are kept. */
  evictMember: async (projectId: string, userId: string): Promise<void> => {
    await apiClient.delete(`/projects/${projectId}/shares/roster/${userId}`)
  },

  /** The caller's own standing on a project (tier, how reached, leavable?). */
  getParticipation: async (projectId: string): Promise<Participation> => {
    apiClient.invalidateCache(`/projects/${projectId}/participation`)
    return apiClient.get(`/projects/${projectId}/participation`)
  },

  /** Leave a project joined via share link / discovery enrollment. */
  leaveProject: async (projectId: string): Promise<void> => {
    await apiClient.delete(`/projects/${projectId}/participation`)
    apiClient.invalidateCache('/projects')
  },

  /** Listed share links. scope 'all' = every kind (benger Entdecken). */
  discover: async (
    scope: 'student' | 'all' = 'student',
  ): Promise<DiscoverShareItem[]> =>
    asList<DiscoverShareItem>(
      await apiClient.get(
        scope === 'all' ? '/shares/discover?scope=all' : '/shares/discover',
      ),
    ),
}

export default sharesAPI
