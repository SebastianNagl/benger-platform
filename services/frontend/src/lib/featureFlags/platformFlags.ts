/**
 * The platform's own feature flags (core 2.75; registered in
 * services/shared/feature_flags/registry.py, documented in
 * docs/features/feature-flags.md). Off by default: with a flag off its
 * pages answer as not found and its entry points, panels and counts are
 * not rendered, so the platform looks as it did before the feature.
 */

/**
 * Variant experiments and their analyses: variant designs, per-item
 * answers, generation fidelity (request record, answer-format options,
 * format retry, runs cap 100), panel models, analysis runs, codes and
 * coding validation, annotator agreement and the report's Analyses section.
 */
export const VARIANT_EXPERIMENTS = 'variant_experiments'

/** The compliance records and the /compliance route shells. */
export const COMPLIANCE_RECORDS = 'compliance_records'

/**
 * The report as the project's paper: authorship of project owners and
 * organization admins, the publish rule for every project type and the
 * data, generation, human evaluation and reproducibility parts.
 */
export const REPORT_PAPER = 'report_paper'

/**
 * In-app problem reports: the "Report a problem" entries (footer, error
 * pages), the report dialog with its technical context and the
 * superadmin list at /admin/bug-reports.
 */
export const BUG_REPORTS = 'bug_reports'

/**
 * The leaderboards: the /leaderboards page, the student leaderboard, a
 * project's cohort leaderboard and their entries in navigation and search.
 * Unlike the flags above it is on for everyone by default; an admin can
 * leave single organizations out (state `everyone_except`). Entries that
 * are on by default only disappear once the answer is `off`
 * (`useFeatureFlagStatus`), so nobody sees them pop in while it loads.
 */
export const LEADERBOARDS = 'leaderboards'

/**
 * Per-task schedules: the list of task schedules (own access window and
 * time limit of each task) in the project settings' access window section,
 * and the read-only schedule on the project data page and the task page.
 * Off: they are gone and the API refuses schedule changes; a schedule
 * already stored still applies.
 */
export const TASK_SCHEDULES = 'task_schedules'

/**
 * The flags registered with the default state `everyone`. When the flags
 * request fails they read on, as the server answers them for nearly every
 * viewer, and the API still decides what it serves; every other flag reads
 * off. Keep in step with the flags registered STATE_EVERYONE in
 * services/shared/feature_flags/registry.py.
 */
export const DEFAULT_ON_FLAGS: Readonly<Record<string, boolean>> =
  Object.freeze({ [LEADERBOARDS]: true })
