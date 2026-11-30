/**
 * Project detail page: the compliance overlay's ProjectAssessmentPanel slot
 * (CORE 2.95). Compliance owns it, so in a build with both overlays it shows
 * next to the extended overlay's project-page slots instead of hiding one of
 * them; it renders nothing while the compliance overlay is off for the
 * viewer, for participants and on a deleted project.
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
import { setRegistrationOwner } from '@/lib/extensions/owner'
import { registerSlot } from '@/lib/extensions/slots'
import { useUIStore } from '@/stores'
import { useProjectStore } from '@/stores/projectStore'
import { setMockFeatureFlags } from '@/test-utils/featureFlagsMock'
import '@testing-library/jest-dom'
import { act, render, screen } from '@testing-library/react'
import { useRouter } from 'next/navigation'

jest.mock('@/lib/featureFlags', () =>
  jest.requireActual('@/test-utils/featureFlagsMock').featureFlagsMockModule(),
)
jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
  useParams: jest.fn(() => ({ id: 'test-project-123' })),
  useSearchParams: jest.fn(() => new URLSearchParams()),
  usePathname: jest.fn(() => '/projects/test-project-123'),
}))

jest.mock('@/contexts/AuthContext')
jest.mock('@/contexts/I18nContext')
jest.mock('@/hooks/useModels')
jest.mock('@/stores')
jest.mock('@/stores/projectStore')

const mockListDesignKeys = jest.fn()
const mockListRuns = jest.fn()
jest.mock('@/lib/api/analysis', () => ({
  analysisAPI: {
    listDesignKeys: (...args: unknown[]) => mockListDesignKeys(...args),
    listRuns: (...args: unknown[]) => mockListRuns(...args),
  },
}))

jest.mock('@/lib/api/client', () => ({
  apiClient: {
    get: jest.fn(),
    put: jest.fn(),
    post: jest.fn(),
    evaluations: {
      getProjectEvaluationConfig: jest.fn(),
    },
  },
}))

jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: jest.fn() }),
}))
jest.mock('@/components/shared/Breadcrumb', () => ({
  Breadcrumb: ({ items }: any) => (
    <div data-testid="breadcrumb">
      {items.map((item: any, i: number) => (
        <span key={i}>{item.label}</span>
      ))}
    </div>
  ),
}))
jest.mock('@/components/shared/Button', () => ({
  Button: ({ children, onClick, disabled, ...props }: any) => (
    <button onClick={onClick} disabled={disabled} {...props}>
      {children}
    </button>
  ),
}))
jest.mock('@/components/shared/Card', () => ({
  Card: ({ children, className }: any) => (
    <div className={className}>{children}</div>
  ),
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
jest.mock('@/components/shared/Select', () => ({
  Select: ({ children }: any) => <div data-testid="select">{children}</div>,
  SelectTrigger: ({ children }: any) => <div>{children}</div>,
  SelectValue: () => <div>Select Value</div>,
  SelectContent: ({ children }: any) => <div>{children}</div>,
  SelectItem: ({ children }: any) => <div>{children}</div>,
}))
jest.mock('@/components/shared/Tooltip', () => ({
  Tooltip: ({ children }: any) => <div>{children}</div>,
}))
jest.mock('@/components/projects/LabelConfigEditor', () => {
  const React = require('react')
  return {
    // eslint-disable-next-line react/display-name
    LabelConfigEditor: React.forwardRef((_props: any, ref: any) => {
      React.useImperativeHandle(ref, () => ({
        save: jest.fn().mockResolvedValue(undefined),
        isDirty: () => false,
        hasErrors: () => false,
      }))
      return <div data-testid="label-config-editor" />
    }),
  }
})
jest.mock('@/components/projects/PromptStructuresManager', () => ({
  PromptStructuresManager: () => (
    <div data-testid="prompt-structures-manager" />
  ),
}))
jest.mock('@/components/projects/GenerationStructureEditor', () => ({
  GenerationStructureEditor: () => (
    <div data-testid="generation-structure-editor" />
  ),
}))
jest.mock('@/components/evaluation/EvaluationBuilder', () => ({
  EvaluationBuilder: () => <div data-testid="evaluation-builder" />,
}))
jest.mock('@/components/projects/ParticipantCard', () => ({
  ParticipantCard: ({ projectId, via, onLeft }: any) => (
    <div data-testid="participant-card-stub" data-via={String(via)}>
      <button onClick={onLeft}>leave</button>
      {projectId}
    </div>
  ),
}))
jest.mock('@/components/analysis/ProjectAnalysesSection', () => ({
  ProjectAnalysesSection: ({ projectId, onSummaryChange }: any) => (
    <div data-testid="project-analyses-stub">
      {projectId}
      <button onClick={() => onSummaryChange({ designs: 3, plans: 2 })}>
        report counts
      </button>
    </div>
  ),
}))
jest.mock('@/components/reports/PublicationToggle', () => ({
  PublicationToggle: () => <div data-testid="publication-toggle" />,
}))
jest.mock('date-fns', () => ({
  formatDistanceToNow: () => '2 days ago',
}))

const mockRouter = {
  push: jest.fn(),
  back: jest.fn(),
  replace: jest.fn(),
  forward: jest.fn(),
  refresh: jest.fn(),
  prefetch: jest.fn(),
}

const mockUser = {
  id: 'user-123',
  username: 'testuser',
  email: 'test@example.com',
  role: 'admin',
  is_superadmin: true,
}

const mockProject = {
  id: 'test-project-123',
  title: 'Test Project',
  description: 'desc',
  created_by: 'user-123',
  created_by_name: 'Test User',
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-02T00:00:00Z',
  task_count: 10,
  annotation_count: 5,
  progress_percentage: 50,
  label_config: '<View><Text name="text" value="$text"/></View>',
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
  generation_count: 0,
}

let ProjectDetailPage: any
beforeAll(async () => {
  ProjectDetailPage = (await import('../page')).default
  setRegistrationOwner('extended')
  registerSlot('project-statistics-extended', () => (
    <div data-testid="statistics-stub" />
  ))
  setRegistrationOwner('compliance')
  registerSlot('ProjectAssessmentPanel', ({ project }: any) => (
    <div data-testid="assessment-panel-stub">{project.id}</div>
  ))
  setRegistrationOwner(null)
})

const contributor = {
  ...mockUser,
  id: 'member-2',
  role: 'CONTRIBUTOR',
  is_superadmin: false,
}

const setup = (projectOverrides: any = {}) => {
  ;(useRouter as jest.Mock).mockReturnValue(mockRouter)
  ;(useAuth as jest.Mock).mockReturnValue({
    user: contributor,
    currentOrganization: null,
  })
  ;(useI18n as jest.Mock).mockReturnValue({ t: (key: string) => key })
  ;(useUIStore as jest.Mock).mockReturnValue({
    isSidebarHidden: false,
    isHydrated: true,
  })
  ;(useModels as jest.Mock).mockReturnValue({
    models: [],
    loading: false,
    error: null,
    refetch: jest.fn(),
    hasApiKeys: true,
    apiKeyStatus: {},
  })
  ;(useProjectStore as jest.Mock).mockReturnValue({
    currentProject: {
      ...mockProject,
      access_tier: 'full',
      effective_role: 'CONTRIBUTOR',
      can_edit: true,
      ...projectOverrides,
    },
    loading: false,
    fetchProject: jest.fn(),
    updateProject: jest.fn().mockResolvedValue({}),
    deleteProject: jest.fn().mockResolvedValue({}),
  })
  ;(apiClient.get as jest.Mock).mockResolvedValue({ status: 'ok' })
  mockListDesignKeys.mockResolvedValue([])
  mockListRuns.mockResolvedValue([])
  jest.spyOn(window, 'addEventListener').mockImplementation(jest.fn())
  jest.spyOn(window, 'removeEventListener').mockImplementation(jest.fn())
}

const renderPage = async () => {
  render(
    <ProjectDetailPage params={Promise.resolve({ id: 'test-project-123' })} />,
  )
  // Wait for the page body (the sidebar renders with it).
  await screen.findByText('project.quickActions.title')
}

describe('ProjectDetailPage: compliance ProjectAssessmentPanel slot', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    setMockFeatureFlags({})
    _resetActiveExtensionsForTests()
  })
  afterAll(() => _resetActiveExtensionsForTests())

  it('shows the panel next to the extended slots when both overlays are active', async () => {
    setup()
    act(() => setActiveExtensions(['extended', 'compliance']))
    await renderPage()
    expect(
      await screen.findByTestId('assessment-panel-stub'),
    ).toHaveTextContent('test-project-123')
    expect(screen.getByTestId('statistics-stub')).toBeInTheDocument()
    expect(screen.getByTestId('project-assessment-panel')).toContainElement(
      screen.getByTestId('assessment-panel-stub'),
    )
  })

  it('renders nothing while the compliance overlay is off, and appears when it turns on', async () => {
    setup()
    act(() => setActiveExtensions(['extended']))
    await renderPage()
    expect(screen.getByTestId('statistics-stub')).toBeInTheDocument()
    expect(screen.queryByTestId('assessment-panel-stub')).toBeNull()
    expect(screen.getByTestId('project-assessment-panel')).toBeEmptyDOMElement()
    act(() => setActiveExtensions(['extended', 'compliance']))
    expect(screen.getByTestId('assessment-panel-stub')).toBeInTheDocument()
  })

  it('is not rendered for a participant', async () => {
    setup({
      access_tier: 'participant',
      participant_via: 'share',
      effective_role: 'ANNOTATOR',
      can_edit: false,
    })
    act(() => setActiveExtensions(['extended', 'compliance']))
    await renderPage()
    expect(screen.queryByTestId('project-assessment-panel')).toBeNull()
    expect(screen.queryByTestId('assessment-panel-stub')).toBeNull()
  })

  it('is not rendered on a deleted project', async () => {
    setup({ deleted_at: '2024-02-01T00:00:00Z' })
    act(() => setActiveExtensions(['extended', 'compliance']))
    await renderPage()
    expect(screen.queryByTestId('project-assessment-panel')).toBeNull()
  })
})
