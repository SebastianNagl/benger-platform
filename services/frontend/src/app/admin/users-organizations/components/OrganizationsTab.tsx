'use client'

import { InvitationDeliveryBadge } from '@/components/admin/InvitationDeliveryBadge'
import { InviteLinks } from '@/components/organization/InviteLinks'
import {
  LmsMemberBadge,
  MemberEmail,
  memberOptionLabel,
} from '@/components/organization/MemberIdentity'
import { OrgAccessKeys } from '@/components/organization/OrgAccessKeys'
import { OrgApiKeys } from '@/components/organization/OrgApiKeys'
import { OrgGroups } from '@/components/organization/OrgGroups'
import { OrgJurisdictionSetting } from '@/components/organization/OrgJurisdictionSetting'
import { OrgStorageConnections } from '@/components/organization/OrgStorageConnections'
import {
  OrgRealNamesSetting,
  RealNameMarker,
} from '@/components/organization/RealNamesSetting'
import { Badge } from '@/components/shared/Badge'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { Dialog } from '@/components/shared/Dialog'
import { FilterToolbar } from '@/components/shared/FilterToolbar'
import { Input } from '@/components/shared/Input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { Textarea } from '@/components/shared/Textarea'
import { useToast } from '@/components/shared/Toast'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { useDeleteConfirm, useErrorAlert } from '@/hooks/useDialogs'
import { usePublicApiEnabled } from '@/hooks/usePublicApiEnabled'
import { useRefreshOnActivity } from '@/hooks/useRefreshOnActivity'
import { Organization, OrganizationMember } from '@/lib/api'
import { InvitationDetails } from '@/lib/api/invitations'
import {
  organizationsAPI,
  type OrganizationGroup,
} from '@/lib/api/organizations'
import type {
  BulkInvitationCreate,
  BulkInvitationResponse,
  InvitationCreate,
  OrganizationRole,
} from '@/lib/api/types'
import { useSlot } from '@/lib/extensions/slots'
import { useFeatureFlag } from '@/lib/featureFlags'
import { UserOrganizationPermissions } from '@/lib/permissions/userOrganizationPermissions'
import { Menu } from '@headlessui/react'
import {
  AcademicCapIcon,
  BookOpenIcon,
  BuildingOfficeIcon,
  ChevronDownIcon,
  CloudIcon,
  CommandLineIcon,
  DocumentMagnifyingGlassIcon,
  EnvelopeIcon,
  IdentificationIcon,
  KeyIcon,
  PencilIcon,
  PlusIcon,
  ScaleIcon,
  TrashIcon,
  UserGroupIcon,
  UserPlusIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'
import { useSearchParams } from 'next/navigation'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { OrganizationSwitcher } from './OrganizationSwitcher'

interface OrganizationWithRole extends Organization {
  user_role?: 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR'
}

// Localized labels for the org roles the API sends as enum names.
const ROLE_LABEL_KEYS: Record<string, string> = {
  ANNOTATOR: 'admin.organizations.roleAnnotator',
  CONTRIBUTOR: 'admin.organizations.roleContributor',
  ORG_ADMIN: 'admin.organizations.roleAdmin',
}

// Localized reasons for the per-address statuses of an invite response.
const INVITE_STATUS_KEYS: Record<string, string> = {
  invalid: 'admin.organizations.inviteStatus.invalid',
  duplicate: 'admin.organizations.inviteStatus.duplicate',
  already_member: 'admin.organizations.inviteStatus.already_member',
  pending: 'admin.organizations.inviteStatus.pending',
  added_to_group: 'admin.organizations.inviteStatus.added_to_group',
  already_in_group: 'admin.organizations.inviteStatus.already_in_group',
}

// Longer display time for toasts that list individual addresses.
const DETAILED_TOAST_DURATION_MS = 15000

// Someone joined the organization (invitation or invite link): its admins
// get this notification, and the member list refreshes on it.
const MEMBER_JOIN_NOTIFICATION_TYPES = ['organization_invitation_accepted']

export function OrganizationsTab() {
  const {
    user: currentUser,
    organizations,
    refreshOrganizations,
    apiClient,
  } = useAuth()
  const { t } = useI18n()
  const roleLabel = (role?: string | null) =>
    role && ROLE_LABEL_KEYS[role] ? t(ROLE_LABEL_KEYS[role]) : (role ?? '')
  const { addToast } = useToast()
  const showError = useErrorAlert()
  const confirmDelete = useDeleteConfirm()
  const searchParams = useSearchParams()
  const OrgLtiPanel = useSlot('OrgLtiPanel')
  // Default vision model for handwritten uploads (extended slot + flag).
  const OrgOcrModelPanel = useSlot('OrgOcrModelPanel')
  const handwritingOcrEnabled = useFeatureFlag('handwriting_ocr')
  // Exam tool providers (e.g. law texts) the org has access to (extended
  // slot + flag).
  const OrgToolProvidersPanel = useSlot('OrgToolProvidersPanel')
  const examToolsEnabled = useFeatureFlag('exam_tools')

  // Combine user with organizations for permissions system
  const userWithOrganizations = useMemo(
    () =>
      currentUser
        ? {
            ...currentUser,
            organizations: organizations.map((org) => ({
              id: org.id,
              role: org.role!,
              groups: org.groups,
            })),
          }
        : null,
    [currentUser, organizations],
  )

  const [selectedOrganization, setSelectedOrganization] =
    useState<OrganizationWithRole | null>(null)
  const [members, setMembers] = useState<OrganizationMember[]>([])
  const [invitations, setInvitations] = useState<InvitationDetails[]>([])
  // Invitation ids with a resend in flight, so the button can't double-fire.
  const [resendingInvitations, setResendingInvitations] = useState<string[]>([])
  const [loading, setLoading] = useState(false)
  const [loadingMembers, setLoadingMembers] = useState(false)

  // Modal states
  const [showCreateOrgModal, setShowCreateOrgModal] = useState(false)
  const [showInviteModal, setShowInviteModal] = useState(false)
  const [showAddUserModal, setShowAddUserModal] = useState(false)
  const [showApiKeysModal, setShowApiKeysModal] = useState(false)
  const [showAccessKeysModal, setShowAccessKeysModal] = useState(false)
  // Access keys stay invisible unless the public API is on for this user.
  const publicApiEnabled = usePublicApiEnabled() === true
  const [showStorageConnectionsModal, setShowStorageConnectionsModal] =
    useState(false)
  const [showGroupsModal, setShowGroupsModal] = useState(false)
  const [showLtiPanel, setShowLtiPanel] = useState(false)
  const [showOcrModelPanel, setShowOcrModelPanel] = useState(false)
  const [showToolProvidersPanel, setShowToolProvidersPanel] = useState(false)
  const [showJurisdictionModal, setShowJurisdictionModal] = useState(false)
  const [showRealNamesModal, setShowRealNamesModal] = useState(false)
  const [isEditingOrg, setIsEditingOrg] = useState(false)

  // Form states
  const [newOrgName, setNewOrgName] = useState('')
  const [newOrgSlug, setNewOrgSlug] = useState('')
  const [newOrgDescription, setNewOrgDescription] = useState('')
  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteRole, setInviteRole] = useState<
    'ANNOTATOR' | 'CONTRIBUTOR' | 'ORG_ADMIN'
  >('ANNOTATOR')
  // Group scoping for invitations (shared by the single and bulk modals):
  // '' = whole organization, otherwise the selected group id.
  const [inviteGroups, setInviteGroups] = useState<OrganizationGroup[]>([])
  const [inviteGroupId, setInviteGroupId] = useState('')
  // The invitee's role inside the selected group (independent of the org
  // role); only sent with a group-scoped invitation.
  const [inviteGroupRole, setInviteGroupRole] =
    useState<OrganizationRole>('ANNOTATOR')
  const [editOrgName, setEditOrgName] = useState('')
  const [editOrgDescription, setEditOrgDescription] = useState('')
  const [orgUpdateLoading, setOrgUpdateLoading] = useState(false)
  const [inviting, setInviting] = useState(false)

  // Bulk-invite sub-modal
  const [showBulkInviteModal, setShowBulkInviteModal] = useState(false)
  const [bulkEmails, setBulkEmails] = useState('')
  const [bulkRole, setBulkRole] = useState<
    'ANNOTATOR' | 'CONTRIBUTOR' | 'ORG_ADMIN'
  >('ANNOTATOR')
  const [bulkInviting, setBulkInviting] = useState(false)

  // Add existing user states
  const [allUsers, setAllUsers] = useState<any[]>([])
  const [userSearchQuery, setUserSearchQuery] = useState('')
  const [selectedUserId, setSelectedUserId] = useState('')
  const [selectedUserRole, setSelectedUserRole] = useState<
    'ANNOTATOR' | 'CONTRIBUTOR' | 'ORG_ADMIN'
  >('ANNOTATOR')
  // Optional group (+ group role) the added user also joins.
  const [addUserGroupId, setAddUserGroupId] = useState('')
  const [addUserGroupRole, setAddUserGroupRole] =
    useState<OrganizationRole>('ANNOTATOR')
  const [addingUser, setAddingUser] = useState(false)

  // Filters
  const [memberSearch, setMemberSearch] = useState('')
  const [memberRoleFilter, setMemberRoleFilter] = useState<
    'all' | 'ANNOTATOR' | 'CONTRIBUTOR' | 'ORG_ADMIN'
  >('all')
  const [memberVerificationFilter, setMemberVerificationFilter] = useState<
    'all' | 'verified' | 'unverified'
  >('all')

  const filteredMembers = useMemo(() => {
    const q = memberSearch.trim().toLowerCase()
    return members.filter((m) => {
      if (
        q &&
        !m.user_name?.toLowerCase().includes(q) &&
        !m.user_email?.toLowerCase().includes(q)
      ) {
        return false
      }
      if (memberRoleFilter !== 'all' && m.role !== memberRoleFilter)
        return false
      if (memberVerificationFilter !== 'all') {
        if (memberVerificationFilter === 'verified' && !m.email_verified)
          return false
        if (memberVerificationFilter === 'unverified' && m.email_verified)
          return false
      }
      return true
    })
  }, [members, memberSearch, memberRoleFilter, memberVerificationFilter])

  const memberHasActiveFilters =
    memberRoleFilter !== 'all' ||
    memberVerificationFilter !== 'all' ||
    memberSearch.trim() !== ''

  const clearMemberFilters = () => {
    setMemberRoleFilter('all')
    setMemberVerificationFilter('all')
    setMemberSearch('')
  }

  const canCreateOrganization =
    UserOrganizationPermissions.canCreateOrganization(userWithOrganizations)

  useEffect(() => {
    if (organizations && organizations.length > 0 && !selectedOrganization) {
      // Check if org is specified in URL
      const orgIdFromUrl = searchParams?.get('org')
      const orgFromUrl = orgIdFromUrl
        ? organizations.find((org) => org.id === orgIdFromUrl)
        : null

      if (orgFromUrl) {
        setSelectedOrganization(orgFromUrl)
      } else {
        // If user is org admin, auto-select their first organization
        const adminOrgs = organizations.filter((org: any) =>
          UserOrganizationPermissions.canManageOrganization(
            userWithOrganizations,
            org.id,
          ),
        )
        if (adminOrgs.length > 0) {
          setSelectedOrganization(adminOrgs[0])
        } else {
          setSelectedOrganization(organizations[0])
        }
      }
    }
  }, [organizations, selectedOrganization, userWithOrganizations, searchParams])

  // `silent`: a background refresh (see useRefreshOnActivity below) keeps
  // the shown list and reports no error over it.
  const loadOrganizationData = useCallback(
    async (silent = false) => {
      if (!selectedOrganization) return

      try {
        if (!silent) setLoadingMembers(true)
        const membersData = await apiClient.getOrganizationMembers(
          selectedOrganization.id,
        )
        setMembers(membersData)

        // Invitations require ORG_ADMIN or superadmin - gracefully skip for others
        try {
          const invitationsData =
            await organizationsAPI.getOrganizationInvitations(
              selectedOrganization.id,
            )
          setInvitations(invitationsData)
        } catch (invErr) {
          console.warn('Failed to load invitations:', invErr)
        }
      } catch (error) {
        console.error('Failed to load organization data:', error)
        if (!silent) {
          showError(
            t('admin.organizations.errors.loadFailed'),
            t('admin.organizations.errors.errorTitle'),
          )
        }
      } finally {
        if (!silent) setLoadingMembers(false)
      }
    },
    [selectedOrganization, apiClient, showError, t],
  )

  useEffect(() => {
    if (selectedOrganization) {
      loadOrganizationData()
    }
  }, [selectedOrganization, loadOrganizationData])

  // Members join through invite links and invitations while the page stays
  // open: refresh on returning to the tab and after a join notification.
  const refreshMembersSilently = useCallback(
    () => void loadOrganizationData(true),
    [loadOrganizationData],
  )
  useRefreshOnActivity(refreshMembersSilently, {
    notificationTypes: MEMBER_JOIN_NOTIFICATION_TYPES,
    enabled: !!selectedOrganization,
  })

  const handleCreateOrganization = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!canCreateOrganization) {
      showError(
        t('admin.organizations.errors.noPermissionCreate'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    try {
      setLoading(true)
      const newOrg = await apiClient.createOrganization({
        name: newOrgName,
        display_name: newOrgName,
        slug: newOrgSlug,
        description: newOrgDescription,
      })

      await refreshOrganizations()
      setSelectedOrganization(newOrg)
      // Update URL without triggering navigation
      const params = new URLSearchParams(window.location.search)
      params.set('org', newOrg.id)
      window.history.replaceState(
        null,
        '',
        `${window.location.pathname}?${params.toString()}`,
      )
      setShowCreateOrgModal(false)
      setNewOrgName('')
      setNewOrgSlug('')
      setNewOrgDescription('')
      addToast(t('toasts.admin.orgCreated'), 'success')
    } catch (error) {
      console.error('Failed to create organization:', error)
      showError(
        t('admin.organizations.errors.createFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    } finally {
      setLoading(false)
    }
  }

  const handleInviteMember = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedOrganization || !inviteEmail) return

    if (
      !UserOrganizationPermissions.canInviteToOrganization(
        userWithOrganizations,
        selectedOrganization.id,
      )
    ) {
      showError(
        t('admin.organizations.errors.noPermissionInvite'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    try {
      setInviting(true)
      const payload: InvitationCreate = {
        email: inviteEmail,
        // Group admins invite into their group only; the org role is then
        // fixed to ANNOTATOR (the API enforces the same).
        role: inviteViaGroupOnly ? 'ANNOTATOR' : inviteRole,
      }
      // Only group-scoped invitations carry the group fields; plain org
      // invitations keep the legacy payload shape.
      if (inviteGroupId) {
        payload.group_id = inviteGroupId
        payload.group_role = inviteGroupRole
      }
      const result: any = await organizationsAPI.sendInvitation(
        selectedOrganization.id,
        payload,
      )

      await loadOrganizationData()
      // A group-scoped invite for an existing org member creates no
      // invitation: the API adds them to the group directly (200).
      if (result?.status === 'added_to_group') {
        addToast(
          t('admin.organizations.inviteAddedToGroup', {
            email: result.email || inviteEmail,
          }),
          'success',
        )
      } else if (result?.status === 'already_in_group') {
        addToast(
          t('admin.organizations.inviteAlreadyInGroup', {
            email: result.email || inviteEmail,
          }),
          'info',
        )
      } else {
        addToast(t('toasts.admin.invitationSent'), 'success')
      }
      setShowInviteModal(false)
      setInviteEmail('')
      setInviteRole('ANNOTATOR')
    } catch (error: any) {
      console.error('Failed to send invitation:', error)
      showError(
        error.response?.data?.detail ||
          t('admin.organizations.errors.inviteFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    } finally {
      setInviting(false)
    }
  }

  // Summary of a bulk invite: the counts, then one line per address that
  // was not queued (with its localized reason), incl. the ones added to the
  // group directly.
  const bulkInviteResultMessage = (result: BulkInvitationResponse) => {
    const added =
      result.added_to_group ??
      (result.results ?? []).filter((r) => r.status === 'added_to_group').length
    const summary = added
      ? t('admin.organizations.bulkInviteSummaryWithGroup', {
          queued: result.queued,
          added,
          skipped: result.skipped,
        })
      : t('admin.organizations.bulkInviteSummary', {
          queued: result.queued,
          skipped: result.skipped,
        })
    const lines = (result.results ?? [])
      .filter((r) => r.status !== 'queued')
      .map((r) => {
        const key = INVITE_STATUS_KEYS[r.status]
        return `${r.email}: ${key ? t(key) : r.status}`
      })
    return {
      message: lines.length ? [summary, ...lines].join('\n') : summary,
      hasDetails: lines.length > 0,
    }
  }

  const handleBulkInvite = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedOrganization) return

    if (
      !UserOrganizationPermissions.canInviteToOrganization(
        userWithOrganizations,
        selectedOrganization.id,
      )
    ) {
      showError(
        t('admin.organizations.errors.noPermissionInvite'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    // Split on comma / semicolon / newline, trim, drop blanks, dedupe case-insensitively.
    const seen = new Set<string>()
    const emails = bulkEmails
      .split(/[,\n;]/)
      .map((raw) => raw.trim())
      .filter((email) => {
        if (!email) return false
        const key = email.toLowerCase()
        if (seen.has(key)) return false
        seen.add(key)
        return true
      })

    if (emails.length === 0) {
      showError(
        t('admin.organizations.bulkInviteNoValidEmails'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    try {
      setBulkInviting(true)
      const payload: BulkInvitationCreate = {
        emails,
        role: inviteViaGroupOnly ? 'ANNOTATOR' : bulkRole,
      }
      if (inviteGroupId) {
        payload.group_id = inviteGroupId
        payload.group_role = inviteGroupRole
      }
      const result = await organizationsAPI.bulkInvite(
        selectedOrganization.id,
        payload,
      )

      await loadOrganizationData()
      const { message, hasDetails } = bulkInviteResultMessage(result)
      if (hasDetails) {
        // Skipped / group-added addresses are listed line by line; give the
        // reader time to go through them.
        addToast(message, 'info', DETAILED_TOAST_DURATION_MS)
      } else {
        addToast(message, 'success')
      }
      setShowBulkInviteModal(false)
      setShowInviteModal(false)
      setBulkEmails('')
      setBulkRole('ANNOTATOR')
    } catch (error: any) {
      console.error('Failed to send bulk invitations:', error)
      showError(
        error.response?.data?.detail ||
          t('admin.organizations.bulkInviteFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    } finally {
      setBulkInviting(false)
    }
  }

  const handleRemoveMember = async (userId: string, userRole?: string) => {
    if (!selectedOrganization) return

    if (
      !UserOrganizationPermissions.canRemoveMember(
        userWithOrganizations,
        userId,
        selectedOrganization.id,
        userRole,
      )
    ) {
      showError(
        t('admin.organizations.errors.noPermissionRemove'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    const member = members.find((m) => m.user_id === userId)
    const confirmed = await confirmDelete(
      `${member?.user_name || 'member'} from organization`,
    )

    if (!confirmed) return

    try {
      await organizationsAPI.removeMember(selectedOrganization.id, userId)
      await loadOrganizationData()
      addToast(t('toasts.admin.memberRemoved'), 'success')
    } catch (error) {
      console.error('Failed to remove member:', error)
      showError(
        t('admin.organizations.errors.removeFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    }
  }

  const handleChangeRole = async (
    userId: string,
    newRole: 'ANNOTATOR' | 'CONTRIBUTOR' | 'ORG_ADMIN',
    currentRole?: string,
  ) => {
    if (!selectedOrganization) return

    if (
      !UserOrganizationPermissions.canChangeUserRole(
        userWithOrganizations,
        userId,
        selectedOrganization.id,
        currentRole,
      )
    ) {
      showError(
        t('admin.organizations.errors.noPermissionChangeRole'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    try {
      await organizationsAPI.updateMemberRole(
        selectedOrganization.id,
        userId,
        newRole,
      )
      await loadOrganizationData()
      addToast(t('toasts.admin.memberRoleUpdated'), 'success')
    } catch (error) {
      console.error('Failed to update role:', error)
      showError(
        t('admin.organizations.errors.updateRoleFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    }
  }

  const handleEditOrgSave = async () => {
    if (!selectedOrganization) return

    if (
      !UserOrganizationPermissions.canEditOrganization(
        userWithOrganizations,
        selectedOrganization.id,
      )
    ) {
      showError(
        t('admin.organizations.errors.noPermissionEdit'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    try {
      setOrgUpdateLoading(true)
      await apiClient.updateOrganization(selectedOrganization.id, {
        name: editOrgName,
        description: editOrgDescription,
      })

      // Merge into the local selection: the detail card reads
      // selectedOrganization, which refreshOrganizations() does not touch,
      // and the PUT response carries no user_role to adopt wholesale.
      setSelectedOrganization((prev) =>
        prev
          ? { ...prev, name: editOrgName, description: editOrgDescription }
          : prev,
      )
      await refreshOrganizations()
      setIsEditingOrg(false)
      addToast(t('toasts.admin.orgUpdated'), 'success')
    } catch (error) {
      console.error('Failed to update organization:', error)
      showError(
        t('admin.organizations.errors.updateFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    } finally {
      setOrgUpdateLoading(false)
    }
  }

  const handleDeleteOrganization = async () => {
    if (!selectedOrganization) return

    if (
      !UserOrganizationPermissions.canDeleteOrganization(userWithOrganizations)
    ) {
      showError(
        t('admin.organizations.errors.noPermissionDelete'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    const confirmed = await confirmDelete(
      `organization "${selectedOrganization.name}"`,
    )

    if (!confirmed) return

    try {
      await apiClient.deleteOrganization(selectedOrganization.id)
      await refreshOrganizations()
      setSelectedOrganization(null)
      addToast(t('toasts.admin.orgDeleted'), 'success')
    } catch (error) {
      console.error('Failed to delete organization:', error)
      showError(
        t('admin.organizations.errors.deleteFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    }
  }

  const handleCancelInvitation = async (invitationId: string) => {
    if (!selectedOrganization) return

    try {
      await apiClient.cancelInvitation(invitationId)
      await loadOrganizationData()
      addToast(t('toasts.admin.invitationCancelled'), 'success')
    } catch (error) {
      console.error('Failed to cancel invitation:', error)
      showError(
        t('admin.organizations.errors.cancelInvitationFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    }
  }

  // Re-queues the invitation mail. Reuses the existing token, so a link the
  // recipient already has keeps working. The server refuses a second resend
  // within a minute and returns 429.
  const handleResendInvitation = async (invitationId: string) => {
    if (!selectedOrganization) return

    setResendingInvitations((ids) => [...ids, invitationId])
    try {
      await apiClient.resendInvitation(invitationId)
      await loadOrganizationData()
      addToast(t('admin.invitationDelivery.resendSuccess'), 'success')
    } catch (error) {
      console.error('Failed to resend invitation:', error)
      showError(
        error instanceof Error
          ? error.message
          : t('admin.invitationDelivery.resendFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    } finally {
      setResendingInvitations((ids) => ids.filter((id) => id !== invitationId))
    }
  }

  // The server caps /manage/users at 500 rows (newest first), so the search
  // must be pushed to SQL — filtering client-side over a truncated window
  // silently hides older users once the user count exceeds the cap.
  const userFetchSeq = useRef(0)
  const loadAllUsers = useCallback(
    async (search?: string) => {
      const seq = ++userFetchSeq.current
      try {
        const users = await organizationsAPI.getAllUsers(
          search ? { search } : undefined,
        )
        if (seq !== userFetchSeq.current) return // stale response
        // Filter out users who are already members
        const memberIds = members.map((m) => m.user_id)
        const availableUsers = users.filter((u) => !memberIds.includes(u.id))
        setAllUsers(availableUsers)
      } catch (error) {
        if (seq !== userFetchSeq.current) return
        console.error('Failed to load users:', error)
        showError(
          t('admin.organizations.errors.loadUsersFailed'),
          t('admin.organizations.errors.errorTitle'),
        )
      }
    },
    [members, showError, t],
  )

  const debouncedUserSearch = useDebouncedValue(userSearchQuery, 300)
  useEffect(() => {
    if (!showAddUserModal) return
    loadAllUsers(debouncedUserSearch.trim() || undefined)
  }, [showAddUserModal, debouncedUserSearch, loadAllUsers])

  const handleAddExistingUser = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedOrganization || !selectedUserId) return

    if (
      !UserOrganizationPermissions.canInviteToOrganization(
        userWithOrganizations,
        selectedOrganization.id,
      )
    ) {
      showError(
        t('admin.organizations.errors.noPermissionAdd'),
        t('admin.organizations.errors.errorTitle'),
      )
      return
    }

    try {
      setAddingUser(true)
      await organizationsAPI.addUserToOrganization(
        selectedOrganization.id,
        selectedUserId,
        selectedUserRole,
      )
      // Optionally also put them into a group with their group role.
      if (addUserGroupId) {
        await organizationsAPI.addGroupMember(
          selectedOrganization.id,
          addUserGroupId,
          { user_id: selectedUserId, role: addUserGroupRole },
        )
      }

      await loadOrganizationData()
      addToast(t('toasts.admin.userAdded'), 'success')
      closeAddUserModal()
    } catch (error: any) {
      console.error('Failed to add user:', error)
      showError(
        error.response?.data?.detail ||
          t('admin.organizations.errors.addUserFailed'),
        t('admin.organizations.errors.errorTitle'),
      )
    } finally {
      setAddingUser(false)
    }
  }

  const openAddUserModal = () => {
    // The search effect fires the initial (unfiltered) fetch on open.
    setShowAddUserModal(true)
  }

  const closeAddUserModal = () => {
    setShowAddUserModal(false)
    setSelectedUserId('')
    setSelectedUserRole('ANNOTATOR')
    setUserSearchQuery('')
    setAddUserGroupId('')
    setAddUserGroupRole('ANNOTATOR')
  }

  const canManageOrg = selectedOrganization
    ? UserOrganizationPermissions.canManageOrganization(
        userWithOrganizations,
        selectedOrganization.id,
      )
    : false

  // Group-admin status for the selected org, straight from the auth
  // context's /auth/me/contexts data (each org entry carries the caller's
  // group memberships with their group role; ORG_ADMIN = group admin).
  const isGroupAdminOfSelectedOrg = useMemo(() => {
    if (!selectedOrganization) return false
    const entry = organizations.find(
      (org) => org.id === selectedOrganization.id,
    )
    return Boolean(entry?.groups?.some((group) => group.role === 'ORG_ADMIN'))
  }, [organizations, selectedOrganization])

  // The selected org's active groups the caller administers. Group admins
  // manage the LMS connections scoped to these groups.
  const adminGroupIds = useMemo(() => {
    if (!selectedOrganization) return []
    const entry = organizations.find(
      (org) => org.id === selectedOrganization.id,
    )
    return (entry?.groups ?? [])
      .filter(
        (group) => group.role === 'ORG_ADMIN' && group.is_active !== false,
      )
      .map((group) => group.id)
  }, [organizations, selectedOrganization])

  // The caller's own role in the selected org. The LMS panel uses it to cap
  // the org role a group admin may give LMS teachers.
  const selectedOrgRole = useMemo(() => {
    if (!selectedOrganization) return null
    const role = organizations.find(
      (org) => org.id === selectedOrganization.id,
    )?.role
    return role === 'ORG_ADMIN' ||
      role === 'CONTRIBUTOR' ||
      role === 'ANNOTATOR'
      ? role
      : null
  }, [organizations, selectedOrganization])

  // LMS connections live in the extended edition (OrgLtiPanel slot); without
  // the slot the menu item is not offered. Org admins manage all of the
  // org's connections, group admins those of their active groups,
  // superadmins everything. The API enforces the same scope.
  const canDeleteOrg = UserOrganizationPermissions.canDeleteOrganization(
    userWithOrganizations,
  )
  const showLtiMenuItem = Boolean(
    OrgLtiPanel && (canManageOrg || adminGroupIds.length > 0),
  )
  const showOcrModelMenuItem = Boolean(
    OrgOcrModelPanel && handwritingOcrEnabled && canManageOrg,
  )
  const showToolProvidersMenuItem = Boolean(
    OrgToolProvidersPanel && examToolsEnabled && canManageOrg,
  )
  // Access keys (bgr_...) for scripts and the API: org admins, and group
  // admins for their groups, while the public_api feature is on.
  const showAccessKeysMenuItem = Boolean(
    publicApiEnabled && (canManageOrg || isGroupAdminOfSelectedOrg),
  )

  // A group admin without org-admin rights may only invite into one of
  // their own groups; the org role is then fixed to ANNOTATOR, the group
  // role is free (up to group Admin).
  const inviteViaGroupOnly = !canManageOrg && isGroupAdminOfSelectedOrg
  const inviteAdminGroups = useMemo(
    () =>
      inviteGroups.filter(
        (group) => group.my_role === 'ORG_ADMIN' && group.is_active,
      ),
    [inviteGroups],
  )
  const inviteSelectableGroups = useMemo(
    () =>
      inviteViaGroupOnly
        ? inviteAdminGroups
        : inviteGroups.filter((group) => group.is_active),
    [inviteViaGroupOnly, inviteAdminGroups, inviteGroups],
  )

  const addUserSelectableGroups = useMemo(
    () => inviteGroups.filter((group) => group.is_active),
    [inviteGroups],
  )

  // Load the org's groups when an invite modal opens (defensive: a failing
  // groups endpoint simply leaves the invite modals group-less).
  useEffect(() => {
    if (!showInviteModal && !showBulkInviteModal && !showAddUserModal) return
    if (!selectedOrganization) return
    let cancelled = false
    ;(async () => {
      try {
        const rows = await organizationsAPI.getGroups(selectedOrganization.id)
        if (!cancelled) setInviteGroups(Array.isArray(rows) ? rows : [])
      } catch {
        if (!cancelled) setInviteGroups([])
      }
    })()
    return () => {
      cancelled = true
    }
  }, [
    showInviteModal,
    showBulkInviteModal,
    showAddUserModal,
    selectedOrganization,
  ])

  // Group-only inviters have no org-wide option — pin the select to one of
  // their admin groups once the group list is in.
  useEffect(() => {
    if (!showInviteModal && !showBulkInviteModal) return
    if (!inviteViaGroupOnly) return
    if (inviteAdminGroups.length === 0) return
    if (
      !inviteGroupId ||
      !inviteAdminGroups.some((group) => group.id === inviteGroupId)
    ) {
      setInviteGroupId(inviteAdminGroups[0].id)
    }
  }, [
    showInviteModal,
    showBulkInviteModal,
    inviteViaGroupOnly,
    inviteAdminGroups,
    inviteGroupId,
  ])

  // Reset the shared group selection whenever both invite modals are closed.
  useEffect(() => {
    if (!showInviteModal && !showBulkInviteModal) {
      setInviteGroupId('')
      setInviteGroupRole('ANNOTATOR')
    }
  }, [showInviteModal, showBulkInviteModal])

  const inviteGroupDisplayValue = (groupId: string) =>
    groupId === ''
      ? t('admin.organizations.groups.inviteGroupNone')
      : inviteGroups.find((group) => group.id === groupId)?.name || groupId

  // Choosing a group makes Annotator the default org role: the group role
  // carries what the invitee may do on the group's projects.
  const handleInviteGroupChange = (groupId: string) => {
    if (groupId && !inviteGroupId) {
      setInviteRole('ANNOTATOR')
      setBulkRole('ANNOTATOR')
    }
    setInviteGroupId(groupId)
  }

  // One role select (Annotator / Contributor / optional Admin).
  const renderRoleSelect = ({
    value,
    onChange,
    allowAdmin,
    testId,
    label,
  }: {
    value: OrganizationRole
    onChange: (role: OrganizationRole) => void
    allowAdmin: boolean
    testId: string
    label: string
  }) => (
    <div className="mb-4" data-testid={testId}>
      <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
        {label}
      </label>
      <Select
        value={value}
        onValueChange={(v) => onChange(v as OrganizationRole)}
        displayValue={roleLabel(value)}
      >
        <SelectTrigger>
          <SelectValue placeholder={t('admin.organizations.roleAnnotator')} />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="ANNOTATOR">
            {t('admin.organizations.roleAnnotator')}
          </SelectItem>
          <SelectItem value="CONTRIBUTOR">
            {t('admin.organizations.roleContributor')}
          </SelectItem>
          {allowAdmin && (
            <SelectItem value="ORG_ADMIN">
              {t('admin.organizations.roleAdmin')}
            </SelectItem>
          )}
        </SelectContent>
      </Select>
    </div>
  )

  // Group + role fields shared by the single and the bulk invite modal.
  // Without a group only the org role is asked (as before). With a group
  // the group role comes first and the org role is labelled as such; group
  // admins (group-only mode) cannot set the org role, it stays Annotator.
  const renderInviteRoleFields = (
    prefix: 'invite' | 'bulk-invite',
    orgRole: OrganizationRole,
    setOrgRole: (role: OrganizationRole) => void,
  ) => (
    <>
      {inviteSelectableGroups.length > 0 && (
        <div className="mb-4" data-testid={`${prefix}-group-section`}>
          <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
            {t('admin.organizations.groups.inviteGroupLabel')}
          </label>
          <Select
            searchable
            value={inviteGroupId}
            onValueChange={handleInviteGroupChange}
            displayValue={inviteGroupDisplayValue(inviteGroupId)}
          >
            <SelectTrigger>
              <SelectValue
                placeholder={t('admin.organizations.groups.inviteGroupNone')}
              />
            </SelectTrigger>
            <SelectContent>
              {!inviteViaGroupOnly && (
                <SelectItem pinned value="">
                  {t('admin.organizations.groups.inviteGroupNone')}
                </SelectItem>
              )}
              {inviteSelectableGroups.map((group) => (
                <SelectItem key={group.id} value={group.id}>
                  {group.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      {inviteGroupId &&
        renderRoleSelect({
          value: inviteGroupRole,
          onChange: setInviteGroupRole,
          allowAdmin: true,
          testId: `${prefix}-group-role-section`,
          label: t('admin.organizations.groups.groupRoleLabel'),
        })}
      {!(inviteGroupId && inviteViaGroupOnly) &&
        renderRoleSelect({
          value: orgRole,
          onChange: setOrgRole,
          allowAdmin: !inviteViaGroupOnly,
          testId: `${prefix}-org-role-section`,
          label: inviteGroupId
            ? t('admin.organizations.groups.orgRoleLabel')
            : t('admin.organizations.role'),
        })}
      {inviteGroupId && (
        <p
          className="-mt-2 mb-4 text-xs text-zinc-500 dark:text-zinc-400"
          data-testid={`${prefix}-role-hint`}
        >
          {inviteViaGroupOnly
            ? t('admin.organizations.groups.groupOnlyOrgRoleHint')
            : t('admin.organizations.groups.roleScopeHint')}
        </p>
      )}
    </>
  )

  return (
    <div className="space-y-6">
      {/* Organization Selector and Actions */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <OrganizationSwitcher
          organizations={Array.isArray(organizations) ? organizations : []}
          selectedOrganization={selectedOrganization}
          onSelect={(org) => {
            setSelectedOrganization(org)
            // Update URL without triggering navigation
            const params = new URLSearchParams(window.location.search)
            params.set('org', org.id)
            window.history.replaceState(
              null,
              '',
              `${window.location.pathname}?${params.toString()}`,
            )
          }}
        />

        <div className="flex flex-wrap gap-2">
          {selectedOrganization &&
            (canManageOrg || isGroupAdminOfSelectedOrg) && (
              <Button
                onClick={() => setShowGroupsModal(true)}
                variant="outline"
                data-testid="org-groups-button"
              >
                <UserGroupIcon className="h-4 w-4" />
                {t('admin.organizations.groups.button')}
              </Button>
            )}
          {selectedOrganization &&
            (canManageOrg || isGroupAdminOfSelectedOrg) && (
              <Button
                onClick={() => setShowApiKeysModal(true)}
                variant="outline"
                data-testid="org-api-keys-button"
              >
                <KeyIcon className="h-4 w-4" />
                {t('admin.organizations.apiKeys')}
              </Button>
            )}
          {selectedOrganization &&
            (canManageOrg ||
              showLtiMenuItem ||
              showAccessKeysMenuItem ||
              canDeleteOrg) && (
              <Menu as="div" className="relative inline-block text-left">
                <Menu.Button
                  as={Button}
                  variant="outline"
                  data-testid="org-more-button"
                >
                  {t('admin.organizations.more')}
                  <ChevronDownIcon className="h-4 w-4" />
                </Menu.Button>
                <Menu.Items className="absolute right-0 z-10 mt-2 w-56 origin-top-right rounded-lg bg-white p-1 shadow-lg ring-1 ring-black/5 transition duration-100 ease-out focus:outline-none data-closed:scale-95 data-closed:transform data-closed:opacity-0 dark:bg-zinc-900">
                  {canManageOrg && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => {
                            setEditOrgName(selectedOrganization.name)
                            setEditOrgDescription(
                              selectedOrganization.description || '',
                            )
                            setIsEditingOrg(true)
                          }}
                          data-testid="org-edit-button"
                        >
                          <PencilIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.editOrganization')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {canManageOrg && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowStorageConnectionsModal(true)}
                          data-testid="org-storage-button"
                        >
                          <CloudIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.storageConnections')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {canManageOrg && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowJurisdictionModal(true)}
                          data-testid="org-jurisdiction-button"
                        >
                          <ScaleIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.jurisdiction.label')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {canManageOrg && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowRealNamesModal(true)}
                          data-testid="org-real-names-button"
                        >
                          <IdentificationIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.realNames.menuLabel')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {showOcrModelMenuItem && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowOcrModelPanel(true)}
                          data-testid="org-ocr-model-button"
                        >
                          <DocumentMagnifyingGlassIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.ocrModel')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {showToolProvidersMenuItem && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowToolProvidersPanel(true)}
                          data-testid="org-tool-providers-button"
                        >
                          <BookOpenIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.toolProviders')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {showLtiMenuItem && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowLtiPanel(true)}
                          data-testid="org-lti-button"
                        >
                          <AcademicCapIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.lmsIntegration')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {showAccessKeysMenuItem && (
                    <Menu.Item>
                      {({ active }) => (
                        <button
                          className={`${
                            active ? 'bg-zinc-100 dark:bg-zinc-800' : ''
                          } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-zinc-900 dark:text-white`}
                          onClick={() => setShowAccessKeysModal(true)}
                          data-testid="org-access-keys-button"
                        >
                          <CommandLineIcon className="h-4 w-4 text-zinc-500 dark:text-zinc-400" />
                          {t('admin.organizations.accessKeys')}
                        </button>
                      )}
                    </Menu.Item>
                  )}
                  {canDeleteOrg && (
                    <>
                      <div className="my-1 h-px bg-zinc-200 dark:bg-zinc-700" />
                      <Menu.Item>
                        {({ active }) => (
                          <button
                            className={`${
                              active ? 'bg-red-50 dark:bg-red-950/40' : ''
                            } group flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-red-600 dark:text-red-400`}
                            onClick={handleDeleteOrganization}
                            data-testid="org-delete-button"
                          >
                            <TrashIcon className="h-4 w-4" />
                            {t('admin.organizations.deleteOrganization')}
                          </button>
                        )}
                      </Menu.Item>
                    </>
                  )}
                </Menu.Items>
              </Menu>
            )}
          {canCreateOrganization && (
            <Button
              onClick={() => setShowCreateOrgModal(true)}
              variant="primary"
            >
              <PlusIcon className="h-4 w-4" />
              {t('admin.organizations.createOrganization')}
            </Button>
          )}
        </div>
      </div>

      {/* The LTI panel (extended slot) owns its own dialog; it is opened from
          the "Mehr" menu above and mounted here, outside the menu, so the
          dialog survives the menu closing. */}
      {selectedOrganization && showLtiMenuItem && OrgLtiPanel && (
        <OrgLtiPanel
          organizationId={selectedOrganization.id}
          organizationName={selectedOrganization.name}
          open={showLtiPanel}
          onOpenChange={setShowLtiPanel}
          hideTrigger
          isAdmin={canManageOrg}
          canManageGroups={adminGroupIds.length > 0}
          isSuperadmin={Boolean(currentUser?.is_superadmin)}
          adminGroupIds={adminGroupIds}
          orgRole={selectedOrgRole}
        />
      )}

      {selectedOrganization ? (
        <div className="space-y-6">
          {/* Organization Info */}
          <Card>
            <div className="p-6">
              <div className="flex items-start justify-between">
                <div className="flex items-start">
                  <BuildingOfficeIcon className="mt-1 mr-3 h-8 w-8 text-zinc-400 dark:text-zinc-500" />
                  <div className="flex-1">
                    {isEditingOrg ? (
                      <div className="space-y-3">
                        <Input
                          type="text"
                          value={editOrgName}
                          onChange={(e) => setEditOrgName(e.target.value)}
                        />
                        <Textarea
                          value={editOrgDescription}
                          onChange={(e) =>
                            setEditOrgDescription(e.target.value)
                          }
                          rows={2}
                        />
                        <div className="flex space-x-2">
                          <Button
                            onClick={handleEditOrgSave}
                            disabled={orgUpdateLoading}
                            variant="primary"
                          >
                            {orgUpdateLoading
                              ? t('admin.organizations.saving')
                              : t('admin.organizations.save')}
                          </Button>
                          <Button
                            onClick={() => setIsEditingOrg(false)}
                            variant="outline"
                          >
                            {t('admin.organizations.cancel')}
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <>
                        <h3 className="text-lg font-semibold text-zinc-900 dark:text-zinc-100">
                          {selectedOrganization.name}
                        </h3>
                        <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
                          {selectedOrganization.description ||
                            t('admin.organizations.noDescription')}
                        </p>
                        <div className="mt-2 flex items-center gap-4 text-sm">
                          <span className="text-zinc-500 dark:text-zinc-400">
                            <UserGroupIcon className="mr-1 inline h-4 w-4" />
                            {t('admin.organizations.membersCount', {
                              count: members.length,
                            })}
                          </span>
                          {selectedOrganization.user_role && (
                            <Badge variant="secondary">
                              {t('admin.organizations.yourRole', {
                                role: roleLabel(selectedOrganization.user_role),
                              })}
                            </Badge>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </Card>

          {/* Members Section */}
          <Card>
            <div className="border-b border-zinc-200 p-4 dark:border-zinc-700">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="font-semibold text-zinc-900 dark:text-white">
                  {t('admin.organizations.members')}
                </h3>
                {(canManageOrg || isGroupAdminOfSelectedOrg) && (
                  <div className="flex flex-wrap gap-2">
                    <Button
                      onClick={() => setShowInviteModal(true)}
                      variant="primary"
                    >
                      <UserPlusIcon className="h-4 w-4" />
                      {t('admin.organizations.inviteMember')}
                    </Button>
                    {UserOrganizationPermissions.canManageGlobalUsers(
                      userWithOrganizations,
                    ) && (
                      <Button onClick={openAddUserModal} variant="primary">
                        <UserGroupIcon className="h-4 w-4" />
                        {t('admin.organizations.addExistingUser')}
                      </Button>
                    )}
                  </div>
                )}
              </div>
            </div>

            {loadingMembers ? (
              <div className="p-6 text-center text-zinc-500 dark:text-zinc-400">
                {t('admin.organizations.loadingMembers')}
              </div>
            ) : (
              <>
                <div className="px-4 pt-4">
                  <FilterToolbar
                    searchValue={memberSearch}
                    onSearchChange={setMemberSearch}
                    searchPlaceholder={t(
                      'admin.organizations.filters.memberSearchPlaceholder',
                    )}
                    searchLabel={t('common.filters.search')}
                    filtersLabel={t('common.filters.filters')}
                    hasActiveFilters={memberHasActiveFilters}
                    onClearFilters={clearMemberFilters}
                    clearLabel={t('common.filters.clearAll')}
                  >
                    <FilterToolbar.Field
                      label={t('admin.organizations.filters.role')}
                    >
                      <Select
                        value={memberRoleFilter}
                        onValueChange={(v) =>
                          setMemberRoleFilter(v as typeof memberRoleFilter)
                        }
                      >
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="all">
                            {t('common.filters.all')}
                          </SelectItem>
                          <SelectItem value="ANNOTATOR">
                            {t('admin.organizations.roleAnnotator')}
                          </SelectItem>
                          <SelectItem value="CONTRIBUTOR">
                            {t('admin.organizations.roleContributor')}
                          </SelectItem>
                          <SelectItem value="ORG_ADMIN">
                            {t('admin.organizations.roleAdmin')}
                          </SelectItem>
                        </SelectContent>
                      </Select>
                    </FilterToolbar.Field>

                    <FilterToolbar.Field
                      label={t('admin.organizations.filters.verification')}
                    >
                      <Select
                        value={memberVerificationFilter}
                        onValueChange={(v) =>
                          setMemberVerificationFilter(
                            v as typeof memberVerificationFilter,
                          )
                        }
                      >
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="all">
                            {t('common.filters.all')}
                          </SelectItem>
                          <SelectItem value="verified">
                            {t('admin.organizations.filters.verified')}
                          </SelectItem>
                          <SelectItem value="unverified">
                            {t('admin.organizations.filters.unverified')}
                          </SelectItem>
                        </SelectContent>
                      </Select>
                    </FilterToolbar.Field>
                  </FilterToolbar>
                </div>

                <div className="divide-y divide-zinc-200 dark:divide-zinc-700">
                  {filteredMembers.length === 0 && members.length > 0 && (
                    <div className="p-6 text-center text-sm text-zinc-500 dark:text-zinc-400">
                      {t('admin.organizations.filters.noMatches')}
                    </div>
                  )}
                  {filteredMembers.map((member) => (
                    <div
                      key={member.user_id}
                      className="flex flex-wrap items-center justify-between gap-2 p-4"
                    >
                      <div className="flex items-center">
                        <div className="flex h-10 w-10 items-center justify-center rounded-full bg-zinc-300 dark:bg-zinc-600">
                          <span className="text-sm font-medium text-zinc-700 dark:text-zinc-200">
                            {member.user_name?.charAt(0).toUpperCase()}
                          </span>
                        </div>
                        <div className="ml-3">
                          <p className="font-medium text-zinc-900 dark:text-white">
                            {member.user_name}
                            <LmsMemberBadge
                              is_lms_account={member.is_lms_account}
                              is_pseudonymized={member.is_pseudonymized}
                              data-testid={`member-lms-badge-${member.user_id}`}
                            />
                            <RealNameMarker
                              shown={member.real_name_via_admin_setting}
                              data-testid={`member-real-name-${member.user_id}`}
                            />
                          </p>
                          <p className="text-sm text-zinc-500 dark:text-zinc-400">
                            <MemberEmail
                              email={member.user_email}
                              hidden={member.is_pseudonymized}
                            />
                          </p>
                          {member.groups && member.groups.length > 0 && (
                            <div className="mt-1 flex flex-wrap gap-1">
                              {member.groups.map((group) => (
                                <span
                                  key={group.id}
                                  data-testid={`member-group-chip-${member.user_id}-${group.id}`}
                                  title={t(
                                    'admin.organizations.groups.memberChipTitle',
                                    {
                                      group: group.name,
                                      role: roleLabel(group.role),
                                    },
                                  )}
                                  className="inline-flex items-center gap-1 rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300"
                                >
                                  {group.name}
                                  {group.role && (
                                    <span
                                      className={
                                        group.role === 'ORG_ADMIN'
                                          ? 'text-emerald-700 dark:text-emerald-400'
                                          : 'text-zinc-500 dark:text-zinc-400'
                                      }
                                    >
                                      {'· '}
                                      {roleLabel(group.role)}
                                    </span>
                                  )}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-2">
                        {canManageOrg && member.user_id !== currentUser?.id ? (
                          <Select
                            value={member.role}
                            onValueChange={(v) =>
                              handleChangeRole(
                                member.user_id,
                                v as any,
                                member.role,
                              )
                            }
                            disabled={
                              !UserOrganizationPermissions.canChangeUserRole(
                                userWithOrganizations,
                                member.user_id,
                                selectedOrganization.id,
                                member.role,
                              )
                            }
                            displayValue={
                              member.role === 'ANNOTATOR'
                                ? t('admin.organizations.roleAnnotator')
                                : member.role === 'CONTRIBUTOR'
                                  ? t('admin.organizations.roleContributor')
                                  : t('admin.organizations.roleAdmin')
                            }
                          >
                            <SelectTrigger>
                              <SelectValue
                                placeholder={t(
                                  'admin.organizations.roleAnnotator',
                                )}
                              />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="ANNOTATOR">
                                {t('admin.organizations.roleAnnotator')}
                              </SelectItem>
                              <SelectItem value="CONTRIBUTOR">
                                {t('admin.organizations.roleContributor')}
                              </SelectItem>
                              <SelectItem value="ORG_ADMIN">
                                {t('admin.organizations.roleAdmin')}
                              </SelectItem>
                            </SelectContent>
                          </Select>
                        ) : (
                          <Badge
                            variant="secondary"
                            data-testid={`member-role-badge-${member.user_id}`}
                          >
                            {roleLabel(member.role)}
                          </Badge>
                        )}

                        {canManageOrg &&
                          member.user_id !== currentUser?.id &&
                          UserOrganizationPermissions.canRemoveMember(
                            userWithOrganizations,
                            member.user_id,
                            selectedOrganization.id,
                            member.role,
                          ) && (
                            <button
                              onClick={() =>
                                handleRemoveMember(member.user_id, member.role)
                              }
                              className="text-red-600 hover:text-red-800 dark:text-red-400 dark:hover:text-red-300"
                            >
                              <TrashIcon className="h-4 w-4" />
                            </button>
                          )}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </Card>

          {/* Pending Invitations */}
          {invitations.length > 0 && (
            <Card>
              <div className="border-b border-zinc-200 p-4 dark:border-zinc-700">
                <h3 className="font-semibold text-zinc-900 dark:text-white">
                  {t('admin.organizations.pendingInvitations')}
                </h3>
              </div>
              <div className="divide-y divide-zinc-200 dark:divide-zinc-700">
                {invitations.map((invitation) => (
                  <div
                    key={invitation.id}
                    className="flex flex-wrap items-center justify-between gap-2 p-4"
                  >
                    <div className="flex items-center">
                      <EnvelopeIcon className="h-5 w-5 text-zinc-400" />
                      <div className="ml-3">
                        <p className="font-medium text-zinc-900 dark:text-white">
                          {invitation.email}
                        </p>
                        <p className="text-sm text-zinc-500 dark:text-zinc-400">
                          {t('admin.organizations.invitedAs', {
                            role: invitation.role,
                          })}
                        </p>
                        {invitation.group_id && invitation.group_role && (
                          <p
                            className="text-sm text-zinc-500 dark:text-zinc-400"
                            data-testid={`invitation-group-role-${invitation.id}`}
                          >
                            {t('admin.organizations.groups.invitedGroupRole', {
                              role: roleLabel(invitation.group_role),
                            })}
                          </p>
                        )}
                        <div className="mt-1">
                          <InvitationDeliveryBadge invitation={invitation} />
                        </div>
                      </div>
                    </div>
                    {canManageOrg && (
                      <div className="flex items-center gap-3">
                        <button
                          onClick={() => handleResendInvitation(invitation.id)}
                          disabled={resendingInvitations.includes(
                            invitation.id,
                          )}
                          className="text-sm text-emerald-600 hover:text-emerald-700 disabled:opacity-50 dark:text-emerald-400 dark:hover:text-emerald-300"
                        >
                          {resendingInvitations.includes(invitation.id)
                            ? t('admin.invitationDelivery.resending')
                            : t('admin.invitationDelivery.resend')}
                        </button>
                        <button
                          onClick={() => handleCancelInvitation(invitation.id)}
                          className="text-red-600 hover:text-red-800 dark:text-red-400 dark:hover:text-red-300"
                        >
                          <XMarkIcon className="h-4 w-4" />
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </Card>
          )}

          {/* Invite links and QR codes into the organization */}
          {canManageOrg && (
            <Card data-testid="org-invite-links-card">
              <div className="border-b border-zinc-200 p-4 dark:border-zinc-700">
                <h3 className="font-semibold text-zinc-900 dark:text-white">
                  {t('inviteLinks.title')}
                </h3>
              </div>
              <div className="p-4">
                <InviteLinks
                  key={selectedOrganization.id}
                  organizationId={selectedOrganization.id}
                  targetName={selectedOrganization.name}
                />
              </div>
            </Card>
          )}

          {/* Organization API Keys Modal (Issue #1180) */}
          {selectedOrganization && (
            <OrgApiKeys
              organizationId={selectedOrganization.id}
              isAdmin={canManageOrg}
              canManageGroups={isGroupAdminOfSelectedOrg}
              open={showApiKeysModal}
              onOpenChange={setShowApiKeysModal}
            />
          )}

          {/* Access keys for the public /api/v1 (bgr_...) */}
          {selectedOrganization && publicApiEnabled && (
            <OrgAccessKeys
              organizationId={selectedOrganization.id}
              isAdmin={canManageOrg}
              canManageGroups={adminGroupIds.length > 0}
              adminGroupIds={adminGroupIds}
              open={showAccessKeysModal}
              onOpenChange={setShowAccessKeysModal}
            />
          )}

          {/* Organization storage connections (cloud imports) */}
          {selectedOrganization && (
            <OrgStorageConnections
              organizationId={selectedOrganization.id}
              isAdmin={canManageOrg}
              open={showStorageConnectionsModal}
              onOpenChange={setShowStorageConnectionsModal}
            />
          )}

          {/* Organization jurisdiction (project types the wizard offers) */}
          {selectedOrganization && canManageOrg && (
            <OrgJurisdictionSetting
              organization={selectedOrganization}
              open={showJurisdictionModal}
              onOpenChange={setShowJurisdictionModal}
              onSaved={async (jurisdiction) => {
                setSelectedOrganization((prev) =>
                  prev ? { ...prev, jurisdiction } : prev,
                )
                await refreshOrganizations()
              }}
            />
          )}

          {/* Real names for admins (org admins and superadmins) */}
          {selectedOrganization && canManageOrg && (
            <OrgRealNamesSetting
              organizationId={selectedOrganization.id}
              open={showRealNamesModal}
              onOpenChange={setShowRealNamesModal}
            />
          )}

          {/* Exam tool providers the org connects to (extended slot) */}
          {selectedOrganization &&
            showToolProvidersMenuItem &&
            OrgToolProvidersPanel && (
              <OrgToolProvidersPanel
                organizationId={selectedOrganization.id}
                organizationName={selectedOrganization.name}
                settings={selectedOrganization.settings}
                open={showToolProvidersPanel}
                onOpenChange={setShowToolProvidersPanel}
                onSaved={async () => {
                  await refreshOrganizations()
                }}
              />
            )}

          {/* Default model for handwritten uploads (extended slot) */}
          {selectedOrganization && showOcrModelMenuItem && OrgOcrModelPanel && (
            <OrgOcrModelPanel
              organizationId={selectedOrganization.id}
              organizationName={selectedOrganization.name}
              settings={selectedOrganization.settings}
              open={showOcrModelPanel}
              onOpenChange={setShowOcrModelPanel}
              onSaved={async (modelId: string | null) => {
                setSelectedOrganization((prev) =>
                  prev
                    ? {
                        ...prev,
                        settings: {
                          ...(prev.settings || {}),
                          handwriting_ocr_model: modelId,
                        },
                      }
                    : prev,
                )
                await refreshOrganizations()
              }}
            />
          )}

          {/* Organization Groups Modal */}
          {selectedOrganization && (
            <OrgGroups
              organizationId={selectedOrganization.id}
              isAdmin={canManageOrg}
              canManageGroups={isGroupAdminOfSelectedOrg}
              organizationJurisdiction={selectedOrganization.jurisdiction}
              onJurisdictionSaved={refreshOrganizations}
              open={showGroupsModal}
              onOpenChange={setShowGroupsModal}
            />
          )}
        </div>
      ) : (
        <Card>
          <div className="p-6 text-center text-zinc-500 dark:text-zinc-400">
            {organizations && organizations.length > 0
              ? t('admin.organizations.selectToViewDetails')
              : t('admin.organizations.noOrganizations')}
          </div>
        </Card>
      )}

      {/* Create Organization Modal */}
      {showCreateOrgModal && (
        <div className="fixed inset-0 z-50 h-full w-full overflow-y-auto bg-black/30 dark:bg-black/50">
          <div className="relative top-20 mx-auto w-96 rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <div className="mt-3">
              <h3 className="mb-4 text-lg font-semibold text-zinc-900 dark:text-white">
                {t('admin.organizations.createNewOrganization')}
              </h3>
              <form onSubmit={handleCreateOrganization}>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('admin.organizations.name')}
                  </label>
                  <Input
                    type="text"
                    value={newOrgName}
                    onChange={(e) => setNewOrgName(e.target.value)}
                    required
                  />
                </div>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('admin.organizations.slug')}
                  </label>
                  <Input
                    type="text"
                    value={newOrgSlug}
                    onChange={(e) => setNewOrgSlug(e.target.value)}
                    required
                  />
                </div>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('admin.organizations.description')}
                  </label>
                  <Textarea
                    value={newOrgDescription}
                    onChange={(e) => setNewOrgDescription(e.target.value)}
                    rows={3}
                  />
                </div>
                <div className="flex justify-end space-x-3">
                  <Button
                    type="button"
                    onClick={() => setShowCreateOrgModal(false)}
                    variant="outline"
                  >
                    {t('admin.organizations.cancel')}
                  </Button>
                  <Button type="submit" disabled={loading} variant="primary">
                    {loading
                      ? t('admin.organizations.creating')
                      : t('admin.organizations.create')}
                  </Button>
                </div>
              </form>
            </div>
          </div>
        </div>
      )}

      {/* Add Existing User Modal */}
      {showAddUserModal && (
        <div className="fixed inset-0 z-50 h-full w-full overflow-y-auto bg-black/30 dark:bg-black/50">
          <div className="relative top-20 mx-auto w-96 rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <div className="mt-3">
              <h3 className="mb-4 text-lg font-semibold text-zinc-900 dark:text-white">
                {t('admin.organizations.addExistingUserToOrg')}
              </h3>
              <form onSubmit={handleAddExistingUser}>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('admin.organizations.searchUsers')}
                  </label>
                  <Input
                    type="text"
                    value={userSearchQuery}
                    onChange={(e) => setUserSearchQuery(e.target.value)}
                    placeholder={t('admin.organizations.searchByNameOrEmail')}
                  />
                </div>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('admin.organizations.selectUser')}
                  </label>
                  <Select
                    searchable
                    value={selectedUserId}
                    onValueChange={setSelectedUserId}
                    displayValue={
                      selectedUserId
                        ? (() => {
                            const u = allUsers.find(
                              (u) => u.id === selectedUserId,
                            )
                            return u
                              ? memberOptionLabel(u.name, u.email)
                              : undefined
                          })()
                        : undefined
                    }
                  >
                    <SelectTrigger className="w-full">
                      <SelectValue
                        placeholder={t('admin.organizations.selectAUser')}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      {allUsers
                        .filter(
                          (user) =>
                            userSearchQuery === '' ||
                            user.name
                              ?.toLowerCase()
                              .includes(userSearchQuery.toLowerCase()) ||
                            user.email
                              ?.toLowerCase()
                              .includes(userSearchQuery.toLowerCase()),
                        )
                        .map((user) => (
                          <SelectItem key={user.id} value={user.id}>
                            {memberOptionLabel(user.name, user.email)}
                          </SelectItem>
                        ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {addUserGroupId
                      ? t('admin.organizations.groups.orgRoleLabel')
                      : t('admin.organizations.role')}
                  </label>
                  <Select
                    value={selectedUserRole}
                    onValueChange={(v) => setSelectedUserRole(v as any)}
                    displayValue={
                      selectedUserRole === 'ANNOTATOR'
                        ? t('admin.organizations.roleAnnotator')
                        : selectedUserRole === 'CONTRIBUTOR'
                          ? t('admin.organizations.roleContributor')
                          : t('admin.organizations.roleAdmin')
                    }
                  >
                    <SelectTrigger>
                      <SelectValue
                        placeholder={t('admin.organizations.roleAnnotator')}
                      />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="ANNOTATOR">
                        {t('admin.organizations.roleAnnotator')}
                      </SelectItem>
                      <SelectItem value="CONTRIBUTOR">
                        {t('admin.organizations.roleContributor')}
                      </SelectItem>
                      <SelectItem value="ORG_ADMIN">
                        {t('admin.organizations.roleAdmin')}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                {addUserSelectableGroups.length > 0 && (
                  <div className="mb-4" data-testid="add-user-group-section">
                    <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                      {t('admin.organizations.groups.addUserGroupLabel')}
                    </label>
                    <Select
                      searchable
                      value={addUserGroupId}
                      onValueChange={setAddUserGroupId}
                      displayValue={inviteGroupDisplayValue(addUserGroupId)}
                    >
                      <SelectTrigger>
                        <SelectValue
                          placeholder={t(
                            'admin.organizations.groups.inviteGroupNone',
                          )}
                        />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem pinned value="">
                          {t('admin.organizations.groups.inviteGroupNone')}
                        </SelectItem>
                        {addUserSelectableGroups.map((group) => (
                          <SelectItem key={group.id} value={group.id}>
                            {group.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                )}
                {addUserGroupId && (
                  <>
                    {renderRoleSelect({
                      value: addUserGroupRole,
                      onChange: setAddUserGroupRole,
                      allowAdmin: true,
                      testId: 'add-user-group-role-section',
                      label: t('admin.organizations.groups.groupRoleLabel'),
                    })}
                    <p className="-mt-2 mb-4 text-xs text-zinc-500 dark:text-zinc-400">
                      {t('admin.organizations.groups.roleScopeHint')}
                    </p>
                  </>
                )}
                <div className="flex justify-end space-x-3">
                  <Button
                    type="button"
                    onClick={closeAddUserModal}
                    variant="outline"
                  >
                    {t('admin.organizations.cancel')}
                  </Button>
                  <Button
                    type="submit"
                    disabled={addingUser || !selectedUserId}
                    variant="primary"
                  >
                    {addingUser
                      ? t('admin.organizations.adding')
                      : t('admin.organizations.addUser')}
                  </Button>
                </div>
              </form>
            </div>
          </div>
        </div>
      )}

      {/* Invite Member Modal */}
      {showInviteModal && (
        <div className="fixed inset-0 z-50 h-full w-full overflow-y-auto bg-black/30 dark:bg-black/50">
          <div className="relative top-20 mx-auto w-96 rounded-2xl bg-white p-6 shadow-xl dark:bg-zinc-800">
            <div className="mt-3">
              <h3 className="mb-4 text-lg font-semibold text-zinc-900 dark:text-white">
                {t('admin.organizations.inviteMember')}
              </h3>
              <form onSubmit={handleInviteMember}>
                <div className="mb-4">
                  <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                    {t('admin.organizations.email')}
                  </label>
                  <Input
                    type="email"
                    value={inviteEmail}
                    onChange={(e) => setInviteEmail(e.target.value)}
                    required
                  />
                </div>
                {renderInviteRoleFields('invite', inviteRole, setInviteRole)}
                <div className="flex items-center justify-between">
                  <Button
                    type="button"
                    onClick={() => {
                      setBulkEmails('')
                      setBulkRole(inviteRole)
                      setShowBulkInviteModal(true)
                    }}
                    variant="text"
                  >
                    {t('admin.organizations.inviteMultiple')}
                  </Button>
                  <div className="flex justify-end space-x-3">
                    <Button
                      type="button"
                      onClick={() => setShowInviteModal(false)}
                      variant="outline"
                    >
                      {t('admin.organizations.cancel')}
                    </Button>
                    <Button type="submit" disabled={inviting} variant="primary">
                      {inviting
                        ? t('admin.organizations.sending')
                        : t('admin.organizations.sendInvitation')}
                    </Button>
                  </div>
                </div>
              </form>
            </div>
          </div>
        </div>
      )}

      <Dialog
        isOpen={showBulkInviteModal}
        onClose={() => setShowBulkInviteModal(false)}
        title={t('admin.organizations.bulkInviteTitle')}
        className="max-w-sm"
      >
        <form onSubmit={handleBulkInvite}>
          <div className="mb-4">
            <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
              {t('admin.organizations.bulkEmailsLabel')}
            </label>
            <Textarea
              value={bulkEmails}
              onChange={(e) => setBulkEmails(e.target.value)}
              rows={5}
              placeholder={t('admin.organizations.bulkEmailsPlaceholder')}
              required
            />
            <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
              {t('admin.organizations.bulkEmailsHelp')}
            </p>
          </div>
          {renderInviteRoleFields('bulk-invite', bulkRole, setBulkRole)}
          <div className="flex justify-end space-x-3">
            <Button
              type="button"
              onClick={() => setShowBulkInviteModal(false)}
              variant="outline"
            >
              {t('admin.organizations.cancel')}
            </Button>
            <Button type="submit" disabled={bulkInviting} variant="primary">
              {bulkInviting
                ? t('admin.organizations.bulkInviteSending')
                : t('admin.organizations.bulkInviteSubmit')}
            </Button>
          </div>
        </form>
      </Dialog>
    </div>
  )
}
