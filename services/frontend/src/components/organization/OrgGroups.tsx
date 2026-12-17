'use client'

import { InviteLinks } from '@/components/organization/InviteLinks'
import {
  LmsMemberBadge,
  MemberEmail,
  memberOptionLabel,
} from '@/components/organization/MemberIdentity'
import {
  GroupRealNamesSetting,
  RealNameMarker,
} from '@/components/organization/RealNamesSetting'
import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { Collapsible } from '@/components/shared/Collapsible'
import { Input } from '@/components/shared/Input'
import { ItemGroup } from '@/components/shared/ItemGroup'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/shared/Select'
import { useI18n } from '@/contexts/I18nContext'
import { useRefreshOnActivity } from '@/hooks/useRefreshOnActivity'
import {
  organizationsAPI,
  type OrganizationGroup,
  type OrganizationGroupMember,
} from '@/lib/api/organizations'
import type { OrganizationMember, OrganizationRole } from '@/lib/api/types'
import {
  isJurisdiction,
  JURISDICTIONS,
  orgJurisdiction,
  type Jurisdiction,
} from '@/lib/jurisdiction'
import { Dialog } from '@headlessui/react'
import {
  PencilIcon,
  TrashIcon,
  UserGroupIcon,
  XMarkIcon,
} from '@heroicons/react/24/outline'
import { useCallback, useEffect, useState } from 'react'

// A join (invitation or invite link) notifies the admins with this type.
const GROUP_JOIN_NOTIFICATION_TYPES = ['organization_invitation_accepted']

// Roster rows of LMS accounts carry the privacy flags and may withhold the
// email (the viewer sees the pseudonym); the API type says so.
type GroupMemberRow = OrganizationGroupMember

interface OrgGroupsProps {
  organizationId: string
  /** Org admin (or superadmin): full group CRUD + all member management. */
  isAdmin: boolean
  /** Group admin (group role Admin) of at least one group: member
   *  management for own groups. */
  canManageGroups?: boolean
  /** The organization's own jurisdiction, which groups follow by default. */
  organizationJurisdiction?: unknown
  /** After a group's jurisdiction changed (the wizard reads the contexts). */
  onJurisdictionSaved?: () => void | Promise<void>
  open: boolean
  onOpenChange: (open: boolean) => void
}

interface Message {
  type: 'success' | 'error'
  text: string
}

// Select value for "no override, follow the organization".
const INHERIT = '__inherit__'

// Localized labels for the roles (org and group roles share the enum).
const ROLE_LABEL_KEYS: Record<OrganizationRole, string> = {
  ANNOTATOR: 'admin.organizations.roleAnnotator',
  CONTRIBUTOR: 'admin.organizations.roleContributor',
  ORG_ADMIN: 'admin.organizations.roleAdmin',
}
const GROUP_ROLES: OrganizationRole[] = [
  'ANNOTATOR',
  'CONTRIBUTOR',
  'ORG_ADMIN',
]

export function OrgGroups({
  organizationId,
  isAdmin,
  canManageGroups = false,
  organizationJurisdiction,
  onJurisdictionSaved,
  open,
  onOpenChange,
}: OrgGroupsProps) {
  const { t } = useI18n()
  const roleLabel = (role?: string | null) =>
    role && role in ROLE_LABEL_KEYS
      ? t(ROLE_LABEL_KEYS[role as OrganizationRole])
      : (role ?? '')

  const [groups, setGroups] = useState<OrganizationGroup[]>([])
  const [groupsLoading, setGroupsLoading] = useState(false)
  const [message, setMessage] = useState<Message | null>(null)

  // Create form (org admins only)
  const [newName, setNewName] = useState('')
  const [newDescription, setNewDescription] = useState('')
  const [creating, setCreating] = useState(false)

  // Inline edit (org admins only)
  const [editingGroupId, setEditingGroupId] = useState<string | null>(null)
  const [editName, setEditName] = useState('')
  const [editDescription, setEditDescription] = useState('')
  const [editIsActive, setEditIsActive] = useState(true)
  const [savingEdit, setSavingEdit] = useState(false)
  const [deleteLoading, setDeleteLoading] = useState<Record<string, boolean>>(
    {},
  )

  // Member sub-view
  const [selectedGroup, setSelectedGroup] = useState<OrganizationGroup | null>(
    null,
  )
  const [members, setMembers] = useState<GroupMemberRow[]>([])
  const [membersLoading, setMembersLoading] = useState(false)
  const [orgMembers, setOrgMembers] = useState<OrganizationMember[]>([])
  const [addUserId, setAddUserId] = useState('')
  const [addRole, setAddRole] = useState<OrganizationRole>('ANNOTATOR')
  const [addingMember, setAddingMember] = useState(false)
  const [savingJurisdiction, setSavingJurisdiction] = useState(false)
  const [memberLoading, setMemberLoading] = useState<Record<string, boolean>>(
    {},
  )

  const fetchGroups = useCallback(async () => {
    setGroupsLoading(true)
    try {
      const rows = await organizationsAPI.getGroups(organizationId)
      setGroups(Array.isArray(rows) ? rows : [])
    } catch {
      setGroups([])
    } finally {
      setGroupsLoading(false)
    }
  }, [organizationId])

  useEffect(() => {
    if (open) {
      setMessage(null)
      setSelectedGroup(null)
      setEditingGroupId(null)
      fetchGroups()
    }
  }, [open, fetchGroups])

  // `silent`: a background refresh keeps the shown list and its messages.
  const fetchGroupMembers = useCallback(
    async (groupId: string, silent = false) => {
      if (!silent) setMembersLoading(true)
      try {
        const rows = await organizationsAPI.getGroupMembers(
          organizationId,
          groupId,
        )
        setMembers(Array.isArray(rows) ? rows : [])
      } catch (error: any) {
        if (silent) return
        setMembers([])
        setMessage({
          type: 'error',
          text:
            error.response?.data?.detail ||
            t('admin.organizations.groups.loadMembersFailed'),
        })
      } finally {
        if (!silent) setMembersLoading(false)
      }
    },
    [organizationId, t],
  )

  // Members join the group through its invite links while the dialog stays
  // open: refresh on returning to the tab and after a join notification.
  const selectedGroupId = selectedGroup?.id ?? null
  const refreshGroupMembersSilently = useCallback(() => {
    if (selectedGroupId) void fetchGroupMembers(selectedGroupId, true)
  }, [selectedGroupId, fetchGroupMembers])
  useRefreshOnActivity(refreshGroupMembersSilently, {
    notificationTypes: GROUP_JOIN_NOTIFICATION_TYPES,
    enabled: open && !!selectedGroupId,
  })

  const fetchOrgMembers = useCallback(async () => {
    try {
      const rows = await organizationsAPI.getOrganizationMembers(organizationId)
      setOrgMembers(Array.isArray(rows) ? rows : [])
    } catch {
      setOrgMembers([])
    }
  }, [organizationId])

  const openMembersView = (group: OrganizationGroup) => {
    setMessage(null)
    setSelectedGroup(group)
    setAddUserId('')
    setAddRole('ANNOTATOR')
    fetchGroupMembers(group.id)
    fetchOrgMembers()
  }

  const closeMembersView = () => {
    setSelectedGroup(null)
    setMembers([])
    setMessage(null)
    // Member counts may have changed while managing members.
    fetchGroups()
  }

  const handleCreateGroup = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!isAdmin || !newName.trim()) return

    setCreating(true)
    setMessage(null)
    try {
      await organizationsAPI.createGroup(organizationId, {
        name: newName.trim(),
        description: newDescription.trim() || undefined,
      })
      setMessage({
        type: 'success',
        text: t('admin.organizations.groups.created'),
      })
      setNewName('')
      setNewDescription('')
      await fetchGroups()
    } catch (error: any) {
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.groups.createFailed'),
      })
    } finally {
      setCreating(false)
    }
  }

  const startEdit = (group: OrganizationGroup) => {
    setEditingGroupId(group.id)
    setEditName(group.name)
    setEditDescription(group.description || '')
    setEditIsActive(group.is_active)
    setMessage(null)
  }

  const handleSaveEdit = async () => {
    if (!isAdmin || !editingGroupId || !editName.trim()) return

    setSavingEdit(true)
    setMessage(null)
    try {
      await organizationsAPI.updateGroup(organizationId, editingGroupId, {
        name: editName.trim(),
        description: editDescription.trim(),
        is_active: editIsActive,
      })
      setMessage({
        type: 'success',
        text: t('admin.organizations.groups.updated'),
      })
      setEditingGroupId(null)
      await fetchGroups()
    } catch (error: any) {
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.groups.updateFailed'),
      })
    } finally {
      setSavingEdit(false)
    }
  }

  const handleDeleteGroup = async (group: OrganizationGroup) => {
    if (!isAdmin) return

    setDeleteLoading((prev) => ({ ...prev, [group.id]: true }))
    setMessage(null)
    try {
      await organizationsAPI.deleteGroup(organizationId, group.id)
      setMessage({
        type: 'success',
        text: t('admin.organizations.groups.deleted'),
      })
      await fetchGroups()
    } catch (error: any) {
      // 409 carries a detail explaining which project attachments / group
      // keys still reference the group — surface it verbatim.
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.groups.deleteFailed'),
      })
    } finally {
      setDeleteLoading((prev) => ({ ...prev, [group.id]: false }))
    }
  }

  const handleAddMember = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedGroup || !addUserId) return

    setAddingMember(true)
    setMessage(null)
    try {
      await organizationsAPI.addGroupMember(organizationId, selectedGroup.id, {
        user_id: addUserId,
        role: addRole,
      })
      setMessage({
        type: 'success',
        text: t('admin.organizations.groups.memberAdded'),
      })
      setAddUserId('')
      setAddRole('ANNOTATOR')
      await fetchGroupMembers(selectedGroup.id)
    } catch (error: any) {
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.groups.addMemberFailed'),
      })
    } finally {
      setAddingMember(false)
    }
  }

  const handleChangeMemberRole = async (
    member: GroupMemberRow,
    role: OrganizationRole,
  ) => {
    if (!selectedGroup || role === member.role) return

    setMemberLoading((prev) => ({ ...prev, [member.user_id]: true }))
    setMessage(null)
    try {
      await organizationsAPI.updateGroupMember(
        organizationId,
        selectedGroup.id,
        member.user_id,
        { role },
      )
      setMessage({
        type: 'success',
        text: t('admin.organizations.groups.memberUpdated'),
      })
      await fetchGroupMembers(selectedGroup.id)
    } catch (error: any) {
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.groups.updateMemberFailed'),
      })
    } finally {
      setMemberLoading((prev) => ({ ...prev, [member.user_id]: false }))
    }
  }

  const handleRemoveMember = async (member: GroupMemberRow) => {
    if (!selectedGroup) return

    setMemberLoading((prev) => ({ ...prev, [member.user_id]: true }))
    setMessage(null)
    try {
      await organizationsAPI.removeGroupMember(
        organizationId,
        selectedGroup.id,
        member.user_id,
      )
      setMessage({
        type: 'success',
        text: t('admin.organizations.groups.memberRemoved'),
      })
      await fetchGroupMembers(selectedGroup.id)
    } catch (error: any) {
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.groups.removeMemberFailed'),
      })
    } finally {
      setMemberLoading((prev) => ({ ...prev, [member.user_id]: false }))
    }
  }

  // A group's jurisdiction override (null = follow the organization).
  // Open to org admins and the group's admins, like its members.
  const handleSetJurisdiction = async (
    group: OrganizationGroup,
    next: Jurisdiction | null,
  ) => {
    if ((group.jurisdiction ?? null) === next) return
    setSavingJurisdiction(true)
    setMessage(null)
    try {
      await organizationsAPI.updateGroupJurisdiction(
        organizationId,
        group.id,
        next,
      )
      const updated = { ...group, jurisdiction: next }
      setSelectedGroup((prev) => (prev?.id === group.id ? updated : prev))
      setGroups((prev) => prev.map((g) => (g.id === group.id ? updated : g)))
      await onJurisdictionSaved?.()
      setMessage({
        type: 'success',
        text: t('admin.organizations.jurisdiction.saved'),
      })
    } catch (error: any) {
      setMessage({
        type: 'error',
        text:
          error.response?.data?.detail ||
          t('admin.organizations.jurisdiction.failed'),
      })
    } finally {
      setSavingJurisdiction(false)
    }
  }

  const orgDefault = orgJurisdiction({ jurisdiction: organizationJurisdiction })
  const jurisdictionLabel = (j: Jurisdiction) =>
    t(`admin.organizations.jurisdiction.options.${j}`)
  const inheritLabel = t('admin.organizations.jurisdiction.inherit', {
    country: jurisdictionLabel(orgDefault),
  })

  // Group admins (group role Admin) without org-admin rights only manage
  // their own groups. Org admins are admin of every group.
  const canManageMembersOf = (group: OrganizationGroup) =>
    isAdmin || (canManageGroups && group.my_role === 'ORG_ADMIN')

  const memberIds = new Set(members.map((m) => m.user_id))
  const addableMembers = orgMembers.filter((m) => !memberIds.has(m.user_id))

  return (
    <Dialog
      open={open}
      onClose={() => onOpenChange(false)}
      className="relative z-50"
    >
      <div
        className="fixed inset-0 bg-black/30 dark:bg-black/50"
        aria-hidden="true"
      />

      <div className="fixed inset-0 flex items-center justify-center p-4">
        <Dialog.Panel className="mx-auto w-full max-w-2xl rounded-2xl bg-white shadow-xl dark:bg-zinc-800">
          {/* Header */}
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <div>
              <Dialog.Title className="text-lg font-semibold text-zinc-900 dark:text-white">
                {selectedGroup
                  ? t('admin.organizations.groups.membersTitle', {
                      name: selectedGroup.name,
                    })
                  : t('admin.organizations.groups.dialogTitle')}
              </Dialog.Title>
              <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
                {t('admin.organizations.groups.dialogDescription')}
              </p>
            </div>
            <button
              onClick={() => onOpenChange(false)}
              className="rounded-md p-2 text-zinc-400 transition-colors hover:text-zinc-500 dark:text-zinc-500 dark:hover:text-zinc-400"
              aria-label={t('common.close')}
            >
              <XMarkIcon className="h-5 w-5" />
            </button>
          </div>

          {/* Content */}
          <div className="max-h-[70vh] overflow-y-auto px-6 py-4">
            <div className="space-y-6">
              {/* Message banner */}
              {message && (
                <div data-testid="org-groups-message">
                  <Alert
                    variant={message.type === 'success' ? 'success' : 'error'}
                  >
                    <p
                      className={`text-sm ${
                        message.type === 'success'
                          ? 'text-emerald-700 dark:text-emerald-400'
                          : 'text-red-700 dark:text-red-400'
                      }`}
                    >
                      {message.text}
                    </p>
                  </Alert>
                </div>
              )}

              {selectedGroup ? (
                /* ── Member sub-view ─────────────────────────────────── */
                <div className="space-y-4">
                  <button
                    type="button"
                    onClick={closeMembersView}
                    data-testid="group-members-back"
                    className="text-sm font-medium text-emerald-600 hover:text-emerald-700 dark:text-emerald-400 dark:hover:text-emerald-300"
                  >
                    ← {t('admin.organizations.groups.back')}
                  </button>

                  {canManageMembersOf(selectedGroup) && (
                    <div className="space-y-2" data-testid="group-jurisdiction">
                      <label
                        htmlFor="group-jurisdiction-select"
                        className="block text-sm font-medium text-zinc-700 dark:text-zinc-300"
                      >
                        {t('admin.organizations.jurisdiction.label')}
                      </label>
                      <div className="max-w-xs">
                        <Select
                          value={
                            isJurisdiction(selectedGroup.jurisdiction)
                              ? selectedGroup.jurisdiction
                              : INHERIT
                          }
                          disabled={savingJurisdiction}
                          onValueChange={(v) =>
                            void handleSetJurisdiction(
                              selectedGroup,
                              isJurisdiction(v) ? v : null,
                            )
                          }
                          displayValue={
                            isJurisdiction(selectedGroup.jurisdiction)
                              ? jurisdictionLabel(selectedGroup.jurisdiction)
                              : inheritLabel
                          }
                        >
                          <SelectTrigger
                            id="group-jurisdiction-select"
                            data-testid="group-jurisdiction-select"
                          >
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value={INHERIT}>
                              {inheritLabel}
                            </SelectItem>
                            {JURISDICTIONS.map((j) => (
                              <SelectItem key={j} value={j}>
                                {jurisdictionLabel(j)}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      <p className="text-xs text-zinc-500 dark:text-zinc-400">
                        {t('admin.organizations.jurisdiction.groupHelp')}
                      </p>
                    </div>
                  )}

                  {canManageMembersOf(selectedGroup) && (
                    <GroupRealNamesSetting
                      organizationId={organizationId}
                      groupId={selectedGroup.id}
                      enabled={Boolean(selectedGroup.admins_see_real_names)}
                      onSaved={(enabled) => {
                        const updated = {
                          ...selectedGroup,
                          admins_see_real_names: enabled,
                        }
                        setSelectedGroup(updated)
                        setGroups((prev) =>
                          prev.map((g) => (g.id === updated.id ? updated : g)),
                        )
                      }}
                    />
                  )}

                  {canManageMembersOf(selectedGroup) && (
                    <Collapsible
                      title={t('inviteLinks.title')}
                      data-testid="group-invite-links"
                    >
                      <InviteLinks
                        key={selectedGroup.id}
                        organizationId={organizationId}
                        groupId={selectedGroup.id}
                        targetName={selectedGroup.name}
                      />
                    </Collapsible>
                  )}

                  {canManageMembersOf(selectedGroup) && (
                    <form onSubmit={handleAddMember}>
                      <label className="mb-2 block text-sm font-medium text-zinc-700 dark:text-zinc-300">
                        {t('admin.organizations.groups.addMemberLabel')}
                      </label>
                      <Select
                        searchable
                        value={addUserId}
                        onValueChange={setAddUserId}
                      >
                        <SelectTrigger data-testid="group-add-member-select">
                          <SelectValue
                            placeholder={t(
                              'admin.organizations.groups.addMemberPlaceholder',
                            )}
                          />
                        </SelectTrigger>
                        <SelectContent>
                          {addableMembers.map((member) => (
                            <SelectItem
                              key={member.user_id}
                              value={member.user_id}
                            >
                              {memberOptionLabel(
                                member.user_name,
                                member.user_email,
                              )}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      {addableMembers.length === 0 && (
                        <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
                          {t('admin.organizations.groups.noAvailableMembers')}
                        </p>
                      )}
                      <div className="mt-3 flex items-center justify-between gap-3">
                        <div className="flex items-center gap-2 text-sm text-zinc-700 dark:text-zinc-300">
                          <span id="group-add-member-role-label">
                            {t('admin.organizations.groups.groupRoleLabel')}
                          </span>
                          <Select
                            value={addRole}
                            onValueChange={(v) =>
                              setAddRole(v as OrganizationRole)
                            }
                          >
                            <SelectTrigger
                              aria-labelledby="group-add-member-role-label"
                              data-testid="group-add-member-role-select"
                              className="w-40"
                            >
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {GROUP_ROLES.map((role) => (
                                <SelectItem key={role} value={role}>
                                  {roleLabel(role)}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                        <Button
                          type="submit"
                          variant="filled"
                          disabled={addingMember || !addUserId}
                          data-testid="group-add-member-submit"
                        >
                          {addingMember
                            ? t('admin.organizations.groups.adding')
                            : t('admin.organizations.groups.add')}
                        </Button>
                      </div>
                    </form>
                  )}

                  {membersLoading ? (
                    <p className="text-sm text-zinc-500 dark:text-zinc-400">
                      {t('admin.organizations.groups.loading')}
                    </p>
                  ) : members.length === 0 ? (
                    <p className="text-sm text-zinc-500 dark:text-zinc-400">
                      {t('admin.organizations.groups.noMembers')}
                    </p>
                  ) : (
                    <Card className="divide-y divide-zinc-200 dark:divide-zinc-800">
                      {members.map((member) => {
                        const isBusy = memberLoading[member.user_id] || false
                        return (
                          <div
                            key={member.user_id}
                            data-testid={`group-member-${member.user_id}`}
                            className="flex items-center justify-between p-3"
                          >
                            <div>
                              <p className="text-sm font-medium text-zinc-900 dark:text-white">
                                {member.user_name}
                                <LmsMemberBadge
                                  is_lms_account={member.is_lms_account}
                                  is_pseudonymized={member.is_pseudonymized}
                                  data-testid={`group-member-lms-badge-${member.user_id}`}
                                />
                                <RealNameMarker
                                  shown={member.real_name_via_admin_setting}
                                  data-testid={`group-member-real-name-${member.user_id}`}
                                />
                                <span
                                  data-testid={`group-member-role-badge-${member.user_id}`}
                                  className={`ml-2 inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${
                                    member.role === 'ORG_ADMIN'
                                      ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-400'
                                      : 'bg-zinc-100 text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300'
                                  }`}
                                >
                                  {roleLabel(member.role)}
                                </span>
                              </p>
                              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                                {member.user_email ||
                                member.is_pseudonymized ? (
                                  <>
                                    <MemberEmail
                                      email={member.user_email}
                                      hidden={member.is_pseudonymized}
                                    />
                                    {' · '}
                                  </>
                                ) : null}
                                {t('admin.organizations.groups.orgRoleShort', {
                                  role: roleLabel(member.org_role),
                                })}
                              </p>
                            </div>
                            {canManageMembersOf(selectedGroup) && (
                              <div className="flex items-center gap-3">
                                <Select
                                  value={member.role}
                                  onValueChange={(v) =>
                                    handleChangeMemberRole(
                                      member,
                                      v as OrganizationRole,
                                    )
                                  }
                                  disabled={isBusy}
                                >
                                  <SelectTrigger
                                    aria-label={t(
                                      'admin.organizations.groups.memberRoleAria',
                                      { name: member.user_name },
                                    )}
                                    data-testid={`group-member-role-select-${member.user_id}`}
                                    className="w-36"
                                  >
                                    <SelectValue />
                                  </SelectTrigger>
                                  <SelectContent>
                                    {GROUP_ROLES.map((role) => (
                                      <SelectItem key={role} value={role}>
                                        {roleLabel(role)}
                                      </SelectItem>
                                    ))}
                                  </SelectContent>
                                </Select>
                                <button
                                  type="button"
                                  onClick={() => handleRemoveMember(member)}
                                  disabled={isBusy}
                                  data-testid={`group-member-remove-${member.user_id}`}
                                  aria-label={t(
                                    'admin.organizations.groups.remove',
                                  )}
                                  className="text-red-600 hover:text-red-800 disabled:opacity-50 dark:text-red-400 dark:hover:text-red-300"
                                >
                                  <TrashIcon className="h-4 w-4" />
                                </button>
                              </div>
                            )}
                          </div>
                        )
                      })}
                    </Card>
                  )}
                </div>
              ) : (
                /* ── Group list ──────────────────────────────────────── */
                <>
                  {isAdmin && (
                    <Card className="p-4">
                      <form onSubmit={handleCreateGroup}>
                        <h3 className="mb-3 text-sm font-semibold text-zinc-900 dark:text-white">
                          {t('admin.organizations.groups.createTitle')}
                        </h3>
                        <div className="space-y-3">
                          <Input
                            type="text"
                            value={newName}
                            onChange={(e) => setNewName(e.target.value)}
                            placeholder={t(
                              'admin.organizations.groups.namePlaceholder',
                            )}
                            data-testid="group-create-name"
                          />
                          <Input
                            type="text"
                            value={newDescription}
                            onChange={(e) => setNewDescription(e.target.value)}
                            placeholder={t(
                              'admin.organizations.groups.descriptionPlaceholder',
                            )}
                            data-testid="group-create-description"
                          />
                          <div className="flex justify-end">
                            <Button
                              type="submit"
                              variant="filled"
                              disabled={creating || !newName.trim()}
                              data-testid="group-create-submit"
                            >
                              {creating
                                ? t('admin.organizations.groups.creating')
                                : t('admin.organizations.groups.create')}
                            </Button>
                          </div>
                        </div>
                      </form>
                    </Card>
                  )}

                  {groupsLoading ? (
                    <p className="text-sm text-zinc-500 dark:text-zinc-400">
                      {t('admin.organizations.groups.loading')}
                    </p>
                  ) : groups.length === 0 ? (
                    <Alert variant="info">
                      <p className="text-sm text-zinc-600 dark:text-zinc-400">
                        {t('admin.organizations.groups.noGroups')}
                      </p>
                    </Alert>
                  ) : (
                    <div className="space-y-3">
                      {groups.map((group) => {
                        const isDeleting = deleteLoading[group.id] || false
                        const isEditing = editingGroupId === group.id

                        return (
                          <ItemGroup
                            key={group.id}
                            data-testid={`group-row-${group.id}`}
                          >
                            {isEditing ? (
                              <div className="space-y-3">
                                <Input
                                  type="text"
                                  value={editName}
                                  onChange={(e) => setEditName(e.target.value)}
                                  data-testid={`group-edit-name-${group.id}`}
                                />
                                <Input
                                  type="text"
                                  value={editDescription}
                                  onChange={(e) =>
                                    setEditDescription(e.target.value)
                                  }
                                  placeholder={t(
                                    'admin.organizations.groups.descriptionPlaceholder',
                                  )}
                                  data-testid={`group-edit-description-${group.id}`}
                                />
                                <label className="flex cursor-pointer items-center gap-2 text-sm text-zinc-700 dark:text-zinc-300">
                                  <input
                                    type="checkbox"
                                    checked={editIsActive}
                                    onChange={(e) =>
                                      setEditIsActive(e.target.checked)
                                    }
                                    data-testid={`group-edit-active-${group.id}`}
                                    className="h-4 w-4 rounded border-zinc-300 accent-emerald-600 dark:border-zinc-600"
                                  />
                                  {t('admin.organizations.groups.activeLabel')}
                                </label>
                                <div className="flex justify-end gap-2">
                                  <Button
                                    variant="outline"
                                    onClick={() => setEditingGroupId(null)}
                                  >
                                    {t('admin.organizations.groups.cancel')}
                                  </Button>
                                  <Button
                                    variant="filled"
                                    onClick={handleSaveEdit}
                                    disabled={savingEdit || !editName.trim()}
                                    data-testid={`group-edit-save-${group.id}`}
                                  >
                                    {savingEdit
                                      ? t('admin.organizations.groups.saving')
                                      : t('admin.organizations.groups.save')}
                                  </Button>
                                </div>
                              </div>
                            ) : (
                              <div className="flex items-start justify-between gap-3">
                                <div className="min-w-0">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <h4 className="font-medium text-zinc-900 dark:text-white">
                                      {group.name}
                                    </h4>
                                    {!group.is_active && (
                                      <span className="inline-flex items-center rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-600 dark:bg-zinc-700 dark:text-zinc-400">
                                        {t(
                                          'admin.organizations.groups.inactiveBadge',
                                        )}
                                      </span>
                                    )}
                                    {isJurisdiction(group.jurisdiction) && (
                                      <span
                                        data-testid={`group-jurisdiction-badge-${group.id}`}
                                        className="inline-flex items-center rounded-full bg-zinc-100 px-2.5 py-0.5 text-xs font-medium text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300"
                                      >
                                        {jurisdictionLabel(group.jurisdiction)}
                                      </span>
                                    )}
                                    {group.my_role && (
                                      <span
                                        data-testid={`group-my-role-${group.id}`}
                                        className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${
                                          group.my_role === 'ORG_ADMIN'
                                            ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-400'
                                            : 'bg-zinc-100 text-zinc-600 dark:bg-zinc-700 dark:text-zinc-300'
                                        }`}
                                      >
                                        {t(
                                          'admin.organizations.groups.myRoleBadge',
                                          {
                                            role: roleLabel(group.my_role),
                                          },
                                        )}
                                      </span>
                                    )}
                                  </div>
                                  {group.description && (
                                    <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
                                      {group.description}
                                    </p>
                                  )}
                                  {group.member_count !== null && (
                                    <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
                                      {t(
                                        'admin.organizations.groups.memberCount',
                                        { count: group.member_count },
                                      )}
                                    </p>
                                  )}
                                </div>
                                <div className="flex shrink-0 items-center gap-2">
                                  {canManageMembersOf(group) && (
                                    <Button
                                      variant="outline"
                                      onClick={() => openMembersView(group)}
                                      data-testid={`group-members-${group.id}`}
                                    >
                                      <UserGroupIcon className="h-4 w-4" />
                                      {t('admin.organizations.groups.members')}
                                    </Button>
                                  )}
                                  {isAdmin && (
                                    <>
                                      <button
                                        type="button"
                                        onClick={() => startEdit(group)}
                                        data-testid={`group-edit-${group.id}`}
                                        aria-label={t(
                                          'admin.organizations.groups.edit',
                                        )}
                                        className="text-emerald-600 hover:text-emerald-700 dark:text-emerald-400 dark:hover:text-emerald-300"
                                      >
                                        <PencilIcon className="h-4 w-4" />
                                      </button>
                                      <button
                                        type="button"
                                        onClick={() => handleDeleteGroup(group)}
                                        disabled={isDeleting}
                                        data-testid={`group-delete-${group.id}`}
                                        aria-label={t(
                                          'admin.organizations.groups.delete',
                                        )}
                                        className="text-red-600 hover:text-red-800 disabled:opacity-50 dark:text-red-400 dark:hover:text-red-300"
                                      >
                                        <TrashIcon className="h-4 w-4" />
                                      </button>
                                    </>
                                  )}
                                </div>
                              </div>
                            )}
                          </ItemGroup>
                        )
                      })}
                    </div>
                  )}
                </>
              )}
            </div>
          </div>

          {/* Footer */}
          <div className="flex items-center justify-end border-t border-zinc-200 px-6 py-4 dark:border-zinc-700">
            <button
              onClick={() => onOpenChange(false)}
              className="h-8 rounded-full bg-zinc-900 px-4 text-sm font-medium text-white transition-colors hover:bg-zinc-700 dark:bg-emerald-500 dark:hover:bg-emerald-400"
            >
              {t('common.done')}
            </button>
          </div>
        </Dialog.Panel>
      </div>
    </Dialog>
  )
}
