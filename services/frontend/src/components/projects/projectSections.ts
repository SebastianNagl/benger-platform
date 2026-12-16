/**
 * The sections of the project page that "Sichtbarkeit der Bereiche" switches
 * on and off (Einstellungen card), and whether one is shown.
 *
 * One rule for everything that belongs to a section: its card, the prompts
 * of that section in the Prompts card and its quick actions. Overlays use
 * the same function for the actions they add (the slots
 * `project-editor-actions` and `project-solver-actions` receive the project),
 * so an action of a hidden section disappears with the section:
 *
 *   if (!projectSectionVisible(project, 'evaluation')) return null
 *
 * The switches are the project's `enable_*` columns. All but the
 * questionnaires default to shown (unset reads as on); the questionnaires
 * card is hidden unless switched on.
 */

export type ProjectSection =
  'annotation' | 'generation' | 'evaluation' | 'prompts' | 'questionnaires'

export interface ProjectSectionFlags {
  enable_annotation?: boolean | null
  enable_generation?: boolean | null
  enable_evaluation?: boolean | null
  enable_prompts?: boolean | null
  enable_questionnaires?: boolean | null
}

/** The stored switch of each section. */
export const PROJECT_SECTION_FLAG: Record<
  ProjectSection,
  keyof ProjectSectionFlags
> = {
  annotation: 'enable_annotation',
  generation: 'enable_generation',
  evaluation: 'enable_evaluation',
  prompts: 'enable_prompts',
  questionnaires: 'enable_questionnaires',
}

/** Sections shown only when switched on (the others show unless off). */
const OFF_BY_DEFAULT: ReadonlySet<ProjectSection> = new Set(['questionnaires'])

/** Whether a stored switch value shows its section. */
export function sectionFlagShows(
  section: ProjectSection,
  value: boolean | null | undefined,
): boolean {
  return OFF_BY_DEFAULT.has(section) ? value === true : value !== false
}

/** Whether the project page shows the section (and what belongs to it). */
export function projectSectionVisible(
  project: ProjectSectionFlags | null | undefined,
  section: ProjectSection,
): boolean {
  return sectionFlagShows(section, project?.[PROJECT_SECTION_FLAG[section]])
}
