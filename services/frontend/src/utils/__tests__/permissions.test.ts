/**
 * Comprehensive tests for permission utility functions
 * Tests the permission logic for different user roles and scenarios
 */

import { Organization, User } from '@/lib/api'
import {
  bestOrgRole,
  canAccessProjectData,
  canAdministerProject,
  canCreateProjects,
  canDeleteProjects,
  canEditTaskData,
  canMakeProjectPublic,
  canStartGeneration,
  canUseExpertView,
  getEffectiveProjectRole,
  getUserPermissions,
  hasOrganization,
  isAnnotatorOnly,
} from '../permissions'

// Mock users for testing
const createMockUser = (overrides: Partial<User> = {}): User => ({
  id: 'test-user-id',
  username: 'testuser',
  email: 'test@example.com',
  name: 'Test User',
  is_superadmin: false,
  is_active: true,
  created_at: '2023-01-01T00:00:00Z',
  role: undefined,
  ...overrides,
})

describe('Permission Utilities', () => {
  describe('canAccessProjectData', () => {
    it('should allow superadmins to access project data regardless of role', () => {
      const superadmin = createMockUser({
        is_superadmin: true,
        role: undefined, // No organization role
      })

      expect(canAccessProjectData(superadmin)).toBe(true)
    })

    it('should allow superadmins with organization roles to access project data', () => {
      const superadminWithRole = createMockUser({
        is_superadmin: true,
        role: 'ANNOTATOR', // Even with lower role, superadmin should have access
      })

      expect(canAccessProjectData(superadminWithRole)).toBe(true)
    })

    it('should allow ORG_ADMIN users to access project data', () => {
      const orgAdmin = createMockUser({ role: 'ORG_ADMIN' })

      expect(canAccessProjectData(orgAdmin)).toBe(true)
    })

    it('should allow CONTRIBUTOR users to access project data', () => {
      const contributor = createMockUser({ role: 'CONTRIBUTOR' })

      expect(canAccessProjectData(contributor)).toBe(true)
    })

    it('should deny ANNOTATOR users access to project data', () => {
      const annotator = createMockUser({ role: 'ANNOTATOR' })

      expect(canAccessProjectData(annotator)).toBe(false)
    })

    it('should deny users with no role access to project data', () => {
      const userWithoutRole = createMockUser({ role: undefined })

      expect(canAccessProjectData(userWithoutRole)).toBe(false)
    })

    it('should deny null users access to project data', () => {
      expect(canAccessProjectData(null)).toBe(false)
    })

    it('should deny users with invalid roles access to project data', () => {
      const userWithInvalidRole = createMockUser({
        role: 'INVALID_ROLE' as any,
      })

      expect(canAccessProjectData(userWithInvalidRole)).toBe(false)
    })
  })

  describe('canCreateProjects', () => {
    it('should allow superadmins to create projects', () => {
      const superadmin = createMockUser({ is_superadmin: true })

      expect(canCreateProjects(superadmin)).toBe(true)
    })

    it('should allow ORG_ADMIN users to create projects', () => {
      const orgAdmin = createMockUser({ role: 'ORG_ADMIN' })

      expect(canCreateProjects(orgAdmin)).toBe(true)
    })

    it('should allow CONTRIBUTOR users to create projects', () => {
      const contributor = createMockUser({ role: 'CONTRIBUTOR' })

      expect(canCreateProjects(contributor)).toBe(true)
    })

    it('lets ANNOTATOR users create projects (a private one is always allowed)', () => {
      const annotator = createMockUser({ role: 'ANNOTATOR' })

      expect(canCreateProjects(annotator)).toBe(true)
    })

    it('should deny null users ability to create projects', () => {
      expect(canCreateProjects(null)).toBe(false)
    })
  })

  describe('canDeleteProjects', () => {
    it('should allow only superadmins to delete projects', () => {
      const superadmin = createMockUser({ is_superadmin: true })

      expect(canDeleteProjects(superadmin)).toBe(true)
    })

    it('should deny ORG_ADMIN users ability to delete projects', () => {
      const orgAdmin = createMockUser({ role: 'ORG_ADMIN' })

      expect(canDeleteProjects(orgAdmin)).toBe(false)
    })

    it('should deny CONTRIBUTOR users ability to delete projects', () => {
      const contributor = createMockUser({ role: 'CONTRIBUTOR' })

      expect(canDeleteProjects(contributor)).toBe(false)
    })

    it('should deny ANNOTATOR users ability to delete projects', () => {
      const annotator = createMockUser({ role: 'ANNOTATOR' })

      expect(canDeleteProjects(annotator)).toBe(false)
    })

    it('should deny null users ability to delete projects', () => {
      expect(canDeleteProjects(null)).toBe(false)
    })
  })

  describe('isAnnotatorOnly', () => {
    it('should identify ANNOTATOR users as annotator-only', () => {
      const annotator = createMockUser({ role: 'ANNOTATOR' })

      expect(isAnnotatorOnly(annotator)).toBe(true)
    })

    it('should not identify superadmins as annotator-only, even with ANNOTATOR role', () => {
      const superadminAnnotator = createMockUser({
        is_superadmin: true,
        role: 'ANNOTATOR',
      })

      expect(isAnnotatorOnly(superadminAnnotator)).toBe(false)
    })

    it('should not identify ORG_ADMIN users as annotator-only', () => {
      const orgAdmin = createMockUser({ role: 'ORG_ADMIN' })

      expect(isAnnotatorOnly(orgAdmin)).toBe(false)
    })

    it('should not identify CONTRIBUTOR users as annotator-only', () => {
      const contributor = createMockUser({ role: 'CONTRIBUTOR' })

      expect(isAnnotatorOnly(contributor)).toBe(false)
    })

    it('should not identify users without roles as annotator-only', () => {
      const userWithoutRole = createMockUser({ role: undefined })

      expect(isAnnotatorOnly(userWithoutRole)).toBe(false)
    })

    it('should handle null users', () => {
      expect(isAnnotatorOnly(null)).toBe(false)
    })
  })

  describe('getUserPermissions', () => {
    it('should return correct permissions for superadmin', () => {
      const superadmin = createMockUser({
        is_superadmin: true,
        role: 'ORG_ADMIN',
      })

      const permissions = getUserPermissions(superadmin)

      expect(permissions).toEqual({
        canCreate: true,
        canAccessData: true,
        canDelete: true,
        canStartGeneration: true,
        canAccessReports: true,
        isAnnotatorOnly: false,
        role: 'superadmin',
        isAuthenticated: true,
      })
    })

    it('should return correct permissions for ORG_ADMIN', () => {
      const orgAdmin = createMockUser({ role: 'ORG_ADMIN' })

      const permissions = getUserPermissions(orgAdmin)

      expect(permissions).toEqual({
        canCreate: true,
        canAccessData: true,
        canDelete: false,
        canStartGeneration: true,
        canAccessReports: true,
        isAnnotatorOnly: false,
        role: 'ORG_ADMIN',
        isAuthenticated: true,
      })
    })

    it('should return correct permissions for CONTRIBUTOR', () => {
      const contributor = createMockUser({ role: 'CONTRIBUTOR' })

      const permissions = getUserPermissions(contributor)

      expect(permissions).toEqual({
        canCreate: true,
        canAccessData: true,
        canDelete: false,
        canStartGeneration: false,
        canAccessReports: true,
        isAnnotatorOnly: false,
        role: 'CONTRIBUTOR',
        isAuthenticated: true,
      })
    })

    it('should return correct permissions for ANNOTATOR', () => {
      const annotator = createMockUser({ role: 'ANNOTATOR' })

      const permissions = getUserPermissions(annotator)

      expect(permissions).toEqual({
        canCreate: true,
        canAccessData: false,
        canDelete: false,
        canStartGeneration: false,
        canAccessReports: true,
        isAnnotatorOnly: true,
        role: 'ANNOTATOR',
        isAuthenticated: true,
      })
    })

    it('should return correct permissions for user without role', () => {
      const userWithoutRole = createMockUser({ role: undefined })

      const permissions = getUserPermissions(userWithoutRole)

      expect(permissions).toEqual({
        canCreate: true,
        canAccessData: false,
        canDelete: false,
        canStartGeneration: false,
        canAccessReports: true,
        isAnnotatorOnly: false,
        role: 'unknown',
        isAuthenticated: true,
      })
    })

    it('should return correct permissions for null user', () => {
      const permissions = getUserPermissions(null)

      expect(permissions).toEqual({
        canCreate: false,
        canAccessData: false,
        canDelete: false,
        canStartGeneration: false,
        canAccessReports: true,
        isAnnotatorOnly: false,
        role: 'none',
        isAuthenticated: false,
      })
    })
  })

  describe('canStartGeneration', () => {
    it('should allow superadmins to start generation', () => {
      const superadmin = createMockUser({ is_superadmin: true })
      expect(canStartGeneration(superadmin)).toBe(true)
    })

    it('should allow ORG_ADMIN to start generation', () => {
      const orgAdmin = createMockUser({ role: 'ORG_ADMIN' })
      expect(canStartGeneration(orgAdmin)).toBe(true)
    })

    it('should deny CONTRIBUTOR from starting generation', () => {
      // Contributors contribute; starting runs administers the project.
      const contributor = createMockUser({ role: 'CONTRIBUTOR' })
      expect(canStartGeneration(contributor)).toBe(false)
    })

    it('should deny ANNOTATOR from starting generation', () => {
      const annotator = createMockUser({ role: 'ANNOTATOR' })
      expect(canStartGeneration(annotator)).toBe(false)
    })

    it('should deny null users from starting generation', () => {
      expect(canStartGeneration(null)).toBe(false)
    })

    it('should deny users with no role from starting generation', () => {
      const userWithoutRole = createMockUser({ role: undefined })
      expect(canStartGeneration(userWithoutRole)).toBe(false)
    })
  })

  describe('hasOrganization', () => {
    const createMockOrganization = (
      overrides: Partial<Organization> = {},
    ): Organization => ({
      id: 'test-org-id',
      name: 'Test Organization',
      created_at: '2023-01-01T00:00:00Z',
      ...overrides,
    })

    it('should return true when organizations array has one item', () => {
      const organizations = [createMockOrganization()]
      expect(hasOrganization(organizations)).toBe(true)
    })

    it('should return true when organizations array has multiple items', () => {
      const organizations = [
        createMockOrganization({ id: 'org-1', name: 'Org 1' }),
        createMockOrganization({ id: 'org-2', name: 'Org 2' }),
        createMockOrganization({ id: 'org-3', name: 'Org 3' }),
      ]
      expect(hasOrganization(organizations)).toBe(true)
    })

    it('should return false when organizations array is empty', () => {
      expect(hasOrganization([])).toBe(false)
    })
  })

  describe('Edge Cases', () => {
    it('should handle users with mixed case roles', () => {
      const userWithMixedCase = createMockUser({ role: 'org_admin' as any })

      // Our system should be case-sensitive and only accept exact matches
      expect(canAccessProjectData(userWithMixedCase)).toBe(false)
      // Creating (a private project) needs no role at all.
      expect(canCreateProjects(userWithMixedCase)).toBe(true)
    })

    it('should handle inactive users correctly', () => {
      const inactiveUser = createMockUser({
        is_active: false,
        role: 'ORG_ADMIN',
      })

      // Permissions should still work based on role, even if user is inactive
      // The active check is handled at the authentication level
      expect(canAccessProjectData(inactiveUser)).toBe(true)
      expect(canCreateProjects(inactiveUser)).toBe(true)
    })

    it('should prioritize superadmin flag over role restrictions', () => {
      const superadminWithLowerRole = createMockUser({
        is_superadmin: true,
        role: 'ANNOTATOR',
      })

      expect(canAccessProjectData(superadminWithLowerRole)).toBe(true)
      expect(canCreateProjects(superadminWithLowerRole)).toBe(true)
      expect(canDeleteProjects(superadminWithLowerRole)).toBe(true)
      expect(isAnnotatorOnly(superadminWithLowerRole)).toBe(false)
    })
  })
})

// Tests for the public-tier additions: getEffectiveProjectRole,
// canMakeProjectPublic, and the project-aware overloads.
// (helpers imported at the top of the file.)

const mkUser = (overrides: Partial<any> = {}): any => ({
  id: 'user-1',
  is_superadmin: false,
  role: undefined,
  ...overrides,
})

const mkProject = (overrides: Partial<any> = {}): any => ({
  created_by: 'creator-1',
  is_public: false,
  public_role: null,
  ...overrides,
})

describe('bestOrgRole', () => {
  it('returns null without memberships', () => {
    expect(bestOrgRole(null)).toBeNull()
    expect(bestOrgRole(undefined)).toBeNull()
    expect(bestOrgRole([])).toBeNull()
    expect(bestOrgRole([{ role: null }, {}])).toBeNull()
  })

  it('returns the highest role across memberships in any order', () => {
    expect(bestOrgRole([{ role: 'ANNOTATOR' }])).toBe('ANNOTATOR')
    expect(bestOrgRole([{ role: 'ANNOTATOR' }, { role: 'CONTRIBUTOR' }])).toBe(
      'CONTRIBUTOR',
    )
    expect(
      bestOrgRole([
        { role: 'CONTRIBUTOR' },
        { role: 'ORG_ADMIN' },
        { role: 'ANNOTATOR' },
      ]),
    ).toBe('ORG_ADMIN')
  })
})

describe('canEditTaskData with API effective_role', () => {
  it('prefers the per-project effective_role over the local mirror', () => {
    expect(
      canEditTaskData(
        mkUser({ id: 'visitor' }),
        mkProject({ created_by: 'someone', effective_role: 'ORG_ADMIN' }),
      ),
    ).toBe(true)
    expect(
      canEditTaskData(
        mkUser({ id: 'visitor', role: 'ORG_ADMIN' }),
        mkProject({ created_by: 'someone', effective_role: 'CONTRIBUTOR' }),
      ),
    ).toBe(false)
    // No effective_role in the response: the local mirror still decides
    // (the creator resolves to ORG_ADMIN).
    expect(canEditTaskData(mkUser({ id: 'creator-1' }), mkProject())).toBe(true)
  })
})

describe('Public visibility helpers', () => {
  describe('getEffectiveProjectRole', () => {
    it('returns null for null user or project', () => {
      expect(getEffectiveProjectRole(null, mkProject())).toBeNull()
      expect(getEffectiveProjectRole(mkUser(), null)).toBeNull()
    })

    it('returns ORG_ADMIN for superadmins', () => {
      expect(
        getEffectiveProjectRole(mkUser({ is_superadmin: true }), mkProject()),
      ).toBe('ORG_ADMIN')
    })

    it('returns ORG_ADMIN for the creator of a project without organizations', () => {
      expect(
        getEffectiveProjectRole(
          mkUser({ id: 'creator-1' }),
          mkProject({ created_by: 'creator-1' }),
        ),
      ).toBe('ORG_ADMIN')
      expect(
        getEffectiveProjectRole(
          mkUser({ id: 'creator-1' }),
          mkProject({
            created_by: 'creator-1',
            is_private: true,
            organizations: [{ id: 'org-1', name: 'Org' }],
          }),
        ),
      ).toBe('ORG_ADMIN')
    })

    it('sees no creator when an id is missing on either side', () => {
      expect(
        getEffectiveProjectRole(
          mkUser({ id: undefined }),
          mkProject({ created_by: undefined }),
        ),
      ).toBeNull()
    })

    it('keeps the creator of an organization project at their own role, at least CONTRIBUTOR', () => {
      const orgProject = mkProject({
        created_by: 'creator-1',
        organizations: [{ id: 'org-1', name: 'Org' }],
      })
      expect(
        getEffectiveProjectRole(mkUser({ id: 'creator-1' }), orgProject),
      ).toBe('CONTRIBUTOR')
      expect(
        getEffectiveProjectRole(
          mkUser({ id: 'creator-1' }),
          orgProject,
          'CONTRIBUTOR',
        ),
      ).toBe('CONTRIBUTOR')
      expect(
        getEffectiveProjectRole(
          mkUser({ id: 'creator-1' }),
          orgProject,
          'ORG_ADMIN',
        ),
      ).toBe('ORG_ADMIN')
    })

    it('returns the explicit org role when provided', () => {
      expect(
        getEffectiveProjectRole(mkUser(), mkProject(), 'CONTRIBUTOR'),
      ).toBe('CONTRIBUTOR')
    })

    it('falls back to public_role for public projects when user has no other claim', () => {
      expect(
        getEffectiveProjectRole(
          mkUser(),
          mkProject({ is_public: true, public_role: 'CONTRIBUTOR' }),
        ),
      ).toBe('CONTRIBUTOR')
    })

    it('does not fall back to public_role when project is not public', () => {
      expect(
        getEffectiveProjectRole(
          mkUser(),
          mkProject({ is_public: false, public_role: 'CONTRIBUTOR' }),
        ),
      ).toBeNull()
    })

    it('prefers org role over public_role fallback', () => {
      expect(
        getEffectiveProjectRole(
          mkUser(),
          mkProject({ is_public: true, public_role: 'CONTRIBUTOR' }),
          'ANNOTATOR',
        ),
      ).toBe('ANNOTATOR')
    })
  })

  describe('canMakeProjectPublic', () => {
    it('false for null user or project', () => {
      expect(canMakeProjectPublic(null, mkProject())).toBe(false)
      expect(canMakeProjectPublic(mkUser(), null)).toBe(false)
    })

    it('true for superadmins', () => {
      expect(
        canMakeProjectPublic(mkUser({ is_superadmin: true }), mkProject()),
      ).toBe(true)
    })

    it('true for the creator', () => {
      expect(
        canMakeProjectPublic(
          mkUser({ id: 'me' }),
          mkProject({ created_by: 'me' }),
        ),
      ).toBe(true)
    })

    it('false for a stranger', () => {
      expect(
        canMakeProjectPublic(
          mkUser({ id: 'stranger' }),
          mkProject({ created_by: 'creator-1' }),
        ),
      ).toBe(false)
    })
  })

  describe('canAccessProjectData with project context', () => {
    it('public CONTRIBUTOR visitor passes', () => {
      expect(
        canAccessProjectData(mkUser({ id: 'visitor' }), {
          project: mkProject({
            created_by: 'someone',
            is_public: true,
            public_role: 'CONTRIBUTOR',
          }),
        }),
      ).toBe(true)
    })

    it('public ANNOTATOR visitor is denied (annotator does not get TASK_EDIT-level access)', () => {
      expect(
        canAccessProjectData(mkUser({ id: 'visitor' }), {
          project: mkProject({
            created_by: 'someone',
            is_public: true,
            public_role: 'ANNOTATOR',
          }),
        }),
      ).toBe(false)
    })

    it('non-public project with no role still denied for stranger', () => {
      expect(
        canAccessProjectData(mkUser({ id: 'visitor' }), {
          project: mkProject({ created_by: 'someone' }),
        }),
      ).toBe(false)
    })

    it('falls through to legacy user.role check when no project supplied', () => {
      expect(canAccessProjectData(mkUser({ role: 'CONTRIBUTOR' }))).toBe(true)
      expect(canAccessProjectData(mkUser({ role: 'ANNOTATOR' }))).toBe(false)
    })

    it('is not granted by private mode alone', () => {
      expect(
        canAccessProjectData(mkUser({ role: 'ANNOTATOR' }), {
          isPrivateMode: true,
        }),
      ).toBe(false)
      expect(canAccessProjectData(mkUser(), { isPrivateMode: true })).toBe(
        false,
      )
    })

    it('is granted by an elevated role in ANY membership, whatever the selected org', () => {
      expect(
        canAccessProjectData(mkUser({ role: 'ANNOTATOR' }), {
          isPrivateMode: true,
          organizations: [{ role: 'ANNOTATOR' }, { role: 'CONTRIBUTOR' }],
        }),
      ).toBe(true)
      expect(
        canAccessProjectData(mkUser({ role: 'ANNOTATOR' }), {
          organizations: [{ role: 'ORG_ADMIN' }],
        }),
      ).toBe(true)
      // A supplied membership list replaces the legacy user.role fallback.
      expect(
        canAccessProjectData(mkUser({ role: 'CONTRIBUTOR' }), {
          organizations: [{ role: 'ANNOTATOR' }],
        }),
      ).toBe(false)
    })

    it('prefers the API per-project effective_role over the local mirror', () => {
      expect(
        canAccessProjectData(mkUser({ id: 'visitor' }), {
          isPrivateMode: true,
          project: mkProject({
            created_by: 'someone',
            effective_role: 'CONTRIBUTOR',
          }),
        }),
      ).toBe(true)
      // Elevated elsewhere, but ANNOTATOR on this project per the API.
      expect(
        canAccessProjectData(mkUser({ id: 'visitor', role: 'ORG_ADMIN' }), {
          project: mkProject({
            created_by: 'someone',
            effective_role: 'ANNOTATOR',
          }),
          organizations: [{ role: 'ORG_ADMIN' }],
        }),
      ).toBe(false)
    })
  })

  describe('canStartGeneration with project context', () => {
    it('public CONTRIBUTOR visitor is denied (runs administer the project)', () => {
      expect(
        canStartGeneration(
          mkUser({ id: 'visitor' }),
          mkProject({
            created_by: 'someone',
            is_public: true,
            public_role: 'CONTRIBUTOR',
          }),
        ),
      ).toBe(false)
    })

    it("follows the API's can_administer over the role", () => {
      expect(
        canStartGeneration(
          mkUser({ id: 'visitor' }),
          mkProject({ effective_role: 'CONTRIBUTOR', can_administer: false }),
        ),
      ).toBe(false)
      expect(
        canStartGeneration(
          mkUser({ id: 'visitor' }),
          mkProject({ effective_role: 'ORG_ADMIN', can_administer: true }),
        ),
      ).toBe(true)
    })

    it('public ANNOTATOR visitor is denied', () => {
      expect(
        canStartGeneration(
          mkUser({ id: 'visitor' }),
          mkProject({
            created_by: 'someone',
            is_public: true,
            public_role: 'ANNOTATOR',
          }),
        ),
      ).toBe(false)
    })

    it('legacy user.role still respected when no project supplied', () => {
      expect(canStartGeneration(mkUser({ role: 'ORG_ADMIN' }))).toBe(true)
      expect(canStartGeneration(mkUser({ role: 'ANNOTATOR' }))).toBe(false)
    })
  })

  describe('canEditTaskData', () => {
    it('false for a null user', () => {
      expect(canEditTaskData(null)).toBe(false)
      expect(canEditTaskData(null, mkProject())).toBe(false)
    })

    it('true for superadmins regardless of project', () => {
      expect(canEditTaskData(mkUser({ is_superadmin: true }))).toBe(true)
      expect(
        canEditTaskData(mkUser({ is_superadmin: true }), mkProject()),
      ).toBe(true)
    })

    describe('with a project (per-project context)', () => {
      it('true for the project creator', () => {
        expect(
          canEditTaskData(
            mkUser({ id: 'creator-1' }),
            mkProject({ created_by: 'creator-1' }),
          ),
        ).toBe(true)
      })

      it('false for a non-creator without an org-admin claim', () => {
        expect(
          canEditTaskData(
            mkUser({ id: 'stranger', role: 'CONTRIBUTOR' }),
            mkProject({ created_by: 'creator-1' }),
          ),
        ).toBe(false)
      })

      it('false for a public CONTRIBUTOR visitor (only ORG_ADMIN may edit)', () => {
        expect(
          canEditTaskData(
            mkUser({ id: 'visitor' }),
            mkProject({
              created_by: 'someone',
              is_public: true,
              public_role: 'CONTRIBUTOR',
            }),
          ),
        ).toBe(false)
      })
    })

    describe('without a project (global /data hint)', () => {
      it('true only for ORG_ADMIN', () => {
        expect(canEditTaskData(mkUser({ role: 'ORG_ADMIN' }))).toBe(true)
      })

      it('false for CONTRIBUTOR and ANNOTATOR', () => {
        expect(canEditTaskData(mkUser({ role: 'CONTRIBUTOR' }))).toBe(false)
        expect(canEditTaskData(mkUser({ role: 'ANNOTATOR' }))).toBe(false)
      })
    })
  })

  describe('canUseExpertView', () => {
    const org = (
      slug: string,
      role: Organization['role'],
      overrides: Partial<Organization> = {},
    ): Organization => ({
      id: `org-${slug}`,
      name: slug,
      display_name: slug,
      slug,
      is_active: true,
      created_at: '2023-01-01T00:00:00Z',
      role,
      ...overrides,
    })

    it('returns false for an unauthenticated user', () => {
      expect(canUseExpertView(null, [], { isPrivateMode: true })).toBe(false)
    })

    it('allows superadmins regardless of org context or role', () => {
      const superadmin = createMockUser({ is_superadmin: true })
      // On an org subdomain where they are merely an annotator.
      expect(
        canUseExpertView(superadmin, [org('a', 'ANNOTATOR')], {
          isPrivateMode: false,
          orgSlug: 'a',
        }),
      ).toBe(true)
      // In private mode with no qualifying memberships.
      expect(canUseExpertView(superadmin, [], { isPrivateMode: true })).toBe(
        true,
      )
    })

    describe('on an org subdomain (gated by role in THAT org)', () => {
      // Contributor in A, annotator in B.
      const user = createMockUser()
      const orgs = [org('a', 'CONTRIBUTOR'), org('b', 'ANNOTATOR')]

      it('shows the toggle on org A where the user is a contributor', () => {
        expect(
          canUseExpertView(user, orgs, { isPrivateMode: false, orgSlug: 'a' }),
        ).toBe(true)
      })

      it('hides the toggle on org B where the user is only an annotator', () => {
        expect(
          canUseExpertView(user, orgs, { isPrivateMode: false, orgSlug: 'b' }),
        ).toBe(false)
      })

      it('allows ORG_ADMIN in the active org', () => {
        expect(
          canUseExpertView(createMockUser(), [org('a', 'ORG_ADMIN')], {
            isPrivateMode: false,
            orgSlug: 'a',
          }),
        ).toBe(true)
      })

      it('hides the toggle when the user is not a member of the active org', () => {
        expect(
          canUseExpertView(user, orgs, { isPrivateMode: false, orgSlug: 'c' }),
        ).toBe(false)
      })
    })

    describe('in private mode (CONTRIBUTOR+ in any org)', () => {
      it('allows a user who is a contributor in at least one org', () => {
        expect(
          canUseExpertView(
            createMockUser(),
            [org('a', 'ANNOTATOR'), org('b', 'CONTRIBUTOR')],
            { isPrivateMode: true },
          ),
        ).toBe(true)
      })

      it('denies a user who is annotator-only across all orgs', () => {
        expect(
          canUseExpertView(
            createMockUser(),
            [org('a', 'ANNOTATOR'), org('b', 'ANNOTATOR')],
            { isPrivateMode: true },
          ),
        ).toBe(false)
      })

      it('denies a user with no organizations', () => {
        expect(
          canUseExpertView(createMockUser(), [], { isPrivateMode: true }),
        ).toBe(false)
      })
    })

    it('denies a pure self-signup student (no org subdomain, not private mode)', () => {
      expect(
        canUseExpertView(createMockUser(), [], {
          isPrivateMode: false,
          orgSlug: null,
        }),
      ).toBe(false)
    })
  })
})

describe('canAdministerProject', () => {
  it('follows the API decision first', () => {
    expect(
      canAdministerProject(
        mkUser({ id: 'creator-1' }),
        mkProject({ effective_role: 'CONTRIBUTOR', can_administer: false }),
      ),
    ).toBe(false)
    expect(
      canAdministerProject(
        mkUser({ id: 'visitor' }),
        mkProject({ created_by: 'someone', can_administer: true }),
      ),
    ).toBe(true)
  })

  it('falls back to the effective role, then to the local mirror', () => {
    expect(
      canAdministerProject(
        mkUser({ id: 'visitor' }),
        mkProject({ created_by: 'someone', effective_role: 'ORG_ADMIN' }),
      ),
    ).toBe(true)
    expect(
      canAdministerProject(
        mkUser({ id: 'visitor' }),
        mkProject({ created_by: 'someone', effective_role: 'CONTRIBUTOR' }),
      ),
    ).toBe(false)
    expect(canAdministerProject(mkUser({ id: 'creator-1' }), mkProject())).toBe(
      true,
    )
  })

  it('is false without a user or project and true for superadmins', () => {
    expect(canAdministerProject(null, mkProject())).toBe(false)
    expect(
      canAdministerProject(null, mkProject({ can_administer: true })),
    ).toBe(true)
    expect(canAdministerProject(mkUser(), null)).toBe(false)
    expect(
      canAdministerProject(mkUser({ is_superadmin: true }), mkProject()),
    ).toBe(true)
  })
})
