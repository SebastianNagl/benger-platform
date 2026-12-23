/**
 * Project detail page — participant tier (joined via share link / discovery).
 *
 * Replaces the deleted page.test.tsx that exercised the old flat DOM.
 * Tests what actually matters in the new architecture: the 4 ConfigCards
 * render with the right titles, and the page wires fetch + auth correctly.
 * Per-card behavior (edit/save lifecycle, label-config-via-ref, settings)
 * is covered by component-level tests for ConfigCard + LabelConfigEditor;
 * deeper UI flows are puppeteer's job.
 *
 * @jest-environment jsdom
 */

import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { useModels } from '@/hooks/useModels'
import { apiClient } from '@/lib/api/client'
import { useUIStore } from '@/stores'
import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  useParams,
  usePathname,
  useRouter,
  useSearchParams,
} from 'next/navigation'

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

const mockGetParticipation = jest.fn()
jest.mock('@/lib/api/shares', () => ({
  sharesAPI: {
    getParticipation: (...a: any[]) => mockGetParticipation(...a),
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
  ParticipantCard: ({ projectId, via, participation, onLeft }: any) => (
    <div
      data-testid="participant-card-stub"
      data-via={String(via)}
      data-can-leave={String(participation?.can_leave)}
    >
      <button onClick={onLeft}>leave</button>
      {projectId}
    </div>
  ),
}))
// The run dialogs load the billing options as they mount (staff data).
jest.mock('@/components/generation/GenerationControlModal', () => ({
  GenerationControlModal: () => <div data-testid="generation-modal-stub" />,
}))
jest.mock('@/components/evaluation/EvaluationControlModal', () => ({
  EvaluationControlModal: () => <div data-testid="evaluation-modal-stub" />,
}))
// The "Abrechnung" card: whose API key pays for AI runs (staff only).
jest.mock('@/components/projects/ProjectBillingCard', () => ({
  ProjectBillingCard: () => <div data-testid="billing-card-stub" />,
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
})

describe('ProjectDetailPage — participant tier', () => {
  const annotatorUser = {
    ...mockUser,
    id: 'member-1',
    role: 'ANNOTATOR',
    is_superadmin: false,
  }
  const setup = (projectOverrides: any, user: any = annotatorUser) => {
    ;(useRouter as jest.Mock).mockReturnValue(mockRouter)
    ;(useAuth as jest.Mock).mockReturnValue({ user, currentOrganization: null })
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
      currentProject: { ...mockProject, ...projectOverrides },
      loading: false,
      fetchProject: jest.fn(),
      updateProject: jest.fn().mockResolvedValue({}),
      deleteProject: jest.fn().mockResolvedValue({}),
    })
    ;(apiClient.get as jest.Mock).mockResolvedValue({ status: 'ok' })
    mockGetParticipation.mockRejectedValue(new Error('not mocked'))
    jest.spyOn(window, 'addEventListener').mockImplementation(jest.fn())
    jest.spyOn(window, 'removeEventListener').mockImplementation(jest.fn())
  }

  beforeEach(() => jest.clearAllMocks())

  it('shows the badge + participant card, hides config cards/sharing, skips editor fetches', async () => {
    setup({
      access_tier: 'participant',
      participant_via: 'share',
      effective_role: 'ANNOTATOR',
      can_manage_shares: false,
      evaluation_config: null,
      generation_config: null,
    })
    const { registerSlot } = jest.requireActual('@/lib/extensions/slots')
    registerSlot('project-sharing', () => <div data-testid="sharing-stub" />)
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    expect(
      await screen.findByTestId('project-participant-badge'),
    ).toBeInTheDocument()
    const card = screen.getByTestId('participant-card-stub')
    expect(card).toHaveAttribute('data-via', 'share')
    expect(card).toHaveTextContent('test-project-123')
    // The primary action comes first: quick actions above the card.
    const quickActions = screen.getByText('project.quickActions.title')
    expect(
      quickActions.compareDocumentPosition(card) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    // No settings / sharing for participants; quick actions reduced.
    expect(screen.queryByText('project.settings.title')).not.toBeInTheDocument()
    // Prompts card (judge + generation prompts) stays editor-only too.
    expect(screen.queryByText('project.prompts.title')).not.toBeInTheDocument()
    expect(screen.queryByTestId('sharing-stub')).not.toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.projectData'),
    ).not.toBeInTheDocument()
    // No evaluation-config / report fetches (they would 403).
    const calledUrls = (apiClient.get as jest.Mock).mock.calls.map((c) =>
      String(c[0]),
    )
    expect(calledUrls.some((u) => u.includes('evaluation-config'))).toBe(false)
    expect(calledUrls.some((u) => u.includes('/report'))).toBe(false)
    fireEvent.click(screen.getByText('leave'))
    expect(mockRouter.push).toHaveBeenCalledWith('/projects')
    registerSlot('project-sharing', null as any)
  })

  it('waits for the participation before the first render and hands it to the card', async () => {
    setup({
      access_tier: 'participant',
      participant_via: 'share',
      effective_role: 'ANNOTATOR',
      can_manage_shares: false,
      evaluation_config: null,
      generation_config: null,
    })
    let answer!: (v: unknown) => void
    mockGetParticipation.mockReturnValue(new Promise((r) => (answer = r)))
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    await waitFor(() =>
      expect(mockGetParticipation).toHaveBeenCalledWith('test-project-123'),
    )
    // The task check answered too; only the participation is outstanding.
    await waitFor(() =>
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/test-project-123/next',
      ),
    )
    await new Promise((r) => setTimeout(r, 0))
    // Still loading: the card must not arrive after the rest of the page.
    expect(screen.getByText('project.loading')).toBeInTheDocument()
    expect(
      screen.queryByTestId('project-participant-badge'),
    ).not.toBeInTheDocument()
    await act(async () =>
      answer({
        tier: 'participant',
        via: 'share',
        can_leave: true,
        cannot_leave_reason: null,
      }),
    )
    expect(await screen.findByTestId('participant-card-stub')).toHaveAttribute(
      'data-can-leave',
      'true',
    )
    expect(screen.getByTestId('project-participant-badge')).toBeInTheDocument()
  })

  it('attempted tier: past-submission badge, no start button, solver slot and my-tasks kept, card via attempted', async () => {
    const { registerSlot } = jest.requireActual('@/lib/extensions/slots')
    registerSlot('project-solver-actions', ({ project: p }: any) => (
      <div data-testid="solver-actions-stub">{p.id}</div>
    ))
    setup({
      access_tier: 'attempted',
      participant_via: 'attempted',
      effective_role: 'ANNOTATOR',
      can_manage_shares: false,
      evaluation_config: null,
      generation_config: null,
    })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    const badge = await screen.findByTestId('project-participant-badge')
    expect(badge).toHaveTextContent('projects.list.attemptedBadge')
    expect(badge).not.toHaveTextContent('projects.list.participantBadge')
    // No new work: no start button.
    expect(
      screen.queryByText('project.quickActions.startLabeling'),
    ).not.toBeInTheDocument()
    // The extended solver slot stays: it shows the viewer's own result.
    expect(screen.getByTestId('project-solver-actions')).toContainElement(
      screen.getByTestId('solver-actions-stub'),
    )
    registerSlot('project-solver-actions', null as any)
    // The own submissions stay reachable.
    expect(screen.getByText('project.quickActions.myTasks')).toBeInTheDocument()
    expect(screen.getByTestId('participant-card-stub')).toHaveAttribute(
      'data-via',
      'attempted',
    )
    // Same reduced page as a participant: no config cards, no editor fetches.
    expect(screen.queryByText('project.settings.title')).not.toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.projectData'),
    ).not.toBeInTheDocument()
    const calledUrls = (apiClient.get as jest.Mock).mock.calls.map((c) =>
      String(c[0]),
    )
    expect(calledUrls.some((u) => u.includes('evaluation-config'))).toBe(false)
  })

  it('full-tier annotator (effective_role) gets no participant card and no edit controls', async () => {
    setup({ access_tier: 'full', effective_role: 'ANNOTATOR' })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    await screen.findAllByText('Test Project')
    expect(
      screen.queryByTestId('participant-card-stub'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByTestId('project-participant-badge'),
    ).not.toBeInTheDocument()
    // Config cards stay (contents are gated per card), no title edit button.
    expect(screen.getByText('project.settings.title')).toBeInTheDocument()
  })

  it.each([
    [
      'an admin',
      { effective_role: 'ORG_ADMIN', can_edit: true, can_administer: true },
      'true',
    ],
    [
      'a contributor',
      { effective_role: 'CONTRIBUTOR', can_edit: true, can_administer: false },
      'false',
    ],
  ])(
    'mounts the deck workspace slot, editable for %s = %s',
    async (_who, roles, editable) => {
      // Edit rights come from the API's per-project can_administer; the
      // selected org context (null) and the global user.role (ANNOTATOR) play
      // no part.
      setup({ access_tier: 'full', ...roles })
      const { registerSlot } = jest.requireActual('@/lib/extensions/slots')
      const Stub = jest.fn(({ project, canEdit }: any) => (
        <div data-testid="deck-stub" data-can-edit={String(canEdit)}>
          {project.id}
        </div>
      ))
      registerSlot('project-deck-workspace', Stub)
      const params = Promise.resolve({ id: 'test-project-123' })
      render(<ProjectDetailPage params={params} />)
      const stub = await screen.findByTestId('deck-stub')
      expect(stub).toHaveAttribute('data-can-edit', editable)
      expect(stub).toHaveTextContent('test-project-123')
      registerSlot('project-deck-workspace', null as any)
    },
  )

  it.each([
    [
      'a contributor (grading side)',
      {
        access_tier: 'full',
        effective_role: 'CONTRIBUTOR',
        can_edit: true,
        can_administer: false,
      },
      true,
    ],
    [
      'a full-tier annotator',
      { access_tier: 'full', effective_role: 'ANNOTATOR', can_edit: false },
      false,
    ],
    [
      'a participant',
      {
        access_tier: 'participant',
        effective_role: 'ANNOTATOR',
        can_edit: false,
      },
      false,
    ],
  ])('editor actions slot: %s sees it = %s', async (_who, project, visible) => {
    setup(project)
    const { registerSlot } = jest.requireActual('@/lib/extensions/slots')
    registerSlot('project-editor-actions', ({ project: p }: any) => (
      <div data-testid="editor-actions-stub">{p.id}</div>
    ))
    try {
      const params = Promise.resolve({ id: 'test-project-123' })
      render(<ProjectDetailPage params={params} />)
      // Wait for the page body (the participant/editor cards render with it).
      await screen.findAllByRole('button')
      if (visible) {
        expect(
          await screen.findByTestId('editor-actions-stub'),
        ).toHaveTextContent('test-project-123')
      } else {
        expect(
          screen.queryByTestId('editor-actions-stub'),
        ).not.toBeInTheDocument()
      }
    } finally {
      registerSlot('project-editor-actions', null as any)
    }
  })

  it('private mode: a CONTRIBUTOR per the API gets the Korrektur action but no settings editors', async () => {
    // currentOrganization is null (private mode) and the global user.role is
    // ANNOTATOR; the project belongs to LMU and the API resolved the caller
    // to CONTRIBUTOR with can_edit: true (contribute) and can_administer:
    // false across their memberships.
    setup({
      access_tier: 'full',
      effective_role: 'CONTRIBUTOR',
      can_edit: true,
      can_administer: false,
      korrektur_enabled: true,
      organizations: [{ id: 'org-1', name: 'LMU' }],
      created_by: 'someone-else',
      task_count: 0,
    })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    await screen.findAllByText('Test Project')
    expect(
      screen.getByText('project.quickActions.korrektur'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('project.quickActions.projectData'),
    ).toBeInTheDocument()
    // Contributors neither delete nor change the settings: the settings card
    // stays readable, without its editors.
    expect(screen.queryByText('project.deleteProject')).not.toBeInTheDocument()
    expect(screen.getByText('project.settings.title')).toBeInTheDocument()
    expect((await screen.findByTestId('project-header-icon')).tagName).toBe(
      'SPAN',
    )
    // Importing is for admins: no import shortcut on the activity card.
    expect(
      screen.queryByText('project.recentActivity.importData'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByTestId('participant-card-stub'),
    ).not.toBeInTheDocument()
  })

  it('an ORG_ADMIN per the API gets the editing affordances', async () => {
    setup({
      access_tier: 'full',
      effective_role: 'ORG_ADMIN',
      can_edit: true,
      can_administer: true,
      organizations: [{ id: 'org-1', name: 'LMU' }],
      created_by: 'someone-else',
      task_count: 0,
    })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    await screen.findAllByText('Test Project')
    expect((await screen.findByTestId('project-header-icon')).tagName).toBe(
      'BUTTON',
    )
    expect(
      screen.getByText('project.recentActivity.importData'),
    ).toBeInTheDocument()
  })

  it('private mode: an ANNOTATOR participant per the API gets neither, whatever the global role', async () => {
    setup(
      {
        access_tier: 'participant',
        participant_via: 'org_exam',
        effective_role: 'ANNOTATOR',
        can_edit: false,
        korrektur_enabled: true,
        organizations: [{ id: 'org-1', name: 'LMU' }],
        created_by: 'someone-else',
      },
      { ...annotatorUser, role: 'ORG_ADMIN' },
    )
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    expect(
      await screen.findByTestId('project-participant-badge'),
    ).toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.korrektur'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.projectData'),
    ).not.toBeInTheDocument()
    expect(screen.queryByText('project.deleteProject')).not.toBeInTheDocument()
    expect(screen.queryByText('project.settings.title')).not.toBeInTheDocument()
  })

  it('peer review: a participant the API names a peer gets the Korrektur action and nothing else', async () => {
    setup({
      access_tier: 'participant',
      participant_via: 'org_exam',
      effective_role: 'ANNOTATOR',
      can_edit: false,
      korrektur_enabled: true,
      peer_review_enabled: true,
      viewer_review_role: 'peer',
      organizations: [{ id: 'org-1', name: 'LMU' }],
      created_by: 'someone-else',
    })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    expect(
      await screen.findByTestId('project-participant-badge'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('project.quickActions.korrektur'),
    ).toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.projectData'),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.evaluations'),
    ).not.toBeInTheDocument()
    expect(screen.queryByText('project.settings.title')).not.toBeInTheDocument()
  })

  it('peer review: a full-tier annotator peer gets the Korrektur action, not the staff ones', async () => {
    setup({
      access_tier: 'full',
      effective_role: 'ANNOTATOR',
      can_edit: false,
      korrektur_enabled: true,
      peer_review_enabled: true,
      viewer_review_role: 'peer',
      created_by: 'someone-else',
    })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    await screen.findAllByText('Test Project')
    expect(
      screen.getByText('project.quickActions.korrektur'),
    ).toBeInTheDocument()
    expect(
      screen.queryByText('project.quickActions.projectData'),
    ).not.toBeInTheDocument()
  })

  it('peer review off: the same annotator gets no Korrektur action', async () => {
    setup({
      access_tier: 'full',
      effective_role: 'ANNOTATOR',
      can_edit: false,
      korrektur_enabled: true,
      peer_review_enabled: false,
      viewer_review_role: null,
      created_by: 'someone-else',
    })
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    await screen.findAllByText('Test Project')
    expect(
      screen.queryByText('project.quickActions.korrektur'),
    ).not.toBeInTheDocument()
  })

  describe('staff-only requests', () => {
    // Each of these loads data the API refuses a participant or attempted
    // viewer with 403: the Korrektur stats and grading-feedback summary
    // (statistics slot), the LMS resource links (LMS slot), the billing
    // options (run dialogs) and the "Abrechnung" card.
    const { registerSlot } = jest.requireActual('@/lib/extensions/slots')
    beforeEach(() => {
      registerSlot('project-statistics-extended', ({ project: p }: any) => (
        <div data-testid="statistics-extended-stub">{p.id}</div>
      ))
      registerSlot('project-lms-activities', ({ projectId, isStaff }: any) => (
        <div data-testid="lms-activities-stub" data-is-staff={String(isStaff)}>
          {projectId}
        </div>
      ))
    })
    afterEach(() => {
      registerSlot('project-statistics-extended', null as any)
      registerSlot('project-lms-activities', null as any)
      ;(useSearchParams as jest.Mock).mockImplementation(
        () => new URLSearchParams(),
      )
    })

    const expectNoStaffParts = () => {
      expect(
        screen.queryByTestId('statistics-extended-stub'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('lms-activities-stub'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('generation-modal-stub'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('evaluation-modal-stub'),
      ).not.toBeInTheDocument()
      expect(screen.queryByTestId('billing-card-stub')).not.toBeInTheDocument()
    }

    it.each([
      ['participant', 'share'],
      ['attempted', 'attempted'],
    ])('a %s viewer mounts none of them', async (tier, via) => {
      setup({
        access_tier: tier,
        participant_via: via,
        effective_role: 'ANNOTATOR',
        can_manage_shares: false,
        evaluation_config: null,
        generation_config: null,
      })
      render(
        <ProjectDetailPage
          params={Promise.resolve({ id: 'test-project-123' })}
        />,
      )
      await screen.findByTestId('project-participant-badge')
      // The statistics card itself stays, with the counts the project has.
      expect(screen.getByText('project.statistics.title')).toBeInTheDocument()
      expectNoStaffParts()
    })

    it('a full-tier viewer mounts all of them', async () => {
      setup({ access_tier: 'full', effective_role: 'CONTRIBUTOR' })
      render(
        <ProjectDetailPage
          params={Promise.resolve({ id: 'test-project-123' })}
        />,
      )
      expect(
        await screen.findByTestId('statistics-extended-stub'),
      ).toHaveTextContent('test-project-123')
      expect(screen.getByTestId('lms-activities-stub')).toHaveTextContent(
        'test-project-123',
      )
      expect(screen.getByTestId('lms-activities-stub')).toHaveAttribute(
        'data-is-staff',
        'true',
      )
      expect(screen.getByTestId('generation-modal-stub')).toBeInTheDocument()
      expect(screen.getByTestId('evaluation-modal-stub')).toBeInTheDocument()
      expect(screen.getByTestId('billing-card-stub')).toBeInTheDocument()
    })

    it('an LMS landing (lti_u) keeps the LMS slot for its session guard', async () => {
      ;(useSearchParams as jest.Mock).mockImplementation(
        () => new URLSearchParams('lti_u=teacher-1'),
      )
      setup({
        access_tier: 'participant',
        participant_via: 'share',
        effective_role: 'ANNOTATOR',
        can_manage_shares: false,
        evaluation_config: null,
        generation_config: null,
      })
      render(
        <ProjectDetailPage
          params={Promise.resolve({ id: 'test-project-123' })}
        />,
      )
      // The guard stays, but the slot is told the viewer is not staff, so it
      // must not fetch the resource links.
      expect(await screen.findByTestId('lms-activities-stub')).toHaveAttribute(
        'data-is-staff',
        'false',
      )
      expect(
        screen.queryByTestId('statistics-extended-stub'),
      ).not.toBeInTheDocument()
      expect(
        screen.queryByTestId('generation-modal-stub'),
      ).not.toBeInTheDocument()
    })
  })
})

describe('ProjectDetailPage — header icon editing', () => {
  const setup = (projectOverrides: any, user: any) => {
    ;(useRouter as jest.Mock).mockReturnValue(mockRouter)
    ;(useAuth as jest.Mock).mockReturnValue({ user, currentOrganization: null })
    ;(useI18n as jest.Mock).mockReturnValue({
      t: (k: string, _vars?: Record<string, unknown>) => k,
    })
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
    const updateProject = jest.fn().mockResolvedValue({})
    ;(useProjectStore as jest.Mock).mockReturnValue({
      currentProject: { ...mockProject, ...projectOverrides },
      loading: false,
      fetchProject: jest.fn(),
      updateProject,
      deleteProject: jest.fn().mockResolvedValue({}),
    })
    ;(apiClient.get as jest.Mock).mockResolvedValue({ status: 'ok' })
    jest.spyOn(window, 'addEventListener').mockImplementation(jest.fn())
    jest.spyOn(window, 'removeEventListener').mockImplementation(jest.fn())
    return { updateProject }
  }
  beforeEach(() => jest.clearAllMocks())

  it('contributor creator of an organization project: icon is plain text', async () => {
    // The org's admins run the project; its creator only contributes.
    setup(
      {
        icon: '📚',
        kind: 'exam',
        created_by: 'user-123',
        can_administer: false,
      },
      { ...mockUser, is_superadmin: false, role: 'CONTRIBUTOR' },
    )
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    const icon = await screen.findByTestId('project-header-icon')
    expect(icon.tagName).toBe('SPAN')
  })

  it('creator: icon is a button that opens the picker and PATCHes the choice', async () => {
    const { updateProject } = setup(
      { icon: '📚', kind: 'exam', created_by: 'user-123', organizations: [] },
      { ...mockUser, is_superadmin: false, role: 'ANNOTATOR' },
    )
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    const icon = await screen.findByTestId('project-header-icon')
    expect(icon.tagName).toBe('BUTTON')
    expect(icon).toHaveTextContent('📚')
    expect(icon).toHaveAccessibleName('project.editing.changeIcon')
    fireEvent.click(icon)
    fireEvent.click(await screen.findByTestId('project-icon-🎓'))
    fireEvent.click(screen.getByTestId('project-icon-save'))
    await waitFor(() =>
      expect(updateProject).toHaveBeenCalledWith('test-project-123', {
        icon: '🎓',
      }),
    )
  })

  it('non-creator annotator: icon is plain text', async () => {
    setup(
      { icon: '📚', created_by: 'someone-else' },
      { ...mockUser, id: 'member-1', is_superadmin: false, role: 'ANNOTATOR' },
    )
    const params = Promise.resolve({ id: 'test-project-123' })
    render(<ProjectDetailPage params={params} />)
    const icon = await screen.findByTestId('project-header-icon')
    expect(icon.tagName).toBe('SPAN')
  })
})

describe('ProjectDetailPage — header spacing, activity counts, held exam', () => {
  const student = {
    ...mockUser,
    id: 'student-1',
    role: 'ANNOTATOR',
    is_superadmin: false,
  }
  const setup = (
    projectOverrides: any,
    user: any = mockUser,
    nextTask: () => Promise<unknown> = () =>
      Promise.resolve({ task: { id: 't1' }, remaining: 1 }),
  ) => {
    ;(useRouter as jest.Mock).mockReturnValue(mockRouter)
    ;(useAuth as jest.Mock).mockReturnValue({ user, currentOrganization: null })
    ;(useI18n as jest.Mock).mockReturnValue({
      t: (key: string, vars?: Record<string, unknown>) =>
        vars && 'count' in vars ? `${key}:${vars.count}` : key,
    })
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
      currentProject: { ...mockProject, ...projectOverrides },
      loading: false,
      fetchProject: jest.fn(),
      updateProject: jest.fn().mockResolvedValue({}),
      deleteProject: jest.fn().mockResolvedValue({}),
    })
    ;(apiClient.get as jest.Mock).mockImplementation((url: string) =>
      String(url).endsWith('/next')
        ? nextTask()
        : Promise.resolve({ status: 'ok' }),
    )
    jest.spyOn(window, 'addEventListener').mockImplementation(jest.fn())
    jest.spyOn(window, 'removeEventListener').mockImplementation(jest.fn())
  }
  const renderPage = () =>
    render(
      <ProjectDetailPage
        params={Promise.resolve({ id: 'test-project-123' })}
      />,
    )
  beforeEach(() => jest.clearAllMocks())

  it('without a description there is no empty subtitle row; editors add one from the title row', async () => {
    setup({ description: '' })
    renderPage()
    await screen.findByTestId('project-header-icon')
    expect(screen.queryByTestId('project-description')).not.toBeInTheDocument()
    expect(
      screen.queryByPlaceholderText('project.editing.titlePlaceholder'),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('project-add-description'))
    expect(
      screen.getByPlaceholderText('project.editing.titlePlaceholder'),
    ).toBeInTheDocument()
  })

  it('the icon-only edit buttons next to the title and description have names', async () => {
    setup({ description: 'Zivilrecht I' })
    renderPage()
    await screen.findByTestId('project-description')
    expect(
      screen.getByRole('button', { name: 'project.editing.editTitle' }),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'project.editing.editDescription' }),
    ).toBeInTheDocument()
  })

  it('a project with a description shows it and no add-description button', async () => {
    setup({ description: 'Zivilrecht I' })
    renderPage()
    expect(await screen.findByTestId('project-description')).toHaveTextContent(
      'Zivilrecht I',
    )
    expect(
      screen.queryByTestId('project-add-description'),
    ).not.toBeInTheDocument()
  })

  it('a student never gets the add-description button', async () => {
    setup(
      {
        description: '',
        access_tier: 'participant',
        effective_role: 'ANNOTATOR',
        created_by: 'someone-else',
      },
      student,
    )
    renderPage()
    await screen.findByTestId('project-header-icon')
    expect(
      screen.queryByTestId('project-add-description'),
    ).not.toBeInTheDocument()
  })

  it.each([
    [1, 0, 'project.recentActivity.tasksImportedOne:1'],
    [3, 0, 'project.recentActivity.tasksImported:3'],
  ])(
    '%i task(s) use the matching recent-activity form',
    async (taskCount, annotationCount, expected) => {
      setup({ task_count: taskCount, annotation_count: annotationCount })
      renderPage()
      expect(await screen.findByText(expected)).toBeInTheDocument()
    },
  )

  it.each([
    [1, 'project.recentActivity.annotationsCompletedOne:1'],
    [2, 'project.recentActivity.annotationsCompleted:2'],
  ])(
    '%i annotation(s) use the matching recent-activity form',
    async (annotationCount, expected) => {
      setup({ task_count: 5, annotation_count: annotationCount })
      renderPage()
      expect(await screen.findByText(expected)).toBeInTheDocument()
    },
  )

  it('a held exam (403 exam_not_ready) disables "Annotation starten"', async () => {
    const { EXAM_NOT_READY } = jest.requireActual('@/test-utils/examNotReady')
    setup(
      {
        access_tier: 'participant',
        participant_via: 'org',
        effective_role: 'ANNOTATOR',
        created_by: 'someone-else',
        task_count: 1,
      },
      student,
      () => Promise.reject(EXAM_NOT_READY),
    )
    renderPage()
    const start = await screen.findByTestId('project-start-labeling')
    await waitFor(() => expect(start).toBeDisabled())
    expect(start).toHaveAttribute(
      'title',
      'annotation.examNotReady.description',
    )
    fireEvent.click(start)
    expect(mockRouter.push).not.toHaveBeenCalled()
  })

  it('a released exam keeps "Annotation starten" enabled', async () => {
    setup(
      {
        access_tier: 'participant',
        participant_via: 'org',
        effective_role: 'ANNOTATOR',
        created_by: 'someone-else',
        task_count: 1,
      },
      student,
    )
    renderPage()
    const start = await screen.findByTestId('project-start-labeling')
    await waitFor(() =>
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/test-project-123/next',
      ),
    )
    expect(start).not.toBeDisabled()
    expect(start).not.toHaveAttribute('title')
  })

  it('another /next failure does not disable the start button', async () => {
    setup({ task_count: 1 }, student, () =>
      Promise.reject(
        Object.assign(new Error('boom'), { response: { status: 500 } }),
      ),
    )
    renderPage()
    const start = await screen.findByTestId('project-start-labeling')
    await waitFor(() =>
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/test-project-123/next',
      ),
    )
    expect(start).not.toBeDisabled()
  })
})
