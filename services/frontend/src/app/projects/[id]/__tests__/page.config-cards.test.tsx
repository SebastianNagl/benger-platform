/**
 * Behavioral coverage for the Project Detail page's Generation and
 * Evaluation ConfigCards plus the Annotation card auto-save lifecycle.
 *
 * The cards are ALWAYS editable for users with edit permission: any change
 * marks its card dirty and schedules a debounced flush (AUTOSAVE_DEBOUNCE_MS
 * = 2000ms) through the card's save handler. There is no Bearbeiten /
 * Speichern / Abbrechen lifecycle anymore. Tests drive the page's own
 * orchestration handlers:
 *  - handleModelToggle / computeModeBasedPrefill (recommended/minimum/custom)
 *  - saveGenerationCard → handleSaveModels + handleSaveGenDefaults payloads,
 *    triggered by the debounce timer
 *  - generation/evaluation "start" footer CTAs opening the page-level modals
 *  - the immediate-evaluation buffer and the evaluation-settings extension
 *    slot → saveEvaluationCard payloads (the slot hands back a changed
 *    config list; the platform owns the save sequencing, the extension owns
 *    what the rows mean)
 *  - the annotation card auto-save wiring through LabelConfigEditor's
 *    onConfigChange + imperative ref save
 *  - instructions + conditional-instructions editing
 *
 * ConfigCard / SubSection are reduced to pass-through wrappers that expose
 * the dirty/saving status flags, so the always-collapsed real shells don't
 * hide the inner content we need to interact with. modelConstraints is REAL —
 * the prefill math is the behavior under test.
 *
 * Timer strategy: tests that need the debounced flush switch to fake timers
 * AFTER initial render/hydration (so findBy queries run on real timers),
 * then advance past the debounce inside act. Assertions after the flush are
 * direct (no waitFor) — the async save chain is drained by the act passes.
 *
 * @jest-environment jsdom
 */

import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useModels } from '@/hooks/useModels'
import { apiClient } from '@/lib/api/client'
import {
  _resetActiveExtensionsForTests,
  setActiveExtensions,
} from '@/lib/extensions/active'
import { useUIStore } from '@/stores'
import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { useRouter } from 'next/navigation'

const mockPush = jest.fn()
jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
  useParams: jest.fn(() => ({ id: 'proj-1' })),
  useSearchParams: jest.fn(() => new URLSearchParams()),
  usePathname: jest.fn(() => '/projects/proj-1'),
}))

jest.mock('@/contexts/AuthContext')
jest.mock('@/contexts/I18nContext')
jest.mock('@/hooks/useModels')
jest.mock('@/stores')
jest.mock('@/stores/projectStore')

const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))

jest.mock('@/lib/api/client', () => ({
  apiClient: {
    get: jest.fn(),
    put: jest.fn(),
    post: jest.fn(),
    evaluations: {
      getAvailableEvaluationFields: jest.fn(),
    },
  },
}))

// ConfigCard reduced to a wrapper that surfaces the dirty/saving status the
// page computes for each card (the real card renders a role="status" chip).
jest.mock('@/components/projects/ConfigCard', () => ({
  ConfigCard: ({ title, children, dirty, saving }: any) => (
    <section data-testid={`config-card-${title}`}>
      <h2>{title}</h2>
      {dirty && <span data-testid={`card-dirty-${title}`} />}
      {saving && <span data-testid={`card-saving-${title}`} />}
      {children}
    </section>
  ),
}))
jest.mock('@/components/projects/SubSection', () => ({
  SubSection: ({ title, children, badge }: any) => (
    <div data-testid={`subsection-${title}`}>
      <h3>{title}</h3>
      {badge != null && <span data-testid={`badge-${title}`}>{badge}</span>}
      {children}
    </div>
  ),
}))

jest.mock('@/components/shared/Breadcrumb', () => ({
  Breadcrumb: ({ items }: any) => (
    <nav>
      {items.map((it: any, i: number) => (
        <span key={i}>{it.label}</span>
      ))}
    </nav>
  ),
}))
jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, href, ...props }: any) =>
    href ? (
      <a href={href} {...props}>
        {children}
      </a>
    ) : (
      <button onClick={onClick} disabled={disabled} {...props}>
        {children}
      </button>
    ),
}))
jest.mock('@/components/shared/Card', () => ({
  Card: ({ children }: any) => <div>{children}</div>,
}))
jest.mock('@/components/shared/Input', () => ({
  Input: (props: any) => <input {...props} />,
}))
jest.mock('@/components/shared/Textarea', () => ({
  Textarea: (props: any) => <textarea {...props} />,
}))
jest.mock('@/components/shared/Label', () => ({
  Label: ({ children, ...props }: any) => <label {...props}>{children}</label>,
}))
jest.mock('@/components/shared/Tooltip', () => ({
  Tooltip: ({ children }: any) => <>{children}</>,
}))

// LabelConfigEditor: controlled by the page (value / onValueChange /
// onBlur); the real validator decides whether the annotation card may save
// the text.
jest.mock('@/components/projects/LabelConfigEditor', () => {
  const actual = jest.requireActual('@/components/projects/LabelConfigEditor')
  const LabelConfigEditor = (props: any) => (
    <div data-testid="label-config-editor">
      <textarea
        data-testid="label-config-text"
        value={props.value}
        onChange={(e) => props.onValueChange?.(e.target.value)}
        onBlur={() => props.onBlur?.()}
      />
    </div>
  )
  return { LabelConfigEditor, labelConfigError: actual.labelConfigError }
})
// Extension slots: everything is unregistered (community build) except the
// exam-level Notenschlüssel, which a toggle arms per test so both the
// "extended build mounts it" and the "community build renders nothing extra"
// halves of the contract are pinned. `mock` prefix = hoist-safe.
let mockGradeScaleSlotRegistered = false
// The extended slot is registered but renders nothing (e.g. every method of
// the exam grades on its own scale).
let mockGradeScaleSlotRendersNothing = false
// Grading section slot: its own section after the methods; the stub shows
// the props it got and can be told to render nothing.
let mockGradingSlotRegistered = false
let mockGradingSlotRendersNothing = false
jest.mock('@/lib/extensions/slots', () => ({
  useSlot: (name: string) => {
    if (name === 'project-evaluation-grading-section') {
      if (!mockGradingSlotRegistered) return null
      if (mockGradingSlotRendersNothing) {
        const EmptyGradingStub = () => null
        EmptyGradingStub.displayName = 'EmptyGradingStub'
        return EmptyGradingStub
      }
      const GradingStub = ({ project, projectId, onRefresh }: any) => (
        <div
          data-testid="grading-section-slot"
          data-project-id={projectId}
          data-project-title={project?.title}
        >
          <button data-testid="grading-section-refresh" onClick={onRefresh}>
            refresh
          </button>
        </div>
      )
      GradingStub.displayName = 'GradingStub'
      return GradingStub
    }
    if (name !== 'project-evaluation-grade-scale') return null
    if (!mockGradeScaleSlotRegistered) return null
    if (mockGradeScaleSlotRendersNothing) {
      const EmptyGradeScaleStub = () => null
      EmptyGradeScaleStub.displayName = 'EmptyGradeScaleStub'
      return EmptyGradeScaleStub
    }
    const GradeScaleStub = ({ projectId, evaluationConfig }: any) => (
      <div
        data-testid="grade-scale-slot"
        data-project-id={projectId}
        data-grade-scale={JSON.stringify(
          (evaluationConfig ?? {}).grade_scale ?? null,
        )}
      />
    )
    GradeScaleStub.displayName = 'GradeScaleStub'
    return GradeScaleStub
  },
  getSlot: () => null,
  hasSlot: () => false,
  registerSlot: jest.fn(),
}))

jest.mock('@/components/projects/PromptStructuresManager', () => ({
  PromptStructuresManager: () => (
    <div data-testid="prompt-structures-manager" />
  ),
}))
jest.mock('@/components/projects/ProjectPermissionsPanel', () => ({
  ProjectPermissionsPanel: () => <div data-testid="permissions-panel" />,
}))
// data-count mirrors the config list length; the add button drives
// onEvaluationsChange like the real builder's add-metric flow does, so tests
// can assert the page's change→debounced-save orchestration (issue #289).
jest.mock('@/components/evaluation/EvaluationBuilder', () => ({
  EvaluationBuilder: (props: any) => (
    <div
      data-testid="evaluation-builder"
      data-defaults-mode={props.defaultsMode}
      data-count={props.evaluations?.length ?? 0}
    >
      <button
        data-testid="eval-builder-add"
        onClick={() =>
          props.onEvaluationsChange([
            ...(props.evaluations || []),
            {
              id: `new-${(props.evaluations || []).length + 1}`,
              metric: 'bleu',
              enabled: true,
            },
          ])
        }
      >
        add
      </button>
    </div>
  ),
}))
jest.mock('@/components/generation/GenerationControlModal', () => ({
  GenerationControlModal: ({ isOpen, models }: any) =>
    isOpen ? (
      <div
        data-testid="generation-control-modal"
        data-models={JSON.stringify(models)}
      />
    ) : null,
}))
jest.mock('@/components/evaluation/EvaluationControlModal', () => ({
  EvaluationControlModal: ({ isOpen, evaluationConfigs }: any) =>
    isOpen ? (
      <div
        data-testid="evaluation-control-modal"
        data-count={evaluationConfigs?.length ?? 0}
      />
    ) : null,
}))
jest.mock('@/components/reports/PublicationToggle', () => ({
  PublicationToggle: () => <div data-testid="publication-toggle" />,
}))
jest.mock('date-fns', () => ({ formatDistanceToNow: () => '2 days ago' }))

const recommendedModel = {
  id: 'claude-x',
  name: 'Claude X',
  provider: 'Anthropic',
  description: 'A reasoning model',
  parameter_constraints: {
    temperature: { supported: true, min: 0, max: 1, default: 0.5 },
    max_tokens: { default: 8000 },
  },
  recommended_parameters: {
    generation: { temperature: 0.3, max_tokens: 4096 },
    evaluation: { temperature: 0.0 },
    default: {},
  },
}

const baseProject = {
  id: 'proj-1',
  title: 'Legal Benchmark',
  description: 'desc',
  created_by: 'user-1',
  created_by_name: 'Alice',
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-02T00:00:00Z',
  task_count: 10,
  annotation_count: 4,
  generation_count: 0,
  evaluation_count: 0,
  progress_percentage: 50,
  label_config: '<View/>',
  instructions: '',
  show_instruction: true,
  show_skip_button: true,
  show_submit_button: true,
  require_comment_on_skip: false,
  require_confirm_before_submit: false,
  maximum_annotations: 1,
  min_annotations_per_task: 1,
  assignment_mode: 'open',
  organizations: [{ id: 'org-1', name: 'TUM' }],
  generation_config: {},
  llm_model_ids: [],
  evaluation_config: {},
  enable_annotation: true,
  enable_generation: true,
  enable_evaluation: true,
  is_public: false,
  is_private: false,
  public_role: null,
}

const superadmin = {
  id: 'user-1',
  username: 'admin',
  email: 'a@b.c',
  role: 'admin',
  is_superadmin: true,
}

function setStore(overrides: Record<string, any> = {}) {
  const store = {
    currentProject: baseProject,
    loading: false,
    fetchProject: jest.fn(),
    updateProject: jest.fn().mockResolvedValue({}),
    deleteProject: jest.fn().mockResolvedValue({}),
    ...overrides,
  }
  ;(useProjectStore as jest.Mock).mockReturnValue(store)
  return store
}

function setModels(models: any[]) {
  ;(useModels as jest.Mock).mockReturnValue({
    models,
    loading: false,
    error: null,
    refetch: jest.fn(),
    hasApiKeys: true,
    apiKeyStatus: {},
  })
}

let ProjectDetailPage: any
beforeAll(async () => {
  ProjectDetailPage = (await import('../page')).default
})

const params = () => Promise.resolve({ id: 'proj-1' })

// A high-impact change (risk registry) waits for the confirmation dialog;
// confirm it like the user would.
const confirmRiskDialog = async () => {
  const button = await screen.findByTestId('confirm-dialog-confirm-button')
  await act(async () => {
    fireEvent.click(button)
  })
}

// Every saved batch shows exactly one toast: the shared "saved" toast with
// its undo action. Save legs never toast success themselves.
const savedToasts = () =>
  mockAddToast.mock.calls.filter(([, type]) => type === 'success')
const expectOneSavedToast = () => {
  expect(savedToasts()).toHaveLength(1)
  expect(savedToasts()[0][0]).toBe('shared.autoSave.saved')
  expect(savedToasts()[0][3]).toEqual({
    action: expect.objectContaining({ label: 'shared.autoSave.undo' }),
  })
}

// Advance past AUTOSAVE_DEBOUNCE_MS (2000ms) so the pending card flush
// fires, then drain the async save chain. Requires jest.useFakeTimers()
// to be active (tests enable it AFTER render/hydration).
const flushAutosave = async () => {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(2100)
  })
  // One more turn so state updates from the tail of the save chain land.
  await act(async () => {})
}

beforeEach(() => {
  jest.clearAllMocks()
  mockGradeScaleSlotRegistered = false
  mockGradeScaleSlotRendersNothing = false
  ;(useRouter as jest.Mock).mockReturnValue({ push: mockPush })
  ;(useAuth as jest.Mock).mockReturnValue({
    user: superadmin,
    currentOrganization: null,
  })
  ;(useI18n as jest.Mock).mockReturnValue({
    // Bare key, or key plus the interpolation map ({count}, {error},
    // {selected,total}) so assertions can see the vars.
    t: (key: string, vars?: any) =>
      vars && typeof vars === 'object' ? `${key}:${JSON.stringify(vars)}` : key,
  })
  ;(useUIStore as jest.Mock).mockReturnValue({
    isSidebarHidden: false,
    isHydrated: true,
  })
  setModels([])
  setStore()
  ;(apiClient.get as jest.Mock).mockResolvedValue({
    task: { id: 't' },
    remaining: 5,
  })
  ;(apiClient.put as jest.Mock).mockResolvedValue({})
  ;(
    apiClient.evaluations.getAvailableEvaluationFields as jest.Mock
  ).mockResolvedValue({
    model_response_fields: [],
    human_annotation_fields: [],
    reference_fields: [],
    all_fields: [],
  })
  global.fetch = jest
    .fn()
    .mockResolvedValue({ ok: false, status: 404, json: jest.fn() }) as any
})

afterEach(() => {
  // Drop any pending fake debounce timers before the next test.
  jest.useRealTimers()
})

// ── Generation card: model selection ──────────────────────────────────────
describe('Generation card — model selection', () => {
  it('expands Modellauswahl, lists models with provider badges + selected count', async () => {
    setModels([recommendedModel])
    setStore({
      currentProject: {
        ...baseProject,
        generation_config: { selected_configuration: { models: ['claude-x'] } },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    // Collapsed badge shows the selected/total count interpolation.
    expect(
      screen.getByText(
        'project.modelSelection.selectedCount:{"selected":1,"total":1}',
      ),
    ).toBeInTheDocument()

    // Expand the model list.
    fireEvent.click(screen.getByText('project.modelSelection.title'))
    expect(screen.getByText('Claude X')).toBeInTheDocument()
    expect(screen.getByText('Anthropic')).toBeInTheDocument()
    // The model is preselected → its checkbox is checked.
    expect(screen.getByLabelText('Claude X')).toBeChecked()
  })

  it('toggling a model marks the card dirty, prefills recommended params, and auto-saves after the debounce', async () => {
    setModels([recommendedModel])
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    fireEvent.click(screen.getByText('project.modelSelection.title'))
    const checkbox = screen.getByLabelText('Claude X')
    expect(checkbox).not.toBeChecked()

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(checkbox)
    })
    // The change marks the card dirty (auto-save pending) — no manual Save.
    expect(
      screen.getByTestId('card-dirty-project.generationConfiguration.title'),
    ).toBeInTheDocument()
    expect(checkbox).toBeChecked()

    // Recommended mode (default) pre-filled the per-model temperature input
    // from recommended_parameters.generation.temperature (0.3).
    expect(screen.getByDisplayValue('0.3')).toBeInTheDocument()
    // And the recommended max_tokens (4096).
    expect(screen.getByDisplayValue('4096')).toBeInTheDocument()

    // Nothing persists before the debounce elapses.
    expect(store.updateProject).not.toHaveBeenCalled()

    // The debounced flush persists the selection + configs via updateProject.
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({
        generation_config: expect.objectContaining({
          selected_configuration: expect.objectContaining({
            models: ['claude-x'],
            model_configs: expect.objectContaining({
              'claude-x': expect.objectContaining({
                temperature: 0.3,
                max_tokens: 4096,
              }),
            }),
          }),
        }),
      }),
    )
    expectOneSavedToast()
    // Successful flush clears the dirty flag.
    expect(
      screen.queryByTestId('card-dirty-project.generationConfiguration.title'),
    ).not.toBeInTheDocument()
  })

  it('a per-model setting is saved like any other change (it used to be dropped)', async () => {
    setModels([recommendedModel])
    const store = setStore({
      currentProject: {
        ...baseProject,
        generation_config: {
          selected_configuration: {
            models: ['claude-x'],
            model_configs: { 'claude-x': { temperature: 0.3 } },
          },
        },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )
    fireEvent.click(screen.getByText('project.modelSelection.title'))
    const temperature = await screen.findByDisplayValue('0.3')

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.change(temperature, { target: { value: '0.5' } })
    })
    expect(
      screen.getByTestId('card-dirty-project.generationConfiguration.title'),
    ).toBeInTheDocument()
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({
        generation_config: expect.objectContaining({
          selected_configuration: expect.objectContaining({
            model_configs: expect.objectContaining({
              'claude-x': expect.objectContaining({ temperature: 0.5 }),
            }),
          }),
        }),
      }),
    )
  })

  it('minimum mode prefills the constraint minimum temperature on toggle', async () => {
    setModels([recommendedModel])
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    jest.useFakeTimers()
    // Switch the GENERATION defaults mode to "minimum" (scope the radio to
    // the gen-defaults subsection; the eval card has a same-valued radio).
    const genDefaults = screen.getByTestId(
      'subsection-project.generationDefaults.title',
    )
    const minRadio = within(genDefaults).getByDisplayValue('minimum')
    await act(async () => {
      fireEvent.click(minRadio)
    })

    fireEvent.click(screen.getByText('project.modelSelection.title'))
    await act(async () => {
      fireEvent.click(screen.getByLabelText('Claude X'))
    })

    // Flush the debounce and assert the persisted per-model temperature is
    // the constraint minimum (0), NOT the recommended 0.3 — proves minimum
    // mode took effect.
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({
        generation_config: expect.objectContaining({
          selected_configuration: expect.objectContaining({
            model_configs: expect.objectContaining({
              'claude-x': expect.objectContaining({ temperature: 0 }),
            }),
          }),
        }),
      }),
    )
  })

  it('deselecting a model removes it and the auto-save persists the empty list', async () => {
    setModels([recommendedModel])
    const store = setStore({
      currentProject: {
        ...baseProject,
        generation_config: { selected_configuration: { models: ['claude-x'] } },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )
    fireEvent.click(screen.getByText('project.modelSelection.title'))

    const checkbox = screen.getByLabelText('Claude X')
    expect(checkbox).toBeChecked()
    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(checkbox)
    })
    expect(checkbox).not.toBeChecked()

    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({
        generation_config: expect.objectContaining({
          selected_configuration: expect.objectContaining({ models: [] }),
        }),
      }),
    )
  })

  it('shows the models loading state', async () => {
    ;(useModels as jest.Mock).mockReturnValue({
      models: null,
      loading: true,
      error: null,
      refetch: jest.fn(),
      hasApiKeys: false,
      apiKeyStatus: {},
    })
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )
    fireEvent.click(screen.getByText('project.modelSelection.title'))
    expect(
      screen.getByText('project.modelSelection.loadingModels'),
    ).toBeInTheDocument()
  })

  it('shows the NO_API_KEYS error with a configure-keys CTA that routes to /profile', async () => {
    ;(useModels as jest.Mock).mockReturnValue({
      models: null,
      loading: false,
      error: { type: 'NO_API_KEYS', message: 'no keys' },
      refetch: jest.fn(),
      hasApiKeys: false,
      apiKeyStatus: {},
    })
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )
    fireEvent.click(screen.getByText('project.modelSelection.title'))
    expect(
      screen.getByText('project.modelSelection.noApiKeys'),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByText('project.modelSelection.configureApiKeys'))
    expect(mockPush).toHaveBeenCalledWith('/profile')
  })
})

// ── Generation card: defaults + start CTA ─────────────────────────────────
describe('Generation card — defaults and start CTA', () => {
  it('custom mode enables the temperature input and auto-saves the typed default', async () => {
    setModels([recommendedModel])
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    // Default mode is "recommended" → temperature input disabled.
    const genDefaults = screen.getByTestId(
      'subsection-project.generationDefaults.title',
    )
    const tempInput = within(genDefaults).getByDisplayValue('0')
    expect(tempInput).toBeDisabled()

    jest.useFakeTimers()
    // Switch to custom (scope the radio to the gen-defaults subsection),
    // then type a value. Both changes mark the card dirty.
    await act(async () => {
      fireEvent.click(within(genDefaults).getByDisplayValue('custom'))
    })
    const tempInputNow = within(genDefaults).getByDisplayValue('0')
    expect(tempInputNow).not.toBeDisabled()
    await act(async () => {
      fireEvent.change(tempInputNow, { target: { value: '0.9' } })
    })
    expect(
      screen.getByTestId('card-dirty-project.generationConfiguration.title'),
    ).toBeInTheDocument()

    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({
        generation_config: expect.objectContaining({
          defaults_mode: 'custom',
          selected_configuration: expect.objectContaining({
            parameters: expect.objectContaining({ temperature: 0.9 }),
          }),
        }),
      }),
    )
    expectOneSavedToast()
  })

  it('editing runs-per-task marks the card dirty and persists runs_per_task', async () => {
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    jest.useFakeTimers()
    const runsSub = screen.getByTestId('generation-runs-group')
    const runsInput = within(runsSub).getByDisplayValue('1')
    await act(async () => {
      fireEvent.change(runsInput, { target: { value: '5' } })
    })
    expect(
      screen.getByTestId('card-dirty-project.generationConfiguration.title'),
    ).toBeInTheDocument()

    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({
        generation_config: expect.objectContaining({ runs_per_task: 5 }),
      }),
    )
  })

  // Regression: an undo back to the earlier unset runs-per-task showed 1
  // but kept the stored value, because the PATCH left the key out. The API
  // deep merge deletes a key sent as null (utils/json_merge.py), so the
  // undo must send null for it.
  it.each([
    ['generation', 'generation-runs-group', 'generation_config'],
    ['evaluation', 'evaluation-runs-group', 'evaluation_config'],
  ])(
    '%s: undoing runs-per-task back to unset clears the stored value',
    async (_card, groupId, configKey) => {
      const store = setStore()
      render(<ProjectDetailPage params={params()} />)
      await screen.findByTestId(
        'config-card-project.generationConfiguration.title',
      )

      jest.useFakeTimers()
      const runsInput = within(screen.getByTestId(groupId)).getByDisplayValue(
        '1',
      )
      await act(async () => {
        fireEvent.change(runsInput, { target: { value: '4' } })
      })
      await flushAutosave()
      expect(store.updateProject).toHaveBeenLastCalledWith(
        'proj-1',
        expect.objectContaining({
          [configKey]: expect.objectContaining({ runs_per_task: 4 }),
        }),
      )

      const undo = savedToasts()[0][3].action.onClick
      store.updateProject.mockClear()
      await act(async () => {
        undo()
      })
      await flushAutosave()
      expect(store.updateProject).toHaveBeenCalledWith(
        'proj-1',
        expect.objectContaining({
          [configKey]: expect.objectContaining({ runs_per_task: null }),
        }),
      )
      expect(
        within(screen.getByTestId(groupId)).getByDisplayValue('1'),
      ).toBeInTheDocument()
    },
  )

  it('the "Generierung starten" footer CTA opens the generation control modal', async () => {
    setStore({
      currentProject: {
        ...baseProject,
        generation_config: { selected_configuration: { models: ['claude-x'] } },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    expect(
      screen.queryByTestId('generation-control-modal'),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('project.generation.runCta'))
    const modal = await screen.findByTestId('generation-control-modal')
    // Modal receives the project's configured models.
    expect(modal).toHaveAttribute('data-models', JSON.stringify(['claude-x']))
  })
})

// A project graded in the Korrektur, with the Extended overlay active: the
// release choice of the human grades applies.
function withHumanKorrektur(
  configs: any[] = [
    { id: 'k1', metric: 'korrektur_falloesung', enabled: true },
  ],
) {
  setActiveExtensions(['extended'])
  ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
    if (url.includes('/evaluation-config')) {
      return Promise.resolve({ evaluation_configs: configs })
    }
    return Promise.resolve({ task: { id: 't' }, remaining: 5 })
  })
}

// ── Evaluation card ───────────────────────────────────────────────────────
describe('Evaluation card', () => {
  afterEach(() => _resetActiveExtensionsForTests())

  it('shows the Korrektur release choice for a human Korrektur method', async () => {
    withHumanKorrektur()
    render(<ProjectDetailPage params={params()} />)
    expect(
      await screen.findByTestId('evaluation-release-human'),
    ).toBeInTheDocument()
  })

  it.each([
    [
      'without the Extended overlay',
      () => {
        withHumanKorrektur()
        _resetActiveExtensionsForTests()
      },
    ],
    [
      'without an enabled human Korrektur method',
      () =>
        withHumanKorrektur([
          { id: 'e1', metric: 'llm_judge_feedback', enabled: true },
          { id: 'k1', metric: 'korrektur_falloesung', enabled: false },
        ]),
    ],
    [
      'when the only human methods are Classic comments and peer review',
      () =>
        withHumanKorrektur([
          { id: 'c1', metric: 'korrektur_classic', enabled: true },
          { id: 'p1', metric: 'korrektur_peer', enabled: true },
        ]),
    ],
  ])('hides the Korrektur release choice %s', async (_case, arrange) => {
    arrange()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).not.toHaveAttribute(
        'data-count',
        '0',
      )
    })
    expect(
      screen.queryByTestId('evaluation-release-human'),
    ).not.toBeInTheDocument()
    expect(
      screen.getByTestId('evaluation-release-automatic'),
    ).toBeInTheDocument()
  })

  it('flipping immediate-eval asks first, then saves only that setting', async () => {
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
      if (url.includes('/evaluation-config')) {
        return Promise.resolve({
          evaluation_configs: [
            {
              id: 'e1',
              metric: 'some_metric',
              enabled: true,
              metric_parameters: {},
            },
          ],
        })
      }
      return Promise.resolve({ task: { id: 't' }, remaining: 5 })
    })
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })

    // Flip immediate-eval on — no edit mode, the checkbox is live.
    jest.useFakeTimers()
    const evalSettings = screen.getByTestId(
      'subsection-project.evaluationSettings.title',
    )
    const checkboxes = within(evalSettings).getAllByRole('checkbox')
    // Only the platform's own switch: no extension rows without a slot.
    expect(checkboxes).toHaveLength(1)
    expect(checkboxes[0]).not.toBeDisabled()
    await act(async () => {
      fireEvent.click(checkboxes[0]) // immediate_evaluation_enabled
    })
    // Switching it on is high-impact: nothing changes before confirming.
    expect(checkboxes[0]).not.toBeChecked()
    await confirmRiskDialog()
    expect(checkboxes[0]).toBeChecked()
    // The change marks the card dirty (auto-save pending).
    expect(
      screen.getByTestId('card-dirty-project.evaluation.title'),
    ).toBeInTheDocument()

    await flushAutosave()
    // Only the changed setting is saved: no defaults PATCH, no configs PUT.
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      immediate_evaluation_enabled: true,
    })
    expect(apiClient.put).not.toHaveBeenCalled()
    expectOneSavedToast()
  })

  it('shows the effective release mode and saves the chosen one', async () => {
    const store = setStore({
      currentProject: {
        ...baseProject,
        grading_release_mode: null,
        effective_grading_release_mode: 'review',
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')

    jest.useFakeTimers()
    const release = screen.getByTestId('evaluation-release-group')
    const review = within(release).getByRole('radio', {
      name: /project\.gradingRelease\.review\b/,
    })
    const immediate = within(release).getByRole('radio', {
      name: /project\.gradingRelease\.immediate\b/,
    })
    // Nothing stored: the mode the configs imply is the one shown.
    expect(review).toBeChecked()
    expect(immediate).not.toBeChecked()

    await act(async () => {
      fireEvent.click(immediate)
    })
    expect(immediate).toBeChecked()
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      grading_release_mode: 'immediate',
    })
    expectOneSavedToast()
  })

  it('saves the release mode of the Korrektur grades on its own', async () => {
    withHumanKorrektur()
    const store = setStore({
      currentProject: {
        ...baseProject,
        grading_release_mode: 'review',
        effective_grading_release_mode: 'review',
        human_grade_release_mode: null,
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')

    const human = await screen.findByTestId('evaluation-release-human')
    jest.useFakeTimers()
    const review = within(human).getByRole('radio', {
      name: /project\.humanGradeRelease\.review\b/,
    })
    const immediate = within(human).getByRole('radio', {
      name: /project\.humanGradeRelease\.immediate\b/,
    })
    // Nothing stored: the Korrektur grades are released at once.
    expect(immediate).toBeChecked()

    await act(async () => {
      fireEvent.click(review)
    })
    expect(review).toBeChecked()
    // The automatic choice is untouched.
    expect(
      within(screen.getByTestId('evaluation-release-automatic')).getByRole(
        'radio',
        { name: /project\.gradingRelease\.review\b/ },
      ),
    ).toBeChecked()
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      human_grade_release_mode: 'review',
    })
    expectOneSavedToast()

    // And back to immediate: an explicit value, not a reset.
    await act(async () => {
      fireEvent.click(immediate)
    })
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledTimes(2)
    expect(store.updateProject).toHaveBeenLastCalledWith('proj-1', {
      human_grade_release_mode: 'immediate',
    })
  })

  it('saves both release modes in one PATCH when both changed', async () => {
    withHumanKorrektur()
    const store = setStore({
      currentProject: {
        ...baseProject,
        grading_release_mode: 'immediate',
        effective_grading_release_mode: 'immediate',
        human_grade_release_mode: 'immediate',
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('evaluation-release-human')

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(
        screen.getByRole('radio', {
          name: /project\.gradingRelease\.review\b/,
        }),
      )
      fireEvent.click(
        screen.getByRole('radio', {
          name: /project\.humanGradeRelease\.review\b/,
        }),
      )
    })
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      grading_release_mode: 'review',
      human_grade_release_mode: 'review',
    })
  })

  it('warns once when a save reports configs that will grade nothing', async () => {
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
      if (url.includes('/evaluation-config')) {
        return Promise.resolve({
          evaluation_configs: [
            {
              id: 'e1',
              metric: 'some_metric',
              enabled: true,
              metric_parameters: {},
            },
          ],
        })
      }
      return Promise.resolve({ task: { id: 't' }, remaining: 5 })
    })
    ;(apiClient.put as jest.Mock).mockResolvedValue({
      warnings: [
        {
          config_id: 'cfg1',
          metric: 'llm_judge_rubric',
          code: 'no_matching_subjects',
          message:
            "evaluation 'Bewertungsbogen' (llm_judge_rubric) grades model generations ('__all_model__'), but this project has none.",
        },
      ],
    })
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })

    const configPuts = () =>
      (apiClient.put as jest.Mock).mock.calls.filter(([url]) =>
        String(url).includes('/evaluation-config'),
      )
    const warningToasts = () =>
      mockAddToast.mock.calls.filter(([message]) =>
        String(message).startsWith(
          'toasts.project.evaluationConfigsSavedWithWarnings',
        ),
      )

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(screen.getByTestId('eval-builder-add'))
    })
    await flushAutosave()
    expect(configPuts()).toHaveLength(1)
    expect(warningToasts()).toHaveLength(1)
    expect(warningToasts()[0][0]).toContain('grades model generations')
    expect(warningToasts()[0][1]).toBe('warning')

    // The card saves the configs again with the same warnings: no second
    // toast.
    await act(async () => {
      fireEvent.click(screen.getByTestId('eval-builder-add'))
    })
    await flushAutosave()
    expect(configPuts()).toHaveLength(2)
    expect(warningToasts()).toHaveLength(1)
  })

  it('community build: the evaluation-settings slot renders nothing', async () => {
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
      if (url.includes('/evaluation-config')) {
        return Promise.resolve({
          evaluation_configs: [{ id: 'e2', metric: 'bleu', enabled: true }],
        })
      }
      return Promise.resolve({ task: { id: 't' }, remaining: 5 })
    })
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })
    const evalSettings = screen.getByTestId(
      'subsection-project.evaluationSettings.title',
    )
    expect(within(evalSettings).getAllByRole('checkbox')).toHaveLength(1)
  })

  it('the "Evaluierung starten" CTA opens the eval modal with only enabled configs', async () => {
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
      if (url.includes('/evaluation-config')) {
        return Promise.resolve({
          evaluation_configs: [
            {
              id: 'a',
              metric: 'bleu',
              enabled: true,
              prediction_fields: [],
              reference_fields: [],
            },
            {
              id: 'b',
              metric: 'rouge',
              enabled: false,
              prediction_fields: [],
              reference_fields: [],
            },
          ],
        })
      }
      return Promise.resolve({ task: { id: 't' }, remaining: 5 })
    })
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')

    const cta = await screen.findByText('project.evaluation.runCta')
    fireEvent.click(cta)
    const modal = await screen.findByTestId('evaluation-control-modal')
    // Only the enabled config flows into the modal.
    expect(modal).toHaveAttribute('data-count', '1')
  })

  it('does not render the eval start CTA when no config is enabled', async () => {
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
      if (url.includes('/evaluation-config')) {
        return Promise.resolve({
          evaluation_configs: [{ id: 'b', metric: 'rouge', enabled: false }],
        })
      }
      return Promise.resolve({ task: { id: 't' }, remaining: 5 })
    })
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toBeInTheDocument()
    })
    expect(
      screen.queryByText('project.evaluation.runCta'),
    ).not.toBeInTheDocument()
  })

  it('passes the eval defaults mode down to the EvaluationBuilder', async () => {
    setStore({
      currentProject: {
        ...baseProject,
        evaluation_config: { defaults_mode: 'minimum' },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-defaults-mode',
        'minimum',
      )
    })
  })
})

// The Notenschlüssel is an extension point, not core behaviour: the card
// hosts whatever the extended edition registers and is unchanged without it.
describe('Evaluation card — grade-scale slot', () => {
  afterEach(() => {
    mockGradeScaleSlotRegistered = false
    mockGradeScaleSlotRendersNothing = false
  })

  it('mounts the slot in the eval card with the project id + evaluation_config', async () => {
    mockGradeScaleSlotRegistered = true
    const gradeScale = { unit: 'percent', preset: 'uebungsklausur' }
    setStore({
      currentProject: {
        ...baseProject,
        evaluation_config: { grade_scale: gradeScale },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    const card = await screen.findByTestId(
      'config-card-project.evaluation.title',
    )
    const slot = within(card).getByTestId('grade-scale-slot')
    expect(slot).toHaveAttribute('data-project-id', 'proj-1')
    expect(slot).toHaveAttribute('data-grade-scale', JSON.stringify(gradeScale))
  })

  it('follows the methods and their settings (it maps their results to grades)', async () => {
    mockGradeScaleSlotRegistered = true
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    const builder = await screen.findByTestId('evaluation-builder')
    const settings = screen.getByTestId(
      'subsection-project.evaluationSettings.title',
    )
    const slot = screen.getByTestId('grade-scale-slot')
    // Node.compareDocumentPosition: 4 = the argument FOLLOWS the receiver.
    expect(builder.compareDocumentPosition(settings) & 4).toBeTruthy()
    expect(settings.compareDocumentPosition(slot) & 4).toBeTruthy()
  })

  it('leaves no empty row when the registered slot renders nothing', async () => {
    mockGradeScaleSlotRegistered = true
    mockGradeScaleSlotRendersNothing = true
    setStore()
    render(<ProjectDetailPage params={params()} />)
    const card = await screen.findByTestId(
      'config-card-project.evaluation.title',
    )
    await screen.findByTestId('evaluation-builder')
    // The real ConfigCard pads every direct child and draws a divider
    // between them, so an empty child shows as an empty divided row. Any
    // empty child must collapse itself (empty:hidden).
    const emptyRows = Array.from(card.children).filter(
      (el) =>
        el.childNodes.length === 0 && !el.classList.contains('empty:hidden'),
    )
    expect(emptyRows).toEqual([])
  })

  it('renders nothing extra in a community build (slot unregistered)', async () => {
    setStore({
      currentProject: {
        ...baseProject,
        evaluation_config: { grade_scale: { unit: 'percent' } },
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    expect(screen.queryByTestId('grade-scale-slot')).not.toBeInTheDocument()
    // and the rest of the card is untouched
    expect(await screen.findByTestId('evaluation-builder')).toBeInTheDocument()
  })
})

describe('Evaluation card — grading section slot', () => {
  afterEach(() => {
    mockGradingSlotRegistered = false
    mockGradingSlotRendersNothing = false
  })

  it('mounts the slot in the eval card after the methods, with the project', async () => {
    mockGradingSlotRegistered = true
    setStore()
    render(<ProjectDetailPage params={params()} />)
    const card = await screen.findByTestId(
      'config-card-project.evaluation.title',
    )
    const slot = within(card).getByTestId('grading-section-slot')
    expect(slot).toHaveAttribute('data-project-id', 'proj-1')
    expect(slot).toHaveAttribute('data-project-title', baseProject.title)
    const builder = await screen.findByTestId('evaluation-builder')
    // Node.compareDocumentPosition: 4 = the argument FOLLOWS the receiver.
    expect(builder.compareDocumentPosition(slot) & 4).toBeTruthy()
  })

  it('sits after the evaluation settings and before the grade scale', async () => {
    mockGradingSlotRegistered = true
    mockGradeScaleSlotRegistered = true
    setStore()
    render(<ProjectDetailPage params={params()} />)
    const slot = await screen.findByTestId('grading-section-slot')
    const settings = screen.getByTestId(
      'subsection-project.evaluationSettings.title',
    )
    const gradeScale = screen.getByTestId('grade-scale-slot')
    expect(settings.compareDocumentPosition(slot) & 4).toBeTruthy()
    expect(slot.compareDocumentPosition(gradeScale) & 4).toBeTruthy()
  })

  it('refetches the project when the slot asks for a refresh', async () => {
    mockGradingSlotRegistered = true
    const fetchProject = jest.fn().mockResolvedValue(undefined)
    setStore({ fetchProject })
    render(<ProjectDetailPage params={params()} />)
    const refresh = await screen.findByTestId('grading-section-refresh')
    fetchProject.mockClear()
    fireEvent.click(refresh)
    expect(fetchProject).toHaveBeenCalledWith('proj-1')
  })

  it('collapses its wrapper when the registered slot renders nothing', async () => {
    mockGradingSlotRegistered = true
    mockGradingSlotRendersNothing = true
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('evaluation-builder')
    const wrapper = screen.getByTestId('project-evaluation-grading-section')
    expect(wrapper).toBeEmptyDOMElement()
    expect(wrapper).toHaveClass('empty:hidden')
  })

  it('renders nothing extra in a community build (slot unregistered)', async () => {
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('evaluation-builder')
    expect(
      screen.queryByTestId('project-evaluation-grading-section'),
    ).not.toBeInTheDocument()
  })

  it('is not shown to people who cannot edit the project', async () => {
    mockGradingSlotRegistered = true
    ;(useAuth as jest.Mock).mockReturnValue({
      user: { id: 'other', is_superadmin: false, role: 'ANNOTATOR' },
      currentOrganization: null,
    })
    setStore({
      currentProject: {
        ...baseProject,
        organizations: [],
        effective_role: 'ANNOTATOR',
        can_edit: false,
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    expect(screen.queryByTestId('grading-section-slot')).not.toBeInTheDocument()
  })
})

// ── Issue #289: lost-update regressions (change→debounced-save orchestration)
describe('Evaluation card — save orchestration (issue #289)', () => {
  const bleuConfig = { id: 'e2', metric: 'bleu', enabled: true }

  const mockEvalConfigGet = (configs: any[]) => {
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
      if (url.includes('/evaluation-config')) {
        return Promise.resolve({ evaluation_configs: configs })
      }
      return Promise.resolve({ task: { id: 't' }, remaining: 5 })
    })
  }

  it('a builder change stays local until the debounce elapses, then flushes one PUT', async () => {
    mockEvalConfigGet([bleuConfig])
    setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })

    // No fire-and-forget autosave: within the debounce window the builder
    // change stays local…
    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(screen.getByTestId('eval-builder-add'))
    })
    expect(apiClient.put).not.toHaveBeenCalled()
    expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
      'data-count',
      '2',
    )
    // …and marks the card dirty so the pending flush is visible.
    expect(
      screen.getByTestId('card-dirty-project.evaluation.title'),
    ).toBeInTheDocument()

    // The debounce elapses → the flush persists the new list automatically.
    await flushAutosave()
    expect(apiClient.put).toHaveBeenCalledTimes(1)
    expect(apiClient.put).toHaveBeenCalledWith(
      '/evaluations/projects/proj-1/evaluation-config',
      {
        evaluation_configs: [
          bleuConfig,
          { id: 'new-2', metric: 'bleu', enabled: true },
        ],
        evaluation_configs_base: [bleuConfig],
      },
    )
  })

  it('the debounced flush sends one minimal PUT sequenced after the defaults PATCH', async () => {
    mockEvalConfigGet([bleuConfig])
    const store = setStore()
    const resolvers: Array<(v: any) => void> = []
    ;(store.updateProject as jest.Mock).mockImplementation(
      () => new Promise((res) => resolvers.push(res)),
    )
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })

    jest.useFakeTimers()
    // One batch touching two legs that write the same JSONB column: the
    // eval defaults (strategy) and the configs (a new method).
    const evalSettings = screen.getByTestId(
      'subsection-project.evaluationSettings.title',
    )
    await act(async () => {
      fireEvent.click(within(evalSettings).getByDisplayValue('minimum'))
      fireEvent.click(screen.getByTestId('eval-builder-add'))
    })
    // Nothing fires before the debounce elapses.
    expect(store.updateProject).not.toHaveBeenCalled()

    await act(async () => {
      await jest.advanceTimersByTimeAsync(2100)
    })
    // Defaults PATCH in flight: the configs PUT must wait. The card reports the
    // in-flight save.
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(apiClient.put).not.toHaveBeenCalled()
    expect(
      screen.getByTestId('card-saving-project.evaluation.title'),
    ).toBeInTheDocument()
    await act(async () => {
      resolvers[0]({})
    })
    await act(async () => {})

    // Exactly one PUT, minimal body (no read-modify-write spread of the
    // stored doc).
    expect(apiClient.put).toHaveBeenCalledTimes(1)
    expect(apiClient.put).toHaveBeenCalledWith(
      '/evaluations/projects/proj-1/evaluation-config',
      {
        evaluation_configs: [
          bleuConfig,
          { id: 'new-2', metric: 'bleu', enabled: true },
        ],
        evaluation_configs_base: [bleuConfig],
      },
    )
    // Successful flush clears the dirty + saving flags, with one toast.
    expect(
      screen.queryByTestId('card-dirty-project.evaluation.title'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByTestId('card-saving-project.evaluation.title'),
    ).not.toBeInTheDocument()
    expectOneSavedToast()
  })

  it('a failed configs PUT toasts and keeps the card dirty', async () => {
    mockEvalConfigGet([bleuConfig])
    setStore()
    ;(apiClient.put as jest.Mock).mockRejectedValue(new Error('boom'))
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(screen.getByTestId('eval-builder-add'))
    })
    await flushAutosave()

    expect(mockAddToast).toHaveBeenCalledWith(
      'toasts.project.evaluationConfigsSaveFailed:{"error":"boom"}',
      'error',
    )
    // The card must not pretend the save succeeded — the dirty flag stays.
    expect(
      screen.getByTestId('card-dirty-project.evaluation.title'),
    ).toBeInTheDocument()
    expect(
      screen.queryByTestId('card-saving-project.evaluation.title'),
    ).not.toBeInTheDocument()
  })

  it('a failed eval-defaults PATCH aborts the sequence: no PUT, card stays dirty', async () => {
    mockEvalConfigGet([bleuConfig])
    const store = setStore()
    ;(store.updateProject as jest.Mock).mockRejectedValueOnce(
      new Error('defaults down'),
    )
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId('config-card-project.evaluation.title')
    await waitFor(() => {
      expect(screen.getByTestId('evaluation-builder')).toHaveAttribute(
        'data-count',
        '1',
      )
    })

    jest.useFakeTimers()
    const evalSettings = screen.getByTestId(
      'subsection-project.evaluationSettings.title',
    )
    await act(async () => {
      fireEvent.click(within(evalSettings).getByDisplayValue('minimum'))
      fireEvent.click(screen.getByTestId('eval-builder-add'))
    })
    await flushAutosave()

    expect(mockAddToast).toHaveBeenCalledWith(
      'toasts.project.evaluationDefaultsSaveFailed:{"error":"defaults down"}',
      'error',
    )
    expect(apiClient.put).not.toHaveBeenCalled()
    expect(
      screen.getByTestId('card-dirty-project.evaluation.title'),
    ).toBeInTheDocument()
    expect(savedToasts()).toHaveLength(0)
  })
})

describe('Generation card — save orchestration (issue #289)', () => {
  it('model save sends a minimal patch and the defaults PATCH waits for it', async () => {
    setModels([recommendedModel])
    const store = setStore({
      currentProject: {
        ...baseProject,
        generation_config: {
          selected_configuration: {
            models: [],
            parameters: { temperature: 0.7 },
          },
        },
      },
    })
    const resolvers: Array<(v: any) => void> = []
    ;(store.updateProject as jest.Mock).mockImplementation(
      () => new Promise((res) => resolvers.push(res)),
    )
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    fireEvent.click(screen.getByText('project.modelSelection.title'))
    jest.useFakeTimers()
    // One batch touching both legs (they write the same JSONB column).
    await act(async () => {
      fireEvent.click(screen.getByLabelText('Claude X'))
      fireEvent.click(
        within(
          screen.getByTestId('subsection-project.generationDefaults.title'),
        ).getByDisplayValue('custom'),
      )
    })
    expect(store.updateProject).not.toHaveBeenCalled()

    await act(async () => {
      await jest.advanceTimersByTimeAsync(2100)
    })
    // Models PATCH in flight — the defaults PATCH must not start yet.
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    const modelsPayload = (store.updateProject as jest.Mock).mock.calls[0][1]
    // Minimal patch: no re-sent stale `parameters` snapshot; the server-side
    // deep-merge preserves it.
    expect(modelsPayload.generation_config.selected_configuration).toEqual({
      models: ['claude-x'],
      model_configs: expect.any(Object),
    })
    await act(async () => {
      resolvers[0]({})
    })

    expect(store.updateProject).toHaveBeenCalledTimes(2)
    const defaultsPayload = (store.updateProject as jest.Mock).mock.calls[1][1]
    expect(
      defaultsPayload.generation_config.selected_configuration.parameters,
    ).toBeDefined()
    await act(async () => {
      resolvers[1]({})
    })
    await act(async () => {})

    // Successful flush clears the dirty flag.
    expect(
      screen.queryByTestId('card-dirty-project.generationConfiguration.title'),
    ).not.toBeInTheDocument()
  })

  it('a failed models PATCH keeps the card dirty and skips the defaults PATCH', async () => {
    setModels([recommendedModel])
    const store = setStore()
    ;(store.updateProject as jest.Mock).mockRejectedValueOnce(
      new Error('models down'),
    )
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.generationConfiguration.title',
    )

    fireEvent.click(screen.getByText('project.modelSelection.title'))
    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(screen.getByLabelText('Claude X'))
    })
    await flushAutosave()

    expect(mockAddToast).toHaveBeenCalledWith(
      'toasts.project.modelsSaveFailed:{"error":"models down"}',
      'error',
    )
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(
      screen.getByTestId('card-dirty-project.generationConfiguration.title'),
    ).toBeInTheDocument()
  })
})

// ── Annotation card auto-save + instructions ──────────────────────────────
describe('Annotation card — auto-save & instructions', () => {
  it('a label-config edit marks the card dirty and saves on blur, not while typing', async () => {
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.annotationConfiguration.title',
    )
    const editor = screen.getByTestId('label-config-text')

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.change(editor, {
        target: { value: '<View><Text name="t" value="$t"/></View>' },
      })
    })
    expect(
      screen.getByTestId('card-dirty-project.annotationConfiguration.title'),
    ).toBeInTheDocument()
    // Free text: nothing saves while typing, however long the pause.
    await flushAutosave()
    expect(store.updateProject).not.toHaveBeenCalled()

    await act(async () => {
      fireEvent.blur(editor)
    })
    await act(async () => {})
    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      label_config: '<View><Text name="t" value="$t"/></View>',
    })
    // Only that leg: the untouched instructions/settings produced no PATCH.
    expect(store.updateProject).toHaveBeenCalledTimes(1)
    expect(
      screen.queryByTestId('card-dirty-project.annotationConfiguration.title'),
    ).not.toBeInTheDocument()
    expectOneSavedToast()
  })

  it('a label config that does not parse is never saved and keeps the card dirty', async () => {
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.annotationConfiguration.title',
    )
    const editor = screen.getByTestId('label-config-text')

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.change(editor, { target: { value: '<View><Broken' } })
    })
    await act(async () => {
      fireEvent.blur(editor)
    })
    await flushAutosave()

    expect(store.updateProject).not.toHaveBeenCalled()
    expect(
      screen.getByTestId('card-dirty-project.annotationConfiguration.title'),
    ).toBeInTheDocument()
  })

  it('saves edited instructions on blur', async () => {
    const store = setStore({
      currentProject: { ...baseProject, instructions: 'Old text' },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.annotationConfiguration.title',
    )

    const textarea = await screen.findByDisplayValue('Old text')

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.change(textarea, { target: { value: 'New instructions' } })
    })
    expect(
      screen.getByTestId('card-dirty-project.annotationConfiguration.title'),
    ).toBeInTheDocument()
    await flushAutosave()
    expect(store.updateProject).not.toHaveBeenCalled()

    await act(async () => {
      fireEvent.blur(textarea)
    })
    await act(async () => {})
    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      instructions: 'New instructions',
    })
    expectOneSavedToast()
  })

  it('saves conditional instructions only once they are complete', async () => {
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.annotationConfiguration.title',
    )

    jest.useFakeTimers()
    // A new variant is incomplete (no id, no text, 50 %): shown, not saved.
    await act(async () => {
      fireEvent.click(
        screen.getByText(/^project\.conditionalInstructions\.addVariant/),
      )
    })
    await flushAutosave()
    expect(
      screen.getByTestId('conditional-instructions-invalid'),
    ).toBeInTheDocument()
    expect(store.updateProject).not.toHaveBeenCalled()

    const variant = screen.getByTestId('conditional-instruction-variant')
    const idInput = within(variant).getByLabelText(
      'project.conditionalInstructions.variantId',
    )
    const weightInput = within(variant).getByLabelText(
      'project.conditionalInstructions.weight',
    )
    const content = within(variant).getByLabelText(
      'project.conditionalInstructions.content',
    )
    await act(async () => {
      fireEvent.change(idInput, { target: { value: 'ai' } })
      fireEvent.change(weightInput, { target: { value: '100' } })
      fireEvent.change(content, { target: { value: 'Use the assistant.' } })
    })
    await act(async () => {
      fireEvent.blur(content)
    })
    await act(async () => {})

    expect(store.updateProject).toHaveBeenCalledWith('proj-1', {
      conditional_instructions: [
        {
          id: 'ai',
          content: 'Use the assistant.',
          weight: 100,
          ai_allowed: false,
        },
      ],
    })
    expect(
      screen.queryByTestId('conditional-instructions-invalid'),
    ).not.toBeInTheDocument()
  })
})

// ── Read-only (non-editor) gating ─────────────────────────────────────────
describe('Read-only gating for non-editors', () => {
  it('renders creator-only read-only notices when the user cannot edit', async () => {
    // Different user, not superadmin, not creator; the API answered
    // can_edit: false for this private (org-less) project -> no edit.
    ;(useAuth as jest.Mock).mockReturnValue({
      user: { id: 'other', is_superadmin: false, role: 'ANNOTATOR' },
      currentOrganization: null,
    })
    setStore({
      currentProject: {
        ...baseProject,
        organizations: [],
        effective_role: 'ANNOTATOR',
        can_edit: false,
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.annotationConfiguration.title',
    )

    // The annotation card shows the creatorOnly read-only message instead of
    // the editable instructions UI.
    const notices = screen.getAllByText(/project\.permissions\.creatorOnly/)
    expect(notices.length).toBeGreaterThan(0)
    // The model selection keeps its header but shows a read-only notice:
    // no model checkboxes exist for a non-editor.
    expect(
      within(
        screen.getByTestId('subsection-project.modelSelection.title'),
      ).getByText(/project\.permissions\.creatorOnly/),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText('Claude X')).not.toBeInTheDocument()
  })

  it('renders org-admin-only notices for an org project the user cannot edit', async () => {
    // A global ORG_ADMIN role (in some other org) does not matter: the API
    // resolved this org project to ANNOTATOR / can_edit false for the caller.
    ;(useAuth as jest.Mock).mockReturnValue({
      user: { id: 'other', is_superadmin: false, role: 'ORG_ADMIN' },
      currentOrganization: null,
    })
    setStore({
      currentProject: {
        ...baseProject,
        organizations: [{ id: 'org-1', name: 'TUM' }],
        effective_role: 'ANNOTATOR',
        can_edit: false,
      },
    })
    render(<ProjectDetailPage params={params()} />)
    await screen.findByTestId(
      'config-card-project.annotationConfiguration.title',
    )

    expect(
      screen.getAllByText(/project\.permissions\.orgAdminOnly/).length,
    ).toBeGreaterThan(0)
    expect(
      screen.queryByText(/project\.permissions\.creatorOnly/),
    ).not.toBeInTheDocument()
    expect(
      within(
        screen.getByTestId('subsection-project.modelSelection.title'),
      ).getByText(/project\.permissions\.orgAdminOnly/),
    ).toBeInTheDocument()
  })
})

// ── Annotation card: paste from outside BenGER ────────────────────────────
describe('Annotation card — allow_external_paste', () => {
  it('defaults to allowed for older payloads and auto-saves the switch once confirmed', async () => {
    const store = setStore()
    render(<ProjectDetailPage params={params()} />)
    const checkbox = (await screen.findByTestId(
      'allow-external-paste-checkbox',
    )) as HTMLInputElement
    expect(checkbox.checked).toBe(true)

    jest.useFakeTimers()
    await act(async () => {
      fireEvent.click(checkbox)
    })
    // What writers may paste during an exam is high-impact: confirm first.
    await confirmRiskDialog()
    await flushAutosave()
    expect(store.updateProject).toHaveBeenCalledWith(
      'proj-1',
      expect.objectContaining({ allow_external_paste: false }),
    )
  })

  it('hydrates a project that blocks external pastes', async () => {
    setStore({
      currentProject: { ...baseProject, allow_external_paste: false },
    })
    render(<ProjectDetailPage params={params()} />)
    const checkbox = (await screen.findByTestId(
      'allow-external-paste-checkbox',
    )) as HTMLInputElement
    expect(checkbox.checked).toBe(false)
  })
})
