/**
 * Behavioral tests for the StepProjectInfo wizard step.
 *
 * Covers uncovered branches: feature checkbox toggling, visibility radio
 * switching, the async organization list (loaded / empty / error), org
 * checkbox multi-select, the public-role section, and inline error display.
 *
 * @jest-environment jsdom
 */

import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StepProjectInfo } from '../StepProjectInfo'
import { INITIAL_WIZARD_DATA, WizardData } from '../types'

// Plain key-returning translation mock (mirrors ProjectCreationWizard.test.tsx)
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, _vars?: Record<string, unknown>) => key,
    locale: 'en',
  }),
}))

// Organization list comes from organizationsAPI.getOrganizations();
// per-org group lists from organizationsAPI.getGroups()
jest.mock('@/lib/api/organizations', () => ({
  organizationsAPI: {
    getOrganizations: jest.fn(),
    getGroups: jest.fn(),
  },
}))

// Extension slots below the feature checkboxes (extended registers the
// experimental KI-Generator and AI-Bewertungsbogen feature rows there).
// Null = community edition.
let mockSyntheticSlot:
  | ((props: { checked?: boolean; onToggle?: () => void }) => JSX.Element)
  | null = null
let mockRubricSlot:
  | ((props: { checked?: boolean; onToggle?: () => void }) => JSX.Element)
  | null = null
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: (name: string) =>
    name === 'ProjectWizardSyntheticEntry'
      ? mockSyntheticSlot
      : name === 'ProjectWizardRubricEntry'
        ? mockRubricSlot
        : null,
}))

import { organizationsAPI } from '@/lib/api/organizations'

const mockGetOrganizations = organizationsAPI.getOrganizations as jest.Mock
const mockGetGroups = organizationsAPI.getGroups as jest.Mock

function makeData(overrides: Partial<WizardData> = {}): WizardData {
  return { ...INITIAL_WIZARD_DATA, ...overrides }
}

function renderStep(
  overrides: Partial<WizardData> = {},
  errors: Record<string, string> = {},
) {
  const onChange = jest.fn()
  const data = makeData(overrides)
  const utils = render(
    <StepProjectInfo data={data} onChange={onChange} errors={errors} />,
  )
  return { onChange, data, ...utils }
}

describe('StepProjectInfo', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockGetOrganizations.mockResolvedValue([])
    mockGetGroups.mockResolvedValue([])
    mockSyntheticSlot = null
    mockRubricSlot = null
  })

  describe('ProjectWizardSyntheticEntry slot', () => {
    it('renders nothing when no slot is registered (community edition)', () => {
      renderStep()
      expect(
        screen.queryByTestId('synthetic-slot-stub'),
      ).not.toBeInTheDocument()
    })

    it('renders the registered slot with the synthetic feature state', () => {
      mockSyntheticSlot = ({ checked }) => (
        <div data-testid="synthetic-slot-stub">{String(checked)}</div>
      )
      renderStep({
        features: { ...INITIAL_WIZARD_DATA.features, synthetic: true },
      })
      expect(screen.getByTestId('synthetic-slot-stub')).toHaveTextContent(
        'true',
      )
    })

    it('toggles features.synthetic via the slot onToggle', () => {
      mockSyntheticSlot = ({ onToggle }) => (
        <button data-testid="synthetic-slot-stub" onClick={onToggle}>
          toggle
        </button>
      )
      const { onChange, data } = renderStep()
      fireEvent.click(screen.getByTestId('synthetic-slot-stub'))
      expect(onChange).toHaveBeenCalledWith({
        features: { ...data.features, synthetic: true },
      })
    })
  })

  describe('ProjectWizardRubricEntry slot', () => {
    it('renders nothing when no slot is registered (community edition)', () => {
      renderStep()
      expect(screen.queryByTestId('rubric-slot-stub')).not.toBeInTheDocument()
    })

    it('renders the registered slot with the rubric feature state', () => {
      mockRubricSlot = ({ checked }) => (
        <div data-testid="rubric-slot-stub">{String(checked)}</div>
      )
      renderStep({
        features: { ...INITIAL_WIZARD_DATA.features, rubric: true },
      })
      expect(screen.getByTestId('rubric-slot-stub')).toHaveTextContent('true')
    })

    it('hands the slot the wizard state, so it can follow the project type', () => {
      mockRubricSlot = ({ data }) => (
        <div data-testid="rubric-slot-stub">{data?.projectKind}</div>
      )
      renderStep({ projectKind: 'exam' })
      expect(screen.getByTestId('rubric-slot-stub')).toHaveTextContent('exam')
    })

    it('toggles features.rubric via the slot onToggle', () => {
      mockRubricSlot = ({ onToggle }) => (
        <button data-testid="rubric-slot-stub" onClick={onToggle}>
          toggle
        </button>
      )
      const { onChange, data } = renderStep()
      fireEvent.click(screen.getByTestId('rubric-slot-stub'))
      expect(onChange).toHaveBeenCalledWith({
        features: { ...data.features, rubric: true },
      })
    })
  })

  describe('basic fields', () => {
    it('emits title changes', () => {
      const { onChange } = renderStep()
      fireEvent.change(screen.getByTestId('project-create-name-input'), {
        target: { value: 'My Project' },
      })
      expect(onChange).toHaveBeenCalledWith({ title: 'My Project' })
    })

    it('keeps the description collapsed until its header is clicked', () => {
      renderStep()
      const toggle = screen.getByTestId(
        'project-create-description-section-toggle',
      )
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(toggle).toHaveTextContent(
        'projects.creation.wizard.step1.description',
      )
      expect(toggle).toHaveTextContent(
        'projects.creation.wizard.step1.optional',
      )
      expect(
        screen.queryByTestId('project-create-description-textarea'),
      ).not.toBeInTheDocument()
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-expanded', 'true')
      expect(
        screen.getByTestId('project-create-description-textarea'),
      ).toBeInTheDocument()
    })

    it('shows a description restored from a draft', () => {
      renderStep({ description: 'From the draft' })
      expect(
        screen.getByTestId('project-create-description-textarea'),
      ).toHaveValue('From the draft')
    })

    it('opens the description once a draft restores it after mount', () => {
      const { rerender, onChange } = renderStep()
      expect(
        screen.queryByTestId('project-create-description-textarea'),
      ).not.toBeInTheDocument()
      rerender(
        <StepProjectInfo
          data={makeData({ description: 'From the draft' })}
          onChange={onChange}
          errors={{}}
        />,
      )
      expect(
        screen.getByTestId('project-create-description-textarea'),
      ).toHaveValue('From the draft')
    })

    it('keeps the description open while the user clears it and closed once the user closes it', () => {
      const { rerender, onChange } = renderStep({ description: 'Draft' })
      const toggle = screen.getByTestId(
        'project-create-description-section-toggle',
      )
      rerender(
        <StepProjectInfo
          data={makeData({ description: '' })}
          onChange={onChange}
          errors={{}}
        />,
      )
      expect(toggle).toHaveAttribute('aria-expanded', 'true')
      rerender(
        <StepProjectInfo
          data={makeData({ description: 'Typed again' })}
          onChange={onChange}
          errors={{}}
        />,
      )
      fireEvent.click(toggle)
      rerender(
        <StepProjectInfo
          data={makeData({ description: 'Typed again' })}
          onChange={onChange}
          errors={{}}
        />,
      )
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
    })

    it('emits description changes', () => {
      const { onChange } = renderStep()
      fireEvent.click(
        screen.getByTestId('project-create-description-section-toggle'),
      )
      fireEvent.change(
        screen.getByTestId('project-create-description-textarea'),
        { target: { value: 'A description' } },
      )
      expect(onChange).toHaveBeenCalledWith({ description: 'A description' })
    })

    it('renders the inline title error when present', () => {
      renderStep({}, { title: 'Project name is required' })
      expect(screen.getByText('Project name is required')).toBeInTheDocument()
    })
  })

  describe('feature checkboxes', () => {
    it('toggles a feature on when previously off', () => {
      const { onChange } = renderStep({
        features: {
          annotation: false,
          dataImport: false,
          llmGeneration: false,
          evaluation: false,
        },
      })
      const annotationRow = screen.getByTestId('wizard-feature-annotation')
      const checkbox = annotationRow.querySelector(
        'input[type="checkbox"]',
      ) as HTMLInputElement
      expect(checkbox).not.toBeChecked()
      fireEvent.click(checkbox)
      expect(onChange).toHaveBeenCalledWith({
        features: {
          annotation: true,
          dataImport: false,
          llmGeneration: false,
          evaluation: false,
        },
      })
    })

    it('toggles a feature off when previously on', () => {
      const { onChange } = renderStep({
        features: {
          annotation: false,
          dataImport: true,
          llmGeneration: false,
          evaluation: false,
        },
      })
      const row = screen.getByTestId('wizard-feature-dataImport')
      const checkbox = row.querySelector(
        'input[type="checkbox"]',
      ) as HTMLInputElement
      expect(checkbox).toBeChecked()
      fireEvent.click(checkbox)
      expect(onChange).toHaveBeenCalledWith({
        features: {
          annotation: false,
          dataImport: false,
          llmGeneration: false,
          evaluation: false,
        },
      })
    })
  })

  describe('annotation instructions switch', () => {
    it('is hidden while annotation is off', () => {
      renderStep()
      expect(
        screen.queryByTestId('wizard-feature-annotationInstructions'),
      ).not.toBeInTheDocument()
    })

    it('shows under annotation, off by default, and switches the step on', () => {
      const { onChange, data } = renderStep({
        features: { ...INITIAL_WIZARD_DATA.features, annotation: true },
      })
      const toggle = screen.getByTestId(
        'wizard-feature-annotationInstructions-toggle',
      )
      expect(toggle).not.toBeChecked()
      expect(
        screen.getByLabelText(
          'projects.creation.wizard.features.annotationInstructions',
        ),
      ).toBe(toggle)
      fireEvent.click(toggle)
      expect(onChange).toHaveBeenCalledWith({
        features: { ...data.features, annotationInstructions: true },
      })
    })
  })

  describe('visibility', () => {
    it('switches visibility to organization', () => {
      const { onChange } = renderStep({ visibility: 'private' })
      fireEvent.click(
        screen.getByTestId('wizard-visibility-organization-radio'),
      )
      expect(onChange).toHaveBeenCalledWith({ visibility: 'organization' })
    })

    it('switches visibility to public', () => {
      const { onChange } = renderStep({ visibility: 'private' })
      fireEvent.click(screen.getByTestId('wizard-visibility-public-radio'))
      expect(onChange).toHaveBeenCalledWith({ visibility: 'public' })
    })

    it('does not render org or public sections when private', () => {
      renderStep({ visibility: 'private' })
      expect(
        screen.queryByTestId('wizard-organization-section'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('wizard-public-role-section'),
      ).not.toBeInTheDocument()
      // Private visibility should not even call the orgs API
      expect(mockGetOrganizations).not.toHaveBeenCalled()
    })
  })

  describe('accessible names', () => {
    const s1 = 'projects.creation.wizard.step1.'

    it('names each visibility radio by its title and describes it by its hint', () => {
      renderStep({ visibility: 'private' })
      const group = screen.getByRole('radiogroup', {
        name: `${s1}visibilityLabel`,
      })
      expect(group).toHaveAccessibleDescription(`${s1}visibilityDescription`)
      const radio = screen.getByRole('radio', {
        name: `${s1}visibility.organization`,
      })
      expect(radio).toHaveAccessibleDescription(
        `${s1}visibility.organizationDescription`,
      )
      expect(radio).toHaveAttribute(
        'id',
        'wizard-visibility-organization-radio',
      )
    })

    it('selects a visibility option when its hint text is clicked', () => {
      const { onChange } = renderStep({ visibility: 'private' })
      fireEvent.click(
        screen.getByText(`${s1}visibility.organizationDescription`),
      )
      expect(onChange).toHaveBeenCalledWith({ visibility: 'organization' })
    })

    it('captions the feature list and the organization list as groups', async () => {
      mockGetOrganizations.mockResolvedValue([{ id: 'org-1', name: 'Org One' }])
      const { container } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })
      expect(
        screen.getByRole('group', {
          name: /projects\.creation\.wizard\.features\.title/,
        }),
      ).toBeInTheDocument()
      const orgs = await screen.findByRole('group', {
        name: /step1\.assignedOrganizations/,
      })
      expect(orgs).toHaveAccessibleDescription(`${s1}assignedOrganizationsHelp`)
      expect(screen.getByRole('checkbox', { name: 'Org One' })).toHaveAttribute(
        'id',
        'wizard-organization-org-1-checkbox',
      )
      // Every <label> on the step is bound to a field.
      for (const label of container.querySelectorAll('label')) {
        expect((label as HTMLLabelElement).control).toBeInstanceOf(HTMLElement)
      }
    })

    it('names the public role radios by their titles', () => {
      renderStep({ visibility: 'public' })
      expect(
        screen.getByRole('radiogroup', { name: `${s1}publicRoleLabel` }),
      ).toBeInTheDocument()
      expect(
        screen.getByRole('radio', { name: `${s1}publicRole.annotator` }),
      ).toHaveAccessibleDescription(`${s1}publicRole.annotatorDescription`)
    })
  })

  describe('organization visibility section', () => {
    it('loads organizations and lets the user toggle them', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One' },
        { id: 'org-2', name: 'Org Two' },
      ])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: [],
      })

      // The org list is loaded asynchronously
      await waitFor(() =>
        expect(
          screen.getByTestId('wizard-organization-list'),
        ).toBeInTheDocument(),
      )
      expect(screen.getByText('Org One')).toBeInTheDocument()
      expect(screen.getByText('Org Two')).toBeInTheDocument()

      fireEvent.click(screen.getByTestId('wizard-organization-org-2-checkbox'))
      expect(onChange).toHaveBeenCalledWith({ organizationIds: ['org-2'] })
    })

    it('removes an already-selected organization on toggle', async () => {
      mockGetOrganizations.mockResolvedValue([{ id: 'org-1', name: 'Org One' }])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })

      await waitFor(() =>
        expect(
          screen.getByTestId('wizard-organization-list'),
        ).toBeInTheDocument(),
      )
      const checkbox = screen.getByTestId(
        'wizard-organization-org-1-checkbox',
      ) as HTMLInputElement
      expect(checkbox).toBeChecked()
      fireEvent.click(checkbox)
      expect(onChange).toHaveBeenCalledWith({ organizationIds: [] })
    })

    it('shows the empty-state message when no organizations exist', async () => {
      mockGetOrganizations.mockResolvedValue([])
      renderStep({ visibility: 'organization' })

      await waitFor(() =>
        expect(
          screen.getByTestId('wizard-organization-section'),
        ).toBeInTheDocument(),
      )
      expect(
        screen.getByText(
          'projects.creation.wizard.step1.noOrganizationsAvailable',
        ),
      ).toBeInTheDocument()
      expect(
        screen.queryByTestId('wizard-organization-list'),
      ).not.toBeInTheDocument()
    })

    it('falls back to an empty list when the orgs request rejects', async () => {
      mockGetOrganizations.mockRejectedValue(new Error('boom'))
      renderStep({ visibility: 'organization' })

      await waitFor(() => expect(mockGetOrganizations).toHaveBeenCalled())
      // Empty-state message renders since orgs stayed []
      await waitFor(() =>
        expect(
          screen.getByText(
            'projects.creation.wizard.step1.noOrganizationsAvailable',
          ),
        ).toBeInTheDocument(),
      )
    })

    it('renders the organizationIds validation error', async () => {
      mockGetOrganizations.mockResolvedValue([])
      renderStep(
        { visibility: 'organization' },
        { organizationIds: 'Pick at least one organization' },
      )
      await waitFor(() =>
        expect(
          screen.getByText('Pick at least one organization'),
        ).toBeInTheDocument(),
      )
    })
  })

  describe('organization group scope', () => {
    const groupFixture = (overrides: Record<string, any> = {}) => ({
      id: 'grp-1',
      organization_id: 'org-1',
      name: 'Chair A',
      description: null,
      is_active: true,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: null,
      member_count: 2,
      is_member: true,
      // Creating in a group needs its Admin role.
      my_role: 'ORG_ADMIN',
      ...overrides,
    })

    it('renders the group sub-select for a checked org with groups and emits the selection', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'ORG_ADMIN' },
      ])
      mockGetGroups.mockResolvedValue([
        groupFixture(),
        groupFixture({ id: 'grp-2', name: 'Chair B', is_member: false }),
      ])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })

      const select = await screen.findByTestId(
        'wizard-organization-group-select-org-1',
      )
      expect(mockGetGroups).toHaveBeenCalledWith('org-1')
      // Org admins see every active group + the org-wide option.
      const optionValues = Array.from(
        (select as HTMLSelectElement).options,
      ).map((o) => o.value)
      expect(optionValues).toEqual(['__org__', 'grp-1', 'grp-2'])

      fireEvent.change(select, { target: { value: 'grp-2' } })
      expect(onChange).toHaveBeenCalledWith({
        organizationGroupIds: { 'org-1': 'grp-2' },
      })
    })

    it('preselects the sole administered group as the default (lands in the wizard payload state)', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'CONTRIBUTOR' },
      ])
      mockGetGroups.mockResolvedValue([
        groupFixture(),
        groupFixture({ id: 'grp-2', name: 'Chair B', is_member: false }),
      ])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })

      await waitFor(() =>
        expect(onChange).toHaveBeenCalledWith({
          organizationGroupIds: { 'org-1': 'grp-1' },
        }),
      )
    })

    it('does not preselect when the user belongs to several groups', async () => {
      // An org admin, who also has the org-wide option: nothing is pinned.
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'ORG_ADMIN' },
      ])
      mockGetGroups.mockResolvedValue([
        groupFixture(),
        groupFixture({ id: 'grp-2', name: 'Chair B' }),
      ])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })

      await screen.findByTestId('wizard-organization-group-select-org-1')
      expect(onChange).not.toHaveBeenCalledWith(
        expect.objectContaining({
          organizationGroupIds: expect.anything(),
        }),
      )
    })

    it('renders no group select for a checked org without groups', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'ORG_ADMIN' },
      ])
      mockGetGroups.mockResolvedValue([])
      renderStep({ visibility: 'organization', organizationIds: ['org-1'] })

      await waitFor(() => expect(mockGetGroups).toHaveBeenCalledWith('org-1'))
      expect(
        screen.queryByTestId('wizard-organization-group-select-org-1'),
      ).not.toBeInTheDocument()
    })

    it('hides other orgs groups from non-admin non-members', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'CONTRIBUTOR' },
      ])
      mockGetGroups.mockResolvedValue([
        groupFixture({ is_member: false }),
        groupFixture({ id: 'grp-2', name: 'Chair B', is_member: false }),
      ])
      renderStep({ visibility: 'organization', organizationIds: ['org-1'] })

      await waitFor(() => expect(mockGetGroups).toHaveBeenCalledWith('org-1'))
      // No visible groups -> no select at all (org-wide attachment).
      expect(
        screen.queryByTestId('wizard-organization-group-select-org-1'),
      ).not.toBeInTheDocument()
    })
  })

  describe('group roles (org annotator who is group admin)', () => {
    const groupFixture = (overrides: Record<string, any> = {}) => ({
      id: 'grp-1',
      organization_id: 'org-1',
      name: 'Chair A',
      description: null,
      is_active: true,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: null,
      member_count: 2,
      is_member: true,
      my_role: 'ANNOTATOR',
      ...overrides,
    })

    it('offers only the groups with the Admin group role and no org-wide option', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'ANNOTATOR' },
      ])
      mockGetGroups.mockResolvedValue([
        // Annotator in Chair A, Admin in Chair B, Contributor in Chair C.
        groupFixture(),
        groupFixture({ id: 'grp-2', name: 'Chair B', my_role: 'ORG_ADMIN' }),
        groupFixture({ id: 'grp-3', name: 'Chair C', my_role: 'CONTRIBUTOR' }),
        groupFixture({
          id: 'grp-4',
          name: 'Chair D',
          my_role: null,
          is_member: false,
        }),
      ])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })

      const select = (await screen.findByTestId(
        'wizard-organization-group-select-org-1',
      )) as HTMLSelectElement
      expect(Array.from(select.options).map((o) => o.value)).toEqual(['grp-2'])
      // No org-wide scope for an org annotator: the first eligible group is
      // pinned into the wizard state so the create request carries it.
      await waitFor(() =>
        expect(onChange).toHaveBeenCalledWith({
          organizationGroupIds: { 'org-1': 'grp-2' },
        }),
      )
      expect(
        screen.queryByTestId('wizard-organization-no-rights-org-1'),
      ).not.toBeInTheDocument()
    })

    it('says so when an org annotator has no group with create rights', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'ANNOTATOR' },
      ])
      mockGetGroups.mockResolvedValue([groupFixture()])
      const { onChange } = renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
      })

      expect(
        await screen.findByTestId('wizard-organization-no-rights-org-1'),
      ).toBeInTheDocument()
      expect(
        screen.queryByTestId('wizard-organization-group-select-org-1'),
      ).not.toBeInTheDocument()
      expect(onChange).not.toHaveBeenCalledWith(
        expect.objectContaining({ organizationGroupIds: expect.anything() }),
      )
    })

    it('gives an org contributor no org-wide option, only the groups they administer', async () => {
      mockGetOrganizations.mockResolvedValue([
        { id: 'org-1', name: 'Org One', role: 'CONTRIBUTOR' },
      ])
      mockGetGroups.mockResolvedValue([
        groupFixture(),
        groupFixture({ id: 'grp-2', name: 'Chair B', my_role: 'ORG_ADMIN' }),
      ])
      renderStep({
        visibility: 'organization',
        organizationIds: ['org-1'],
        organizationGroupIds: { 'org-1': null },
      })

      const select = (await screen.findByTestId(
        'wizard-organization-group-select-org-1',
      )) as HTMLSelectElement
      expect(Array.from(select.options).map((o) => o.value)).toEqual(['grp-2'])
    })
  })

  describe('public visibility section', () => {
    it('renders the public role options and switches role after confirmation', async () => {
      const { onChange } = renderStep({
        visibility: 'public',
        publicRole: 'ANNOTATOR',
      })
      expect(
        screen.getByTestId('wizard-public-role-section'),
      ).toBeInTheDocument()
      fireEvent.click(
        screen.getByTestId('wizard-public-role-contributor-radio'),
      )
      // The public CONTRIBUTOR role needs an explicit confirmation first.
      expect(onChange).not.toHaveBeenCalledWith({ publicRole: 'CONTRIBUTOR' })
      fireEvent.click(
        await screen.findByTestId('confirm-dialog-confirm-button'),
      )
      expect(onChange).toHaveBeenCalledWith({ publicRole: 'CONTRIBUTOR' })
    })

    it('keeps the annotator role when the confirmation is cancelled', async () => {
      const { onChange } = renderStep({
        visibility: 'public',
        publicRole: 'ANNOTATOR',
      })
      fireEvent.click(
        screen.getByTestId('wizard-public-role-contributor-radio'),
      )
      fireEvent.click(await screen.findByTestId('confirm-dialog-cancel-button'))
      expect(onChange).not.toHaveBeenCalledWith({ publicRole: 'CONTRIBUTOR' })
    })

    it('reflects the currently selected role', () => {
      renderStep({ visibility: 'public', publicRole: 'CONTRIBUTOR' })
      const contributorRadio = screen.getByTestId(
        'wizard-public-role-contributor-radio',
      ) as HTMLInputElement
      const annotatorRadio = screen.getByTestId(
        'wizard-public-role-annotator-radio',
      ) as HTMLInputElement
      expect(contributorRadio).toBeChecked()
      expect(annotatorRadio).not.toBeChecked()
    })
  })
})
