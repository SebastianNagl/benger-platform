/**
 * The caller's access tier on one project, as the API resolves it across all
 * of their memberships (`access_tier` on the project response).
 *
 * - `full`: member, owner or staff; every per-project endpoint is open to
 *   them as far as their role allows.
 * - `participant`: joined via share link, discovery enrollment or org exam.
 *   Only the solver endpoints answer (tasks with blinding, own annotations,
 *   drafts, my-tasks, the cohort leaderboard); everything staff-only
 *   (statistics, grading feedback, billing options, LMS links) answers 403.
 * - `attempted`: read access kept through an own submission; even narrower.
 *
 * A project without the field (an older response) counts as full, as the
 * project page always treated it.
 */

type AccessTier = 'full' | 'participant' | 'attempted' | null | undefined

/** Participant or attempted: the viewer must not fire staff-only requests. */
export function isParticipantTier(tier: AccessTier | string): boolean {
  return tier === 'participant' || tier === 'attempted'
}
