/**
 * Which scopes a user may put a project into: only admins create
 * organization projects (org-wide: the org role ORG_ADMIN; in a group: the
 * group's Admin role, or org admin). Contributors contribute to projects
 * their admins create.
 */

import {
  canCreateInOrganization,
  canCreateWithRole,
  canScopeOrgWide,
  scopeableGroups,
} from '../groupScope'

const group = (id: string, my_role: string | null, is_active = true) => ({
  id,
  is_active,
  is_member: my_role !== null,
  my_role: my_role as any,
})

describe('canCreateWithRole', () => {
  it('admits only ORG_ADMIN', () => {
    expect(canCreateWithRole('ORG_ADMIN')).toBe(true)
    expect(canCreateWithRole('CONTRIBUTOR')).toBe(false)
    expect(canCreateWithRole('ANNOTATOR')).toBe(false)
    expect(canCreateWithRole(null)).toBe(false)
  })
})

describe('canScopeOrgWide', () => {
  it('lets org admins and superadmins scope org-wide, not contributors', () => {
    expect(canScopeOrgWide('ORG_ADMIN')).toBe(true)
    expect(canScopeOrgWide('CONTRIBUTOR')).toBe(false)
    expect(canScopeOrgWide('ANNOTATOR')).toBe(false)
    expect(canScopeOrgWide('CONTRIBUTOR', true)).toBe(true)
  })
})

describe('scopeableGroups', () => {
  const groups = [
    group('g-admin', 'ORG_ADMIN'),
    group('g-contrib', 'CONTRIBUTOR'),
    group('g-none', null),
    group('g-inactive', 'ORG_ADMIN', false),
  ]

  it('offers an org contributor only the groups they administer', () => {
    expect(scopeableGroups(groups, 'CONTRIBUTOR').map((g) => g.id)).toEqual([
      'g-admin',
    ])
  })

  it('offers org admins every active group', () => {
    expect(scopeableGroups(groups, 'ORG_ADMIN').map((g) => g.id)).toEqual([
      'g-admin',
      'g-contrib',
      'g-none',
    ])
  })
})

describe('canCreateInOrganization', () => {
  it('is true for org admins and for the Admin of an active group', () => {
    expect(canCreateInOrganization({ role: 'ORG_ADMIN' })).toBe(true)
    expect(
      canCreateInOrganization({
        role: 'CONTRIBUTOR',
        groups: [{ role: 'ORG_ADMIN', is_active: true }],
      }),
    ).toBe(true)
  })

  it('is false for contributors without an administered group', () => {
    expect(canCreateInOrganization({ role: 'CONTRIBUTOR' })).toBe(false)
    expect(
      canCreateInOrganization({
        role: 'CONTRIBUTOR',
        groups: [
          { role: 'CONTRIBUTOR', is_active: true },
          { role: 'ORG_ADMIN', is_active: false },
        ],
      }),
    ).toBe(false)
  })
})
