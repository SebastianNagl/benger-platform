import {
  PROJECT_SECTION_FLAG,
  projectSectionVisible,
  sectionFlagShows,
  type ProjectSection,
} from '../projectSections'

const SHOWN_BY_DEFAULT: ProjectSection[] = [
  'annotation',
  'generation',
  'evaluation',
  'prompts',
]

describe('projectSectionVisible', () => {
  it.each(SHOWN_BY_DEFAULT)('shows %s unless switched off', (section) => {
    const flag = PROJECT_SECTION_FLAG[section]
    expect(projectSectionVisible({}, section)).toBe(true)
    expect(projectSectionVisible({ [flag]: null }, section)).toBe(true)
    expect(projectSectionVisible({ [flag]: true }, section)).toBe(true)
    expect(projectSectionVisible({ [flag]: false }, section)).toBe(false)
  })

  it('hides the questionnaires unless switched on', () => {
    expect(projectSectionVisible({}, 'questionnaires')).toBe(false)
    expect(
      projectSectionVisible({ enable_questionnaires: null }, 'questionnaires'),
    ).toBe(false)
    expect(
      projectSectionVisible({ enable_questionnaires: false }, 'questionnaires'),
    ).toBe(false)
    expect(
      projectSectionVisible({ enable_questionnaires: true }, 'questionnaires'),
    ).toBe(true)
  })

  it('reads a missing project with each section default', () => {
    expect(projectSectionVisible(null, 'generation')).toBe(true)
    expect(projectSectionVisible(undefined, 'questionnaires')).toBe(false)
  })

  it('sectionFlagShows applies the same defaults to a raw value', () => {
    expect(sectionFlagShows('evaluation', undefined)).toBe(true)
    expect(sectionFlagShows('questionnaires', undefined)).toBe(false)
  })
})
