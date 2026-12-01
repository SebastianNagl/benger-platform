/**
 * Organizations API client
 */

import { BaseApiClient } from './base'
import type {
  BulkInvitationCreate,
  BulkInvitationResponse,
  Invitation,
  InvitationCreate,
  InvitationGroupAddResult,
  MemberPrivacyFlags,
  Organization,
  OrganizationCreate,
  OrganizationMember,
  OrganizationRole,
  OrganizationUpdate,
  User,
} from './types'

export class OrganizationsClient extends BaseApiClient {
  /**
   * Get all organizations accessible to the current user
   */
  async getOrganizations(): Promise<Organization[]> {
    return this.get('/organizations')
  }

  /**
   * Create a new organization (superadmin only)
   */
  async createOrganization(data: OrganizationCreate): Promise<Organization> {
    return this.post('/organizations', data)
  }

  /**
   * Get organization by ID
   */
  async getOrganization(organizationId: string): Promise<Organization> {
    return this.get(`/organizations/${organizationId}`)
  }

  /**
   * Update organization
   */
  async updateOrganization(
    organizationId: string,
    data: OrganizationUpdate,
  ): Promise<Organization> {
    return this.put(`/organizations/${organizationId}`, data)
  }

  /**
   * Set the organization's jurisdiction (merged into its settings).
   */
  async updateOrganizationJurisdiction(
    organizationId: string,
    jurisdiction: string,
  ): Promise<{ id: string; jurisdiction: string }> {
    return this.put(`/organizations/${organizationId}/jurisdiction`, {
      jurisdiction,
    })
  }

  /**
   * Turn the organization's real-name switch on or off (org admins and
   * superadmins). While it is on, the org's admins see its members' real
   * names wherever the app shows a pseudonym.
   */
  async updateOrganizationRealNames(
    organizationId: string,
    enabled: boolean,
  ): Promise<RealNamesSwitchState> {
    return this.put(`/organizations/${organizationId}/real-names`, {
      enabled,
    })
  }

  /** Who changed the organization's (and its groups') settings, newest first. */
  async getOrganizationSettingEvents(
    organizationId: string,
  ): Promise<OrganizationSettingEvent[]> {
    return this.get(`/organizations/${organizationId}/setting-events`)
  }

  /**
   * Delete organization
   */
  async deleteOrganization(
    organizationId: string,
  ): Promise<{ message: string }> {
    return this.delete(`/organizations/${organizationId}`)
  }

  /**
   * Get organization members
   */
  async getOrganizationMembers(
    organizationId: string,
  ): Promise<OrganizationMember[]> {
    return this.get(`/organizations/${organizationId}/members`)
  }

  /**
   * Update member role
   */
  async updateMemberRole(
    organizationId: string,
    userId: string,
    role: OrganizationRole,
  ): Promise<{ message: string }> {
    return this.put(`/organizations/${organizationId}/members/${userId}/role`, {
      role,
    })
  }

  /**
   * Remove member from organization
   */
  async removeMember(
    organizationId: string,
    userId: string,
  ): Promise<{ message: string }> {
    return this.delete(`/organizations/${organizationId}/members/${userId}`)
  }

  /**
   * Send invitation (alias for createInvitation for compatibility)
   */
  async sendInvitation(
    organizationId: string,
    data: InvitationCreate,
  ): Promise<Invitation | InvitationGroupAddResult> {
    return this.createInvitation(organizationId, data)
  }

  /**
   * Create invitation. A group-scoped invite for an address that already is
   * an active org member creates no invitation: the API answers 200 with an
   * InvitationGroupAddResult (`added_to_group` / `already_in_group`) instead
   * of 201 with the Invitation.
   */
  async createInvitation(
    organizationId: string,
    data: InvitationCreate,
  ): Promise<Invitation | InvitationGroupAddResult> {
    return this.post(
      `/invitations/organizations/${organizationId}/invitations`,
      data,
    )
  }

  /**
   * Send multiple invitations in one request. Each email is validated and
   * deduplicated server-side; the response reports a per-email status.
   */
  async bulkInvite(
    organizationId: string,
    data: BulkInvitationCreate,
  ): Promise<BulkInvitationResponse> {
    return this.post(
      `/invitations/organizations/${organizationId}/invitations/bulk`,
      data,
    )
  }

  /**
   * Get organization invitations
   */
  async getOrganizationInvitations(
    organizationId: string,
    includeExpired = false,
  ): Promise<Invitation[]> {
    const params = new URLSearchParams()
    if (includeExpired) {
      params.append('include_expired', 'true')
    }

    const url = `/invitations/organizations/${organizationId}/invitations${params.toString() ? '?' + params.toString() : ''}`
    return this.get(url)
  }

  /**
   * Get invitation by token
   */
  async getInvitationByToken(token: string): Promise<Invitation> {
    return this.get(`/invitations/token/${token}`)
  }

  /**
   * Accept invitation
   */
  async acceptInvitation(
    token: string,
  ): Promise<{ message: string; organization_id: string; role: string }> {
    return this.post(`/invitations/accept/${token}`)
  }

  /**
   * Cancel invitation
   */
  async cancelInvitation(invitationId: string): Promise<{ message: string }> {
    return this.delete(`/invitations/${invitationId}`)
  }

  /**
   * List all users (superadmin only). Pass `search` to push the filter to
   * the server so the admin tab doesn't have to load every user just to
   * filter in JS; the response is bounded by `limit` either way.
   */
  async getAllUsers(options?: {
    search?: string
    limit?: number
  }): Promise<User[]> {
    const params = new URLSearchParams()
    if (options?.search) params.append('search', options.search)
    if (options?.limit) params.append('limit', String(options.limit))
    const qs = params.toString()
    return this.get(`/organizations/manage/users${qs ? '?' + qs : ''}`)
  }

  /**
   * Update user's superadmin status (superadmin only)
   */
  async updateUserGlobalRole(
    userId: string,
    role: 'superadmin' | 'user',
  ): Promise<{ message: string }> {
    const isSuperadmin = role === 'superadmin'
    return this.put(`/organizations/manage/users/${userId}/superadmin`, {
      is_superadmin: isSuperadmin,
    })
  }

  /**
   * Add user to organization (superadmin/org admin only)
   */
  async addUserToOrganization(
    organizationId: string,
    userId: string,
    role: 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR' = 'ANNOTATOR',
  ): Promise<{ message: string }> {
    return this.post(`/organizations/${organizationId}/members`, {
      user_id: userId,
      role,
    })
  }

  /**
   * Verify email for organization member (org admin/superadmin only)
   */
  async verifyMemberEmail(
    organizationId: string,
    userId: string,
    reason?: string,
  ): Promise<{
    message: string
    email: string
    verified_by: string
    verification_method: string
  }> {
    return this.post(
      `/organizations/${organizationId}/members/${userId}/verify-email`,
      { reason },
    )
  }

  // ===== Organization groups =====

  /**
   * List an organization's groups. Any active member may call; member_count
   * is null for ANNOTATOR callers.
   */
  async getGroups(organizationId: string): Promise<OrganizationGroup[]> {
    return this.get(`/organizations/${organizationId}/groups`)
  }

  /**
   * Create a group (org admin only; 409 on duplicate name)
   */
  async createGroup(
    organizationId: string,
    data: OrganizationGroupCreate,
  ): Promise<OrganizationGroup> {
    return this.post(`/organizations/${organizationId}/groups`, data)
  }

  /** Set a group's jurisdiction; null makes it follow the organization. */
  async updateGroupJurisdiction(
    organizationId: string,
    groupId: string,
    jurisdiction: string | null,
  ): Promise<{ id: string; jurisdiction: string | null }> {
    return this.put(
      `/organizations/${organizationId}/groups/${groupId}/jurisdiction`,
      { jurisdiction },
    )
  }

  /** Turn a group's real-name switch on or off (group admins, org admins,
   *  superadmins). */
  async updateGroupRealNames(
    organizationId: string,
    groupId: string,
    enabled: boolean,
  ): Promise<RealNamesSwitchState> {
    return this.put(
      `/organizations/${organizationId}/groups/${groupId}/real-names`,
      { enabled },
    )
  }

  /**
   * Update a group's name / description / active flag (org admin only)
   */
  async updateGroup(
    organizationId: string,
    groupId: string,
    patch: OrganizationGroupUpdate,
  ): Promise<OrganizationGroup> {
    return this.patch(
      `/organizations/${organizationId}/groups/${groupId}`,
      patch,
    )
  }

  /**
   * Delete a group (org admin only). Responds 409 with a detail message when
   * project attachments or group-scoped API keys still reference the group.
   */
  async deleteGroup(
    organizationId: string,
    groupId: string,
  ): Promise<{ message: string }> {
    return this.delete(`/organizations/${organizationId}/groups/${groupId}`)
  }

  /**
   * List a group's members (org admin or that group's admin)
   */
  async getGroupMembers(
    organizationId: string,
    groupId: string,
  ): Promise<OrganizationGroupMember[]> {
    return this.get(
      `/organizations/${organizationId}/groups/${groupId}/members`,
    )
  }

  /**
   * Add an existing org member to a group with a group role (upserts; org
   * admin or group admin)
   */
  async addGroupMember(
    organizationId: string,
    groupId: string,
    data: { user_id: string; role: OrganizationRole },
  ): Promise<OrganizationGroupMember> {
    return this.post(
      `/organizations/${organizationId}/groups/${groupId}/members`,
      data,
    )
  }

  /**
   * Change a group member's group role
   */
  async updateGroupMember(
    organizationId: string,
    groupId: string,
    userId: string,
    data: { role: OrganizationRole },
  ): Promise<OrganizationGroupMember> {
    return this.patch(
      `/organizations/${organizationId}/groups/${groupId}/members/${userId}`,
      data,
    )
  }

  /**
   * Remove a member from a group (org membership is untouched)
   */
  async removeGroupMember(
    organizationId: string,
    groupId: string,
    userId: string,
  ): Promise<{ message: string }> {
    return this.delete(
      `/organizations/${organizationId}/groups/${groupId}/members/${userId}`,
    )
  }

  /**
   * Bulk verify emails for organization members (org admin/superadmin only)
   */
  async bulkVerifyMemberEmails(
    organizationId: string,
    userIds: string[],
    reason?: string,
  ): Promise<{
    summary: {
      total: number
      success: number
      skipped: number
      errors: number
    }
    results: Array<{
      user_id: string
      email?: string
      status: 'success' | 'skipped' | 'error'
      message: string
    }>
  }> {
    return this.post(`/organizations/${organizationId}/members/verify-emails`, {
      user_ids: userIds,
      reason,
    })
  }
  // ===== Organization API Keys (Issue #1180) =====

  /**
   * Scope suffix for the org api-key endpoints: absent groupId = the
   * org-wide key pool, set = that group's keys (group projects fall back to
   * the org-wide pool when no group key exists).
   */
  private groupScopeQuery(groupId?: string): string {
    return groupId ? `?group_id=${encodeURIComponent(groupId)}` : ''
  }

  /**
   * Get API key status for all providers in an organization
   */
  async getOrgApiKeyStatus(
    orgId: string,
    groupId?: string,
  ): Promise<{
    api_key_status: Record<string, boolean>
    available_providers: string[]
  }> {
    return this.get(
      `/organizations/${orgId}/api-keys/status${this.groupScopeQuery(groupId)}`,
    )
  }

  /**
   * Set an API key for an organization provider
   */
  async setOrgApiKey(
    orgId: string,
    provider: string,
    apiKey: string,
    groupId?: string,
  ): Promise<{ message: string }> {
    return this.post(
      `/organizations/${orgId}/api-keys/${provider}${this.groupScopeQuery(groupId)}`,
      {
        api_key: apiKey,
      },
    )
  }

  /**
   * Remove an API key for an organization provider
   */
  async removeOrgApiKey(
    orgId: string,
    provider: string,
    groupId?: string,
  ): Promise<{ message: string }> {
    return this.delete(
      `/organizations/${orgId}/api-keys/${provider}${this.groupScopeQuery(groupId)}`,
    )
  }

  /**
   * Test an unsaved API key for an organization provider
   */
  async testOrgApiKey(
    orgId: string,
    provider: string,
    apiKey: string,
    groupId?: string,
  ): Promise<{ status: string; message: string; error_type?: string }> {
    return this.post(
      `/organizations/${orgId}/api-keys/${provider}/test${this.groupScopeQuery(groupId)}`,
      {
        api_key: apiKey,
      },
    )
  }

  /**
   * Test a saved API key for an organization provider
   */
  async testSavedOrgApiKey(
    orgId: string,
    provider: string,
    groupId?: string,
  ): Promise<{ status: string; message: string; error_type?: string }> {
    return this.post(
      `/organizations/${orgId}/api-keys/${provider}/test-saved${this.groupScopeQuery(groupId)}`,
      {},
    )
  }

  /**
   * Get API key settings for an organization, or for one of its groups.
   * `require_private_keys` is the effective value for the scope; a group
   * scope also returns the group's own setting (null = follows the org).
   */
  async getOrgApiKeySettings(
    orgId: string,
    groupId?: string,
  ): Promise<{
    require_private_keys: boolean
    group_require_private_keys?: boolean | null
    org_require_private_keys?: boolean
  }> {
    return this.get(
      `/organizations/${orgId}/api-keys/settings${this.groupScopeQuery(groupId)}`,
    )
  }

  /**
   * Update who pays for AI calls in an organization, or in one of its groups
   * (null = the group follows the organization again).
   */
  async updateOrgApiKeySettings(
    orgId: string,
    requirePrivateKeys: boolean | null,
    groupId?: string,
  ): Promise<{
    message: string
    require_private_keys?: boolean
    group_require_private_keys?: boolean | null
  }> {
    return this.put(
      `/organizations/${orgId}/api-keys/settings${this.groupScopeQuery(groupId)}`,
      { require_private_keys: requirePrivateKeys },
    )
  }

  /**
   * Models the caller can run in this organization, resolved like a dispatch
   * resolves its key: the organization's keys when it pays and the caller may
   * spend them, the caller's own keys otherwise. Any member may call it,
   * unlike the admin-only key status.
   */
  async getOrgAvailableModels(
    orgId: string,
  ): Promise<Array<{ id: string; name: string; provider: string }>> {
    return this.get(`/organizations/${orgId}/api-keys/available-models`)
  }

  // ===== Org-owned (shared) custom-model credentials =====

  /**
   * List custom (BYOM) models shared with the org, annotated with whether a
   * shared key is set. Admin-only. Never returns key material.
   */
  async listOrgCustomModels(orgId: string): Promise<OrgSharedCustomModel[]> {
    return this.get(`/organizations/${orgId}/custom-models`)
  }

  /**
   * Whether the org has a shared key for a custom model (never the key).
   */
  async getOrgCustomModelCredential(
    orgId: string,
    modelId: string,
  ): Promise<{ has_credential: boolean; updated_at?: string | null }> {
    return this.get(
      `/organizations/${orgId}/custom-models/${modelId}/credential`,
    )
  }

  /**
   * Set (or replace) the org's shared key for a custom model.
   *
   * `expectedBaseUrl` is the endpoint the admin saw; the API answers 409 if
   * the model's endpoint changed in the meantime.
   */
  async setOrgCustomModelCredential(
    orgId: string,
    modelId: string,
    apiKey: string,
    expectedBaseUrl?: string,
  ): Promise<{ has_credential: boolean }> {
    return this.put(
      `/organizations/${orgId}/custom-models/${modelId}/credential`,
      expectedBaseUrl !== undefined
        ? { api_key: apiKey, expected_base_url: expectedBaseUrl }
        : { api_key: apiKey },
    )
  }

  /**
   * Remove the org's shared key for a custom model.
   */
  async removeOrgCustomModelCredential(
    orgId: string,
    modelId: string,
  ): Promise<{ has_credential: boolean }> {
    return this.delete(
      `/organizations/${orgId}/custom-models/${modelId}/credential`,
    )
  }

  // ===== Org S3 storage connections (cloud imports) =====

  /**
   * List the org's storage connections (metadata only — credentials never
   * leave the server; the access key surfaces as a last-4 hint). Any member.
   */
  async listStorageConnections(orgId: string): Promise<OrgStorageConnection[]> {
    return this.get(`/organizations/${orgId}/storage-connections`)
  }

  /**
   * Create a storage connection. Admin only.
   */
  async createStorageConnection(
    orgId: string,
    data: OrgStorageConnectionCreate,
  ): Promise<OrgStorageConnection> {
    return this.post(`/organizations/${orgId}/storage-connections`, data)
  }

  /**
   * Update a storage connection. Admin only. Omitted credential fields keep
   * the stored values; `endpoint_url: null` resets to the AWS default.
   */
  async updateStorageConnection(
    orgId: string,
    connectionId: string,
    data: OrgStorageConnectionUpdate,
  ): Promise<OrgStorageConnection> {
    return this.put(
      `/organizations/${orgId}/storage-connections/${connectionId}`,
      data,
    )
  }

  /**
   * Delete a storage connection. Admin only.
   */
  async deleteStorageConnection(
    orgId: string,
    connectionId: string,
  ): Promise<{ message: string }> {
    return this.delete(
      `/organizations/${orgId}/storage-connections/${connectionId}`,
    )
  }

  /**
   * Test unsaved connection params (pre-save "Test connection"). Admin only.
   */
  async testStorageConnection(
    orgId: string,
    data: OrgStorageConnectionCreate,
  ): Promise<{ status: string; message: string }> {
    return this.post(`/organizations/${orgId}/storage-connections/test`, data)
  }

  /**
   * Test a saved connection with its stored credentials. Admin only.
   */
  async testSavedStorageConnection(
    orgId: string,
    connectionId: string,
  ): Promise<{ status: string; message: string }> {
    return this.post(
      `/organizations/${orgId}/storage-connections/${connectionId}/test`,
      {},
    )
  }

  /**
   * Browse one listing page of the connected bucket (server-side; the
   * browser never talks to the customer bucket). Any org member.
   */
  async listStorageConnectionObjects(
    orgId: string,
    connectionId: string,
    options?: {
      prefix?: string
      continuationToken?: string
      maxResults?: number
    },
  ): Promise<OrgStorageObjectPage> {
    const params = new URLSearchParams()
    if (options?.prefix !== undefined) params.append('prefix', options.prefix)
    if (options?.continuationToken)
      params.append('continuation_token', options.continuationToken)
    if (options?.maxResults)
      params.append('max_results', String(options.maxResults))
    const qs = params.toString()
    return this.get(
      `/organizations/${orgId}/storage-connections/${connectionId}/objects${qs ? '?' + qs : ''}`,
    )
  }
}

/** An org-level S3 storage connection (metadata view; secrets never leave the server). */
export interface OrgStorageConnection {
  id: string
  organization_id: string
  name: string
  endpoint_url: string | null
  bucket: string
  prefix: string
  region: string | null
  use_ssl: boolean
  /** Last 4 chars of the access key id (display only). */
  access_key_hint: string | null
  created_by: string | null
  created_at: string | null
  updated_at: string | null
}

export interface OrgStorageConnectionCreate {
  name: string
  endpoint_url?: string | null
  bucket: string
  prefix?: string
  region?: string | null
  use_ssl?: boolean
  access_key: string
  secret_key: string
}

/** Update body — credential fields optional (omitted keeps stored values). */
export interface OrgStorageConnectionUpdate {
  name?: string
  endpoint_url?: string | null
  bucket?: string
  prefix?: string
  region?: string | null
  use_ssl?: boolean
  access_key?: string
  secret_key?: string
}

/** One listed object in a storage connection's bucket. */
export interface OrgStorageObject {
  key: string
  size: number | null
  last_modified: string | null
}

/** One page of a server-side bucket listing (Delimiter '/'). */
export interface OrgStorageObjectPage {
  objects: OrgStorageObject[]
  prefixes: string[]
  next_token: string | null
}

/**
 * An organization group (e.g. a university chair). `member_count` is null
 * for ANNOTATOR callers; `is_member` / `my_role` are caller-relative.
 * `my_role` is the caller's group role (null when not a member). Org admins
 * are admin of every group; callers treat them as such client-side.
 */
export interface OrganizationGroup {
  id: string
  organization_id: string
  name: string
  description: string | null
  is_active: boolean
  created_at: string
  updated_at: string | null
  member_count: number | null
  is_member: boolean
  my_role: OrganizationRole | null
  // 'DE' | 'FR', or null when the group follows its organization.
  jurisdiction?: string | null
  // The group's real-name switch: its admins see members' real names.
  admins_see_real_names?: boolean
}

/** One change of an organization's or a group's setting (newest first). */
export interface OrganizationSettingEvent {
  id: string
  organization_id: string
  /** The group whose setting changed; null for the organization's own. */
  group_id: string | null
  /** Snapshot of the group's name, kept after the group is deleted. */
  group_name: string | null
  setting: string
  old_value: unknown
  new_value: unknown
  actor_user_id: string | null
  actor_name: string | null
  created_at: string
}

export interface RealNamesSwitchState {
  organization_id: string
  group_id?: string | null
  admins_see_real_names: boolean
}

export interface OrganizationGroupCreate {
  name: string
  description?: string
}

export interface OrganizationGroupUpdate {
  name?: string
  description?: string
  is_active?: boolean
}

/** A member row of one organization group. LMS accounts whose real name
 *  the viewer may not see carry the pseudonym and no email (owner decision
 *  D8, `is_pseudonymized`). */
export interface OrganizationGroupMember extends MemberPrivacyFlags {
  id: string
  group_id: string
  user_id: string
  /** Group role, independent of the org role (`org_role`). */
  role: OrganizationRole
  created_at: string
  user_name: string
  user_email: string | null
  org_role: OrganizationRole
}

/** A custom model shared with an org + its shared-credential status. */
export interface OrgSharedCustomModel {
  id: string
  name: string
  description?: string | null
  provider: string
  base_url?: string | null
  endpoint_model_name?: string | null
  requires_api_key: boolean
  has_org_credential: boolean
}

// Create and export a default instance for direct use
const organizationsAPI = new OrganizationsClient()
export { organizationsAPI }
