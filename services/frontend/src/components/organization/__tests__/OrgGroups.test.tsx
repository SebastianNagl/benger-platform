/**
 * @jest-environment jsdom
 */

import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import type * as React from 'react'
import { OrgGroups } from '../OrgGroups'

// Mock HeadlessUI Dialog (mirrors OrgApiKeys.test.tsx)
jest.mock('@headlessui/react', () => {
  const Dialog = ({ children, open, onClose, className }: any) => {
    if (!open) return null
    return (
      <div className={className} data-testid="dialog">
        {children}
      </div>
    )
  }
  // eslint-disable-next-line react/display-name
  Dialog.Panel = ({ children, className }: any) => (
    <div className={className}>{children}</div>
  )
  // eslint-disable-next-line react/display-name
  Dialog.Title = ({ children, className }: any) => (
    <h2 className={className}>{children}</h2>
  )
  // The real Switch (the group's real-name switch is a ToggleSwitch).
  return { ...jest.requireActual('@headlessui/react'), Dialog }
})

// Mock heroicons
jest.mock('@heroicons/react/24/outline', () => ({
  // The shared Alert draws its own icons.
  ...jest.requireActual('@heroicons/react/24/outline'),
  PencilIcon: (props: any) => <svg {...props} data-testid="pencil-icon" />,
  TrashIcon: (props: any) => <svg {...props} data-testid="trash-icon" />,
  UserGroupIcon: (props: any) => (
    <svg {...props} data-testid="user-group-icon" />
  ),
  XMarkIcon: (props: any) => <svg {...props} data-testid="x-mark-icon" />,
}))

// Mock I18n context
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, any>) => {
      const translations: Record<string, string> = {
        'admin.organizations.groups.dialogTitle': 'Groups',
        'admin.organizations.groups.dialogDescription':
          'Organize members into groups.',
        'admin.organizations.groups.loading': 'Loading…',
        'admin.organizations.groups.noGroups':
          'This organization has no groups yet.',
        'admin.organizations.groups.createTitle': 'New group',
        'admin.organizations.groups.namePlaceholder': 'Group name',
        'admin.organizations.groups.descriptionPlaceholder':
          'Description (optional)',
        'admin.organizations.groups.create': 'Create group',
        'admin.organizations.groups.creating': 'Creating…',
        'admin.organizations.groups.created': 'Group created',
        'admin.organizations.groups.createFailed': 'Failed to create group',
        'admin.organizations.groups.updated': 'Group updated',
        'admin.organizations.groups.updateFailed': 'Failed to update group',
        'admin.organizations.groups.deleted': 'Group deleted',
        'admin.organizations.groups.deleteFailed': 'Failed to delete group',
        'admin.organizations.groups.edit': 'Edit',
        'admin.organizations.groups.delete': 'Delete',
        'admin.organizations.groups.save': 'Save',
        'admin.organizations.groups.saving': 'Saving…',
        'admin.organizations.groups.cancel': 'Cancel',
        'admin.organizations.groups.inactiveBadge': 'Inactive',
        'admin.organizations.groups.activeLabel': 'Group is active',
        'admin.organizations.groups.memberCount': '{count} members',
        'admin.organizations.groups.myRoleBadge': 'Your role: {role}',
        'admin.organizations.groups.groupRoleLabel': 'Role in the group',
        'admin.organizations.groups.orgRoleShort': 'Organization: {role}',
        'admin.organizations.groups.memberRoleAria':
          'Role of {name} in the group',
        'admin.organizations.roleAnnotator': 'Annotator',
        'admin.organizations.roleContributor': 'Contributor',
        'admin.organizations.roleAdmin': 'Admin',
        'admin.organizations.groups.members': 'Members',
        'admin.organizations.groups.membersTitle': 'Members: {name}',
        'admin.organizations.groups.back': 'Back to overview',
        'admin.organizations.groups.loadMembersFailed':
          'Failed to load group members',
        'admin.organizations.groups.noMembers':
          'This group has no members yet.',
        'admin.organizations.groups.addMemberLabel': 'Add member',
        'admin.organizations.groups.addMemberPlaceholder': 'Select a member…',
        'admin.organizations.groups.noAvailableMembers':
          'All organization members already belong to this group.',
        'admin.organizations.groups.add': 'Add',
        'admin.organizations.groups.adding': 'Adding…',
        'admin.organizations.groups.memberAdded': 'Member added',
        'admin.organizations.groups.addMemberFailed': 'Failed to add member',
        'admin.organizations.groups.memberRemoved': 'Member removed',
        'admin.organizations.groups.removeMemberFailed':
          'Failed to remove member',
        'admin.organizations.groups.memberUpdated': 'Member updated',
        'admin.organizations.groups.updateMemberFailed':
          'Failed to update member',
        'admin.organizations.groups.remove': 'Remove',
        'common.done': 'Done',
        'admin.organizations.jurisdiction.label': 'Jurisdiction',
        'admin.organizations.jurisdiction.saved': 'Jurisdiction saved',
        'admin.organizations.jurisdiction.failed':
          'The jurisdiction could not be saved',
        'admin.organizations.jurisdiction.inherit':
          'Same as organization ({country})',
        'admin.organizations.jurisdiction.options.DE': 'Germany',
        'admin.organizations.jurisdiction.options.FR': 'France',
      }
      let result = translations[key] || key
      if (vars) {
        Object.entries(vars).forEach(([k, v]) => {
          result = result.replace(`{${k}}`, String(v))
        })
      }
      return result
    },
    locale: 'en',
  }),
}))

// Mock shared Button
jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, variant, ...props }: any) => (
    <button
      onClick={onClick}
      disabled={disabled}
      data-variant={variant}
      {...props}
    >
      {children}
    </button>
  ),
}))

const mockGetGroups = jest.fn()
const mockCreateGroup = jest.fn()
const mockUpdateGroup = jest.fn()
const mockDeleteGroup = jest.fn()
const mockGetGroupMembers = jest.fn()
const mockAddGroupMember = jest.fn()
const mockUpdateGroupMember = jest.fn()
const mockRemoveGroupMember = jest.fn()
const mockGetOrganizationMembers = jest.fn()
const mockUpdateGroupJurisdiction = jest.fn()
const mockUpdateGroupRealNames = jest.fn()

jest.mock('@/lib/api/organizations', () => ({
  organizationsAPI: {
    getGroups: (...args: any[]) => mockGetGroups(...args),
    createGroup: (...args: any[]) => mockCreateGroup(...args),
    updateGroup: (...args: any[]) => mockUpdateGroup(...args),
    deleteGroup: (...args: any[]) => mockDeleteGroup(...args),
    getGroupMembers: (...args: any[]) => mockGetGroupMembers(...args),
    addGroupMember: (...args: any[]) => mockAddGroupMember(...args),
    updateGroupMember: (...args: any[]) => mockUpdateGroupMember(...args),
    removeGroupMember: (...args: any[]) => mockRemoveGroupMember(...args),
    getOrganizationMembers: (...args: any[]) =>
      mockGetOrganizationMembers(...args),
    updateGroupJurisdiction: (...args: any[]) =>
      mockUpdateGroupJurisdiction(...args),
    updateGroupRealNames: (...args: any[]) => mockUpdateGroupRealNames(...args),
  },
}))

const groupFixture = (overrides: Record<string, any> = {}) => ({
  id: 'grp-1',
  organization_id: 'org-1',
  name: 'Chair of Civil Law',
  description: 'The Zivilrecht chair',
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: null,
  member_count: 3,
  is_member: true,
  my_role: 'CONTRIBUTOR',
  ...overrides,
})

const memberFixture = (overrides: Record<string, any> = {}) => ({
  id: 'gm-1',
  group_id: 'grp-1',
  user_id: 'user-2',
  role: 'CONTRIBUTOR',
  created_at: '2026-01-02T00:00:00Z',
  user_name: 'Grete Gruppe',
  user_email: 'grete@example.com',
  org_role: 'CONTRIBUTOR',
  ...overrides,
})

function renderOrgGroups(
  props: Partial<React.ComponentProps<typeof OrgGroups>> = {},
) {
  return render(
    <OrgGroups
      organizationId="org-1"
      isAdmin={true}
      open={true}
      onOpenChange={jest.fn()}
      {...props}
    />,
  )
}

describe('OrgGroups', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockGetGroups.mockResolvedValue([])
    mockGetGroupMembers.mockResolvedValue([])
    mockGetOrganizationMembers.mockResolvedValue([])
  })

  describe('group list', () => {
    it('renders groups with description, member count and inactive badge', async () => {
      mockGetGroups.mockResolvedValue([
        groupFixture(),
        groupFixture({
          id: 'grp-2',
          name: 'Old Chair',
          description: null,
          is_active: false,
          member_count: 0,
          is_member: false,
        }),
      ])

      renderOrgGroups()

      await waitFor(() => {
        expect(screen.getByText('Chair of Civil Law')).toBeInTheDocument()
      })
      expect(mockGetGroups).toHaveBeenCalledWith('org-1')
      expect(screen.getByText('The Zivilrecht chair')).toBeInTheDocument()
      expect(screen.getByText('3 members')).toBeInTheDocument()
      expect(screen.getByText('Old Chair')).toBeInTheDocument()
      expect(screen.getByText('Inactive')).toBeInTheDocument()
    })

    it('shows the empty state when the org has no groups', async () => {
      renderOrgGroups()

      await waitFor(() => {
        expect(
          screen.getByText('This organization has no groups yet.'),
        ).toBeInTheDocument()
      })
    })

    it('hides member count when it is null (annotator caller shape)', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ member_count: null })])

      renderOrgGroups()

      await waitFor(() => {
        expect(screen.getByText('Chair of Civil Law')).toBeInTheDocument()
      })
      expect(screen.queryByText(/members$/)).not.toBeInTheDocument()
    })
  })

  describe('create group (org admin)', () => {
    it('creates a group and refreshes the list', async () => {
      mockCreateGroup.mockResolvedValue(groupFixture({ id: 'grp-new' }))

      renderOrgGroups()

      await waitFor(() => {
        expect(screen.getByTestId('group-create-name')).toBeInTheDocument()
      })

      fireEvent.change(screen.getByTestId('group-create-name'), {
        target: { value: 'New Chair' },
      })
      fireEvent.change(screen.getByTestId('group-create-description'), {
        target: { value: 'A brand new chair' },
      })
      fireEvent.click(screen.getByTestId('group-create-submit'))

      await waitFor(() => {
        expect(mockCreateGroup).toHaveBeenCalledWith('org-1', {
          name: 'New Chair',
          description: 'A brand new chair',
        })
      })
      expect(screen.getByText('Group created')).toBeInTheDocument()
      // Initial load + refresh after create
      expect(mockGetGroups).toHaveBeenCalledTimes(2)
    })

    it('surfaces the API detail on a duplicate-name conflict', async () => {
      mockCreateGroup.mockRejectedValue({
        response: { data: { detail: 'Group name already exists' } },
      })

      renderOrgGroups()

      await waitFor(() => {
        expect(screen.getByTestId('group-create-name')).toBeInTheDocument()
      })
      fireEvent.change(screen.getByTestId('group-create-name'), {
        target: { value: 'Chair of Civil Law' },
      })
      fireEvent.click(screen.getByTestId('group-create-submit'))

      await waitFor(() => {
        expect(
          screen.getByText('Group name already exists'),
        ).toBeInTheDocument()
      })
    })

    it('does not offer the create form to group admins', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ my_role: 'ORG_ADMIN' })])

      renderOrgGroups({ isAdmin: false, canManageGroups: true })

      await waitFor(() => {
        expect(screen.getByText('Chair of Civil Law')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('group-create-name')).not.toBeInTheDocument()
      expect(screen.queryByTestId('group-delete-grp-1')).not.toBeInTheDocument()
      expect(screen.queryByTestId('group-edit-grp-1')).not.toBeInTheDocument()
      // But member management of their own group stays available.
      expect(screen.getByTestId('group-members-grp-1')).toBeInTheDocument()
    })
  })

  describe('delete group', () => {
    it('shows the 409 detail text when the group still has attachments', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockDeleteGroup.mockRejectedValue({
        response: {
          data: {
            detail:
              'Group still has 2 project attachments and 1 API key; detach them first.',
          },
        },
      })

      renderOrgGroups()

      await waitFor(() => {
        expect(screen.getByTestId('group-delete-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-delete-grp-1'))

      await waitFor(() => {
        expect(
          screen.getByText(
            'Group still has 2 project attachments and 1 API key; detach them first.',
          ),
        ).toBeInTheDocument()
      })
      expect(mockDeleteGroup).toHaveBeenCalledWith('org-1', 'grp-1')
    })

    it('deletes and refreshes on success', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockDeleteGroup.mockResolvedValue({ message: 'ok' })

      renderOrgGroups()

      await waitFor(() => {
        expect(screen.getByTestId('group-delete-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-delete-grp-1'))

      await waitFor(() => {
        expect(screen.getByText('Group deleted')).toBeInTheDocument()
      })
      expect(mockGetGroups).toHaveBeenCalledTimes(2)
    })
  })

  describe('member management', () => {
    beforeEach(() => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockGetGroupMembers.mockResolvedValue([memberFixture()])
      mockGetOrganizationMembers.mockResolvedValue([
        {
          id: 'om-1',
          user_id: 'user-2',
          organization_id: 'org-1',
          role: 'CONTRIBUTOR',
          is_active: true,
          joined_at: '2026-01-01T00:00:00Z',
          user_name: 'Grete Gruppe',
          user_email: 'grete@example.com',
        },
        {
          id: 'om-2',
          user_id: 'user-3',
          organization_id: 'org-1',
          role: 'ANNOTATOR',
          is_active: true,
          joined_at: '2026-01-01T00:00:00Z',
          user_name: 'Anna Annotator',
          user_email: 'anna@example.com',
        },
      ])
    })

    async function openMembers() {
      renderOrgGroups()
      await waitFor(() => {
        expect(screen.getByTestId('group-members-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-members-grp-1'))
      await waitFor(() => {
        expect(screen.getByTestId('group-member-user-2')).toBeInTheDocument()
      })
    }

    it('lists group members with email and org role', async () => {
      await openMembers()

      expect(mockGetGroupMembers).toHaveBeenCalledWith('org-1', 'grp-1')
      expect(mockGetOrganizationMembers).toHaveBeenCalledWith('org-1')
      expect(
        screen.getByText('grete@example.com · Organization: Contributor'),
      ).toBeInTheDocument()
    })

    it('marks LMS accounts and hides withheld emails', async () => {
      mockGetGroupMembers.mockResolvedValue([
        memberFixture(),
        memberFixture({
          id: 'gm-5',
          user_id: 'user-5',
          user_name: 'Kluge Eule',
          user_email: null,
          org_role: 'ANNOTATOR',
          is_lms_account: true,
          is_pseudonymized: true,
        }),
        memberFixture({
          id: 'gm-6',
          user_id: 'user-6',
          user_name: 'Erika Mustermann',
          user_email: 'erika@uni.example',
          org_role: 'ANNOTATOR',
          is_lms_account: true,
          is_pseudonymized: false,
        }),
      ])
      await openMembers()

      const masked = screen.getByTestId('group-member-user-5')
      expect(
        screen.getByTestId('group-member-lms-badge-user-5'),
      ).toHaveAttribute(
        'title',
        'admin.organizations.memberPrivacy.pseudonymTitle',
      )
      expect(masked).toHaveTextContent(
        'admin.organizations.memberPrivacy.emailHidden · Organization: Annotator',
      )
      expect(masked).not.toHaveTextContent('null')

      expect(screen.getByTestId('group-member-user-6')).toHaveTextContent(
        'erika@uni.example · Organization: Annotator',
      )
      expect(
        screen.getByTestId('group-member-lms-badge-user-6'),
      ).toHaveAttribute(
        'title',
        'admin.organizations.memberPrivacy.lmsBadgeTitle',
      )
      expect(
        screen.queryByTestId('group-member-lms-badge-user-2'),
      ).not.toBeInTheDocument()
    })

    it('shows only the role when a row has no email at all', async () => {
      mockGetGroupMembers.mockResolvedValue([
        memberFixture(),
        memberFixture({
          id: 'gm-7',
          user_id: 'user-7',
          user_name: 'Ohne Adresse',
          user_email: null,
          org_role: 'ANNOTATOR',
        }),
      ])
      await openMembers()

      const row = screen.getByTestId('group-member-user-7')
      expect(row).toHaveTextContent(
        'Ohne AdresseContributorOrganization: Annotator',
      )
      expect(row).not.toHaveTextContent('·')
    })

    it('labels org members without an email in the add picker', async () => {
      mockGetOrganizationMembers.mockResolvedValue([
        {
          id: 'om-5',
          user_id: 'user-5',
          organization_id: 'org-1',
          role: 'ANNOTATOR',
          is_active: true,
          joined_at: '2026-01-01T00:00:00Z',
          user_name: 'Stilles Wasser',
          user_email: null,
          is_lms_account: true,
          is_pseudonymized: true,
        },
        {
          id: 'om-2',
          user_id: 'user-3',
          organization_id: 'org-1',
          role: 'ANNOTATOR',
          is_active: true,
          joined_at: '2026-01-01T00:00:00Z',
          user_name: 'Anna Annotator',
          user_email: 'anna@example.com',
        },
      ])
      await openMembers()

      const select = screen.getByTestId(
        'group-add-member-select',
      ) as HTMLSelectElement
      const labels = Array.from(select.options).map((o) => o.textContent)
      expect(labels).toContain('Stilles Wasser')
      expect(labels).toContain('Anna Annotator (anna@example.com)')
      expect(labels.join(' ')).not.toContain('null')
    })

    it('excludes existing group members from the add picker', async () => {
      await openMembers()

      const select = screen.getByTestId(
        'group-add-member-select',
      ) as HTMLSelectElement
      const optionValues = Array.from(select.options).map((o) => o.value)
      expect(optionValues).toContain('user-3')
      expect(optionValues).not.toContain('user-2')
    })

    it('adds a member with the default group role Annotator', async () => {
      mockAddGroupMember.mockResolvedValue(
        memberFixture({ user_id: 'user-3', id: 'gm-2', role: 'ANNOTATOR' }),
      )
      await openMembers()

      const roleSelect = screen.getByTestId(
        'group-add-member-role-select',
      ) as HTMLSelectElement
      expect(roleSelect.value).toBe('ANNOTATOR')
      expect(Array.from(roleSelect.options).map((o) => o.value)).toEqual([
        'ANNOTATOR',
        'CONTRIBUTOR',
        'ORG_ADMIN',
      ])

      fireEvent.change(screen.getByTestId('group-add-member-select'), {
        target: { value: 'user-3' },
      })
      fireEvent.click(screen.getByTestId('group-add-member-submit'))

      await waitFor(() => {
        expect(mockAddGroupMember).toHaveBeenCalledWith('org-1', 'grp-1', {
          user_id: 'user-3',
          role: 'ANNOTATOR',
        })
      })
      expect(screen.getByText('Member added')).toBeInTheDocument()
    })

    it('adds a member as group admin via the role select', async () => {
      mockAddGroupMember.mockResolvedValue(
        memberFixture({ user_id: 'user-3', id: 'gm-2', role: 'ORG_ADMIN' }),
      )
      await openMembers()

      fireEvent.change(screen.getByTestId('group-add-member-select'), {
        target: { value: 'user-3' },
      })
      fireEvent.change(screen.getByTestId('group-add-member-role-select'), {
        target: { value: 'ORG_ADMIN' },
      })
      fireEvent.click(screen.getByTestId('group-add-member-submit'))

      await waitFor(() => {
        expect(mockAddGroupMember).toHaveBeenCalledWith('org-1', 'grp-1', {
          user_id: 'user-3',
          role: 'ORG_ADMIN',
        })
      })
    })

    it('shows the group role badge and the org role of each member', async () => {
      mockGetGroupMembers.mockResolvedValue([
        memberFixture({ role: 'ORG_ADMIN', org_role: 'ANNOTATOR' }),
      ])
      await openMembers()

      expect(
        screen.getByTestId('group-member-role-badge-user-2'),
      ).toHaveTextContent('Admin')
      expect(screen.getByTestId('group-member-user-2')).toHaveTextContent(
        'Organization: Annotator',
      )
    })

    it('removes a member', async () => {
      mockRemoveGroupMember.mockResolvedValue({ message: 'ok' })
      await openMembers()

      fireEvent.click(screen.getByTestId('group-member-remove-user-2'))

      await waitFor(() => {
        expect(mockRemoveGroupMember).toHaveBeenCalledWith(
          'org-1',
          'grp-1',
          'user-2',
        )
      })
      expect(screen.getByText('Member removed')).toBeInTheDocument()
    })

    it('changes a member group role via the per-member select', async () => {
      mockUpdateGroupMember.mockResolvedValue(
        memberFixture({ role: 'ORG_ADMIN' }),
      )
      await openMembers()

      const select = screen.getByTestId(
        'group-member-role-select-user-2',
      ) as HTMLSelectElement
      expect(select.value).toBe('CONTRIBUTOR')
      fireEvent.change(select, { target: { value: 'ORG_ADMIN' } })

      await waitFor(() => {
        expect(mockUpdateGroupMember).toHaveBeenCalledWith(
          'org-1',
          'grp-1',
          'user-2',
          { role: 'ORG_ADMIN' },
        )
      })
      expect(await screen.findByText('Member updated')).toBeInTheDocument()
    })

    it('lets a group admin (my_role Admin, no org admin) change roles in their group', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ my_role: 'ORG_ADMIN' })])
      mockUpdateGroupMember.mockResolvedValue(
        memberFixture({ role: 'ANNOTATOR' }),
      )

      renderOrgGroups({ isAdmin: false, canManageGroups: true })
      await waitFor(() => {
        expect(screen.getByTestId('group-my-role-grp-1')).toHaveTextContent(
          'Your role: Admin',
        )
      })
      fireEvent.click(screen.getByTestId('group-members-grp-1'))
      await waitFor(() => {
        expect(
          screen.getByTestId('group-member-role-select-user-2'),
        ).toBeInTheDocument()
      })
      fireEvent.change(screen.getByTestId('group-member-role-select-user-2'), {
        target: { value: 'ANNOTATOR' },
      })

      await waitFor(() => {
        expect(mockUpdateGroupMember).toHaveBeenCalledWith(
          'org-1',
          'grp-1',
          'user-2',
          { role: 'ANNOTATOR' },
        )
      })
    })

    it('hides member controls on groups the group admin does not administrate', async () => {
      mockGetGroups.mockResolvedValue([
        groupFixture({ my_role: 'CONTRIBUTOR', is_member: true }),
      ])

      renderOrgGroups({ isAdmin: false, canManageGroups: true })

      await waitFor(() => {
        expect(screen.getByText('Chair of Civil Law')).toBeInTheDocument()
      })
      expect(
        screen.queryByTestId('group-members-grp-1'),
      ).not.toBeInTheDocument()
    })

    it('surfaces an error banner when the member list fails to load', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockGetGroupMembers.mockRejectedValue({
        response: { data: { detail: 'boom' } },
      })

      renderOrgGroups()
      await waitFor(() => {
        expect(screen.getByTestId('group-members-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-members-grp-1'))

      await waitFor(() => {
        expect(screen.getByTestId('org-groups-message')).toHaveTextContent(
          'boom',
        )
      })
    })

    it('surfaces API details when add/toggle/remove fail', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockGetGroupMembers.mockResolvedValue([memberFixture()])
      mockGetOrganizationMembers.mockResolvedValue([
        {
          user_id: 'user-9',
          user_name: 'Neu Nutzer',
          user_email: 'neu@example.com',
        },
      ])
      mockAddGroupMember.mockRejectedValue({
        response: { data: { detail: 'not an org member' } },
      })
      mockUpdateGroupMember.mockRejectedValue(new Error('nope'))
      mockRemoveGroupMember.mockRejectedValue(new Error('nope'))

      renderOrgGroups()
      await waitFor(() => {
        expect(screen.getByTestId('group-members-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-members-grp-1'))
      await waitFor(() => {
        expect(
          screen.getByTestId('group-add-member-select'),
        ).toBeInTheDocument()
      })

      fireEvent.change(screen.getByTestId('group-add-member-select'), {
        target: { value: 'user-9' },
      })
      fireEvent.click(screen.getByTestId('group-add-member-submit'))
      await waitFor(() => {
        expect(screen.getByTestId('org-groups-message')).toHaveTextContent(
          'not an org member',
        )
      })

      fireEvent.change(screen.getByTestId('group-member-role-select-user-2'), {
        target: { value: 'ANNOTATOR' },
      })
      await waitFor(() => {
        expect(screen.getByTestId('org-groups-message')).toHaveTextContent(
          'Failed to update member',
        )
      })

      fireEvent.click(screen.getByTestId('group-member-remove-user-2'))
      await waitFor(() => {
        expect(screen.getByTestId('org-groups-message')).toHaveTextContent(
          'Failed to remove member',
        )
      })
    })
  })

  describe('edit group (org admin)', () => {
    it('renames, describes and deactivates a group via the inline form', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockUpdateGroup.mockResolvedValue(groupFixture({ name: 'Neu' }))

      renderOrgGroups()
      await waitFor(() => {
        expect(screen.getByTestId('group-edit-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-edit-grp-1'))

      fireEvent.change(screen.getByTestId('group-edit-name-grp-1'), {
        target: { value: 'Lehrstuhl Neu' },
      })
      fireEvent.change(screen.getByTestId('group-edit-description-grp-1'), {
        target: { value: 'Umbenannt' },
      })
      fireEvent.click(screen.getByTestId('group-edit-active-grp-1'))
      fireEvent.click(screen.getByTestId('group-edit-save-grp-1'))

      await waitFor(() => {
        expect(mockUpdateGroup).toHaveBeenCalledWith('org-1', 'grp-1', {
          name: 'Lehrstuhl Neu',
          description: 'Umbenannt',
          is_active: false,
        })
      })
      // List refreshed after the save.
      expect(mockGetGroups).toHaveBeenCalledTimes(2)
    })

    it('keeps the form open and shows the API detail on a failed save', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockUpdateGroup.mockRejectedValue({
        response: { data: { detail: 'name already taken' } },
      })

      renderOrgGroups()
      await waitFor(() => {
        expect(screen.getByTestId('group-edit-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-edit-grp-1'))
      fireEvent.click(screen.getByTestId('group-edit-save-grp-1'))

      await waitFor(() => {
        expect(screen.getByTestId('org-groups-message')).toHaveTextContent(
          'name already taken',
        )
      })
      expect(screen.getByTestId('group-edit-name-grp-1')).toBeInTheDocument()
    })

    it('cancel closes the form without saving', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])

      renderOrgGroups()
      await waitFor(() => {
        expect(screen.getByTestId('group-edit-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-edit-grp-1'))
      fireEvent.click(screen.getByText('Cancel'))

      await waitFor(() => {
        expect(
          screen.queryByTestId('group-edit-name-grp-1'),
        ).not.toBeInTheDocument()
      })
      expect(mockUpdateGroup).not.toHaveBeenCalled()
    })

    it('does not offer edit or delete to non-admins', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ my_role: 'ORG_ADMIN' })])

      renderOrgGroups({ isAdmin: false, canManageGroups: true })
      await waitFor(() => {
        expect(screen.getByText('Chair of Civil Law')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('group-edit-grp-1')).not.toBeInTheDocument()
      expect(screen.queryByTestId('group-delete-grp-1')).not.toBeInTheDocument()
    })
  })

  describe('group jurisdiction', () => {
    async function openMembers(props = {}) {
      renderOrgGroups(props)
      await waitFor(() => {
        expect(screen.getByTestId('group-members-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-members-grp-1'))
      return (await screen.findByTestId(
        'group-jurisdiction-select',
      )) as HTMLSelectElement
    }

    it('follows the organization by default and sets an override', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockUpdateGroupJurisdiction.mockResolvedValue({
        id: 'grp-1',
        jurisdiction: 'FR',
      })
      const onJurisdictionSaved = jest.fn()
      const select = await openMembers({
        organizationJurisdiction: 'DE',
        onJurisdictionSaved,
      })
      expect(select.value).toBe('__inherit__')
      expect(screen.getByTestId('group-jurisdiction')).toHaveTextContent(
        'Same as organization (Germany)',
      )

      fireEvent.change(select, { target: { value: 'FR' } })
      await waitFor(() => expect(onJurisdictionSaved).toHaveBeenCalledTimes(1))
      expect(mockUpdateGroupJurisdiction).toHaveBeenCalledWith(
        'org-1',
        'grp-1',
        'FR',
      )
      expect(screen.getByTestId('org-groups-message')).toHaveTextContent(
        'Jurisdiction saved',
      )

      // The overview (refetched) badges the override.
      mockGetGroups.mockResolvedValue([groupFixture({ jurisdiction: 'FR' })])
      fireEvent.click(screen.getByTestId('group-members-back'))
      expect(
        await screen.findByTestId('group-jurisdiction-badge-grp-1'),
      ).toHaveTextContent('France')
    })

    it('clears an override back to the organization', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ jurisdiction: 'FR' })])
      mockUpdateGroupJurisdiction.mockResolvedValue({
        id: 'grp-1',
        jurisdiction: null,
      })
      const select = await openMembers()
      expect(select.value).toBe('FR')
      fireEvent.change(select, { target: { value: '__inherit__' } })
      await waitFor(() =>
        expect(mockUpdateGroupJurisdiction).toHaveBeenCalledWith(
          'org-1',
          'grp-1',
          null,
        ),
      )
    })

    it('reports a failed save', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      mockUpdateGroupJurisdiction.mockRejectedValue(new Error('403'))
      const select = await openMembers()
      fireEvent.change(select, { target: { value: 'FR' } })
      expect(
        await screen.findByText('The jurisdiction could not be saved'),
      ).toBeInTheDocument()
    })

    it('group admins set it for their own group', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ my_role: 'ORG_ADMIN' })])
      const select = await openMembers({
        isAdmin: false,
        canManageGroups: true,
      })
      expect(select).toBeInTheDocument()
    })
  })

  describe('real names for admins', () => {
    async function openGroup(props = {}) {
      renderOrgGroups(props)
      await waitFor(() => {
        expect(screen.getByTestId('group-members-grp-1')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('group-members-grp-1'))
    }

    it('is off by default and a group admin turns it on', async () => {
      mockGetGroups.mockResolvedValue([groupFixture({ my_role: 'ORG_ADMIN' })])
      mockUpdateGroupRealNames.mockResolvedValue({
        organization_id: 'org-1',
        group_id: 'grp-1',
        admins_see_real_names: true,
      })
      await openGroup({ isAdmin: false, canManageGroups: true })
      const box = await screen.findByTestId('group-real-names-switch')
      const toggle = within(box).getByRole('switch')
      expect(toggle).toHaveAttribute('aria-checked', 'false')
      fireEvent.click(toggle)
      await waitFor(() =>
        expect(within(box).getByRole('switch')).toHaveAttribute(
          'aria-checked',
          'true',
        ),
      )
      expect(mockUpdateGroupRealNames).toHaveBeenCalledWith(
        'org-1',
        'grp-1',
        true,
      )
    })

    it('marks members whose real name the switch shows', async () => {
      mockGetGroups.mockResolvedValue([
        groupFixture({ my_role: 'ORG_ADMIN', admins_see_real_names: true }),
      ])
      mockGetGroupMembers.mockResolvedValue([
        {
          id: 'gm-1',
          group_id: 'grp-1',
          user_id: 'u-1',
          role: 'ANNOTATOR',
          created_at: '2026-01-01T00:00:00Z',
          user_name: 'Lena Lms',
          user_email: 'lena@example.com',
          org_role: 'ANNOTATOR',
          is_lms_account: true,
          is_pseudonymized: false,
          real_name_via_admin_setting: true,
        },
      ])
      await openGroup({ isAdmin: false, canManageGroups: true })
      expect(
        await screen.findByTestId('group-member-real-name-u-1'),
      ).toBeInTheDocument()
    })

    it('members without management rights get no group view or switch', async () => {
      mockGetGroups.mockResolvedValue([groupFixture()])
      renderOrgGroups({ isAdmin: false, canManageGroups: false })
      await waitFor(() => expect(mockGetGroups).toHaveBeenCalled())
      expect(screen.queryByTestId('group-members-grp-1')).toBeNull()
      expect(screen.queryByTestId('group-real-names-switch')).toBeNull()
    })
  })
})
