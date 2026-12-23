/**
 * Permission utility functions for role-based access control
 * Centralizes all permission logic for consistent application across the frontend
 */

import { Organization, OrganizationRole, User } from '@/lib/api'
import { Project } from '@/types/labelStudio'

/**
 * Resolve the effective role a user holds for a project. Mirrors the backend
 * helper of the same intent (services/api/services/project_access.py:
 * get_effective_project_role); the API's per-project `effective_role` wins
 * wherever a response carries it.
 *
 * Order:
 *   1. Superadmin → ORG_ADMIN. The project creator → ORG_ADMIN on a private
 *      project or one without organizations; on an organization project
 *      their org role, but at least CONTRIBUTOR (contributors contribute to
 *      a project their organization's admins run, also when they created it)
 *   2. The user's org-membership role for an org assigned to the project
 *   3. Public projects → fall back to project.public_role
 *   4. Otherwise null
 */
export const getEffectiveProjectRole = (
  user: User | null,
  project: Pick<
    Project,
    'created_by' | 'is_public' | 'public_role' | 'is_private' | 'organizations'
  > | null,
  orgRole?: 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR' | null,
): 'ORG_ADMIN' | 'CONTRIBUTOR' | 'ANNOTATOR' | null => {
  if (!user || !project) return null
  if (user.is_superadmin) return 'ORG_ADMIN'
  // A missing id on either side is no creatorship ("undefined" equals
  // "undefined" as strings).
  if (
    user.id != null &&
    project.created_by != null &&
    String(user.id) === String(project.created_by)
  ) {
    if (project.is_private || !project.organizations?.length) return 'ORG_ADMIN'
    return orgRole === 'ORG_ADMIN' ? 'ORG_ADMIN' : 'CONTRIBUTOR'
  }
  if (orgRole) return orgRole
  if (project.is_public && project.public_role) return project.public_role
  return null
}

/**
 * Highest role the user holds across a set of organization memberships
 * (ORG_ADMIN > CONTRIBUTOR > ANNOTATOR), independent of which organization
 * is currently selected. Returns null when there is no membership at all.
 */
export const bestOrgRole = (
  organizations: Array<{ role?: OrganizationRole | null }> | null | undefined,
): OrganizationRole | null => {
  if (!organizations || organizations.length === 0) return null
  let best: OrganizationRole | null = null
  for (const org of organizations) {
    const role = org.role ?? null
    if (role === 'ORG_ADMIN') return 'ORG_ADMIN'
    if (role === 'CONTRIBUTOR') best = 'CONTRIBUTOR'
    else if (role === 'ANNOTATOR' && best === null) best = 'ANNOTATOR'
  }
  return best
}

const isElevatedRole = (role?: string | null): boolean =>
  role === 'ORG_ADMIN' || role === 'CONTRIBUTOR'

/**
 * Whether the user can flip a project to public visibility.
 * Per design: project creator + superadmins.
 */
export const canMakeProjectPublic = (
  user: User | null,
  project: Pick<Project, 'created_by'> | null,
): boolean => {
  if (!user || !project) return false
  if (user.is_superadmin) return true
  return String(user.id) === String(project.created_by)
}

/**
 * Every signed-in user may create a project: a private one always, an
 * organization one in any org where they are ORG_ADMIN, or in a group they
 * are the Admin of (the wizard offers exactly those, the API checks the
 * membership). Contributors contribute to projects their admins create.
 */
export const canCreateProjects = (user: User | null): boolean => !!user

/**
 * Check if user can access project data/management features.
 *
 * Access is resolved from the user's memberships, never from the selected
 * organization context: a private-mode session grants nothing by itself.
 *
 * - With a `project`: the API's per-project `effective_role` decides
 *   (ORG_ADMIN / CONTRIBUTOR). When the response carries none, fall back to
 *   the local effective-role mirror (creator, public_role).
 * - Without a project (the global /data, /generations, /evaluations pages):
 *   the highest role across `organizations`, falling back to the legacy
 *   `user.role` when no membership list is supplied.
 *
 * `isPrivateMode` stays in the options for callers but no longer grants
 * anything.
 */
export const canAccessProjectData = (
  user: User | null,
  options?: {
    isPrivateMode?: boolean
    project?: Pick<
      Project,
      'created_by' | 'is_public' | 'public_role' | 'effective_role'
    > | null
    organizations?: Array<{ role?: OrganizationRole | null }> | null
  },
): boolean => {
  if (!user) return false
  if (user.is_superadmin) return true
  if (options?.project) {
    const eff =
      options.project.effective_role ??
      getEffectiveProjectRole(user, options.project)
    return isElevatedRole(eff)
  }
  return isElevatedRole(bestOrgRole(options?.organizations) ?? user.role)
}

/**
 * Check if user can edit individual task data.
 * Allowed: superadmins and project admins only (not contributors).
 *
 * When a `project` is supplied (per-project context), the API's
 * `can_administer` decides, else its per-project `effective_role` must be
 * ORG_ADMIN; when the response carries neither, the local effective-role
 * mirror decides (covers the creator of a project without organizations).
 * Without a project (the global /data page, which spans orgs), fall back to
 * the user's org-context role as a UI hint - the backend remains the source
 * of truth and returns 403 for tasks the user may not edit.
 */
export const canEditTaskData = (
  user: User | null,
  project?: Pick<
    Project,
    | 'created_by'
    | 'is_public'
    | 'public_role'
    | 'effective_role'
    | 'can_administer'
    | 'is_private'
    | 'organizations'
  > | null,
): boolean => {
  if (!user) return false
  if (user.is_superadmin) return true
  if (project) return canAdministerProject(user, project)
  return user.role === 'ORG_ADMIN'
}

/**
 * Check if user can delete projects
 * Only superadmins can delete projects
 */
export const canDeleteProjects = (user: User | null): boolean => {
  if (!user) return false
  return user.is_superadmin
}

/**
 * Check if user can only annotate (view-only access)
 * Annotators can only view and annotate, not create or manage projects
 */
export const isAnnotatorOnly = (user: User | null): boolean => {
  if (!user) return false

  // Superadmins are never annotator-only
  if (user.is_superadmin) return false

  // Only annotators have view-only access
  return user.role === 'ANNOTATOR'
}

/**
 * Whether the user may administer a project: change its settings and setup,
 * manage its tasks and members, import, export, start generation and
 * evaluation runs. The API's per-project `can_administer` decides; without
 * it the API's `effective_role` must be ORG_ADMIN, and without that the
 * local effective-role mirror.
 */
export const canAdministerProject = (
  user: User | null,
  project?: Pick<
    Project,
    | 'created_by'
    | 'is_public'
    | 'public_role'
    | 'effective_role'
    | 'can_administer'
    | 'is_private'
    | 'organizations'
  > | null,
): boolean => {
  if (!project) return false
  if (user?.is_superadmin) return true
  // The API's decision needs no user object.
  if (project.can_administer != null) return project.can_administer
  if (!user) return false
  if (project.effective_role != null)
    return project.effective_role === 'ORG_ADMIN'
  return getEffectiveProjectRole(user, project) === 'ORG_ADMIN'
}

/**
 * Check if user can start generations (and evaluation runs): superadmins and
 * the project's admins (`canAdministerProject`), never contributors or
 * public visitors (the API's rule). Without a project only the global
 * ORG_ADMIN role is a hint; the API decides per project.
 */
export const canStartGeneration = (
  user: User | null,
  project?: Pick<
    Project,
    | 'created_by'
    | 'is_public'
    | 'public_role'
    | 'effective_role'
    | 'can_administer'
    | 'is_private'
    | 'organizations'
  > | null,
): boolean => {
  if (!user) return false
  if (user.is_superadmin) return true
  if (project) return canAdministerProject(user, project)
  return user.role === 'ORG_ADMIN'
}

/**
 * Check if user can access the reports list (/reports).
 *
 * Everyone can, including anonymous visitors: the API filters what each
 * caller may see (anonymous → public reports, members → public + own
 * organizations' published reports, superadmins → all published). The
 * parameter is kept so callers (and the permission summary) stay uniform.
 */
export const canAccessReports = (_user: User | null): boolean => {
  return true
}

/**
 * Get user permission summary for debugging/display
 */
export const getUserPermissions = (user: User | null) => {
  if (!user) {
    return {
      canCreate: false,
      canAccessData: false,
      canDelete: false,
      canStartGeneration: false,
      canAccessReports: canAccessReports(null),
      isAnnotatorOnly: false,
      role: 'none',
      isAuthenticated: false,
    }
  }

  return {
    canCreate: canCreateProjects(user),
    canAccessData: canAccessProjectData(user),
    canDelete: canDeleteProjects(user),
    canStartGeneration: canStartGeneration(user),
    canAccessReports: canAccessReports(user),
    isAnnotatorOnly: isAnnotatorOnly(user),
    role: user.is_superadmin ? 'superadmin' : user.role || 'unknown',
    isAuthenticated: true,
  }
}

/**
 * Check if user has at least one organization membership
 * Users without organizations have limited access to project features
 */
export const hasOrganization = (organizations: Organization[]): boolean => {
  return organizations.length > 0
}

/**
 * Whether the user is allowed to switch into the "expert" view (the full
 * platform UI), and therefore whether the student⇄expert toggle should be
 * shown at all (Issue #35).
 *
 * This is a CAPABILITY check — it must be recomputed every render from the
 * user + org context and NEVER read back from the persisted uiMode (which is
 * just a UI preference, not an authorization source).
 *
 * Gating:
 *   - Superadmins → always allowed.
 *   - On an org subdomain (orgSlug set, not private mode): allowed only if the
 *     user's role *in that specific org* is CONTRIBUTOR or ORG_ADMIN. An
 *     annotator-only-in-this-org user sees no toggle even if they are an admin
 *     in some other org.
 *   - In private mode: allowed if the user is CONTRIBUTOR+ in at least one org.
 *   - Otherwise (pure self-signup students with no qualifying membership) →
 *     not allowed; they are student-only.
 */
export const canUseExpertView = (
  user: User | null,
  organizations: Organization[],
  opts: { isPrivateMode: boolean; orgSlug?: string | null },
): boolean => {
  if (!user) return false
  if (user.is_superadmin) return true

  const isElevated = (role?: OrganizationRole | null): boolean =>
    role === 'ORG_ADMIN' || role === 'CONTRIBUTOR'

  // On an org subdomain, the toggle is gated by the user's role in THAT org.
  if (!opts.isPrivateMode && opts.orgSlug) {
    const org = organizations.find((o) => o.slug === opts.orgSlug)
    return isElevated(org?.role)
  }

  // Private mode: elevated in at least one org unlocks the expert view.
  if (opts.isPrivateMode) {
    return organizations.some((o) => isElevated(o.role))
  }

  return false
}
