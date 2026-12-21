/**
 * @jest-environment jsdom
 */

import { isMaximumAnnotationsError } from '@/lib/api/errors'
import { projectsAPI } from '@/lib/api/projects'
import { mockToast as mockToastSetup } from '@/test-utils/setupTests'
import { Annotation, Project, Task } from '@/types/labelStudio'
import { act } from '@testing-library/react'
import { useProjectStore } from '../projectStore'

// projectStore now calls module-level toast(msg, type) from @/components/shared/Toast.
// The setupTests global mock dispatches toast() to per-type mocks. Alias them
// under the legacy `toast.success`/`toast.error` shape so existing assertions
// keep working without rewriting every call site.
const toast = {
  success: mockToastSetup.success,
  error: mockToastSetup.error,
  warning: mockToastSetup.warning,
}

// Mock dependencies
jest.mock('@/lib/api/projects')

// Mock translate to return the key (with variable interpolation on the key string)
jest.mock('@/lib/utils/translate', () => ({
  translate: (key: string, vars?: Record<string, any>) => {
    if (vars) {
      return key.replace(/\{(\w+)\}/g, (_, name) =>
        vars[name] !== undefined ? String(vars[name]) : `{${name}}`,
      )
    }
    return key
  },
}))

// Mock i18n context
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    currentLanguage: 'en',
  }),
}))

// Create stable mock functions
const mockProjectsAPI = projectsAPI as jest.Mocked<typeof projectsAPI>
const mockToast = toast as jest.Mocked<typeof toast>

// Helper to create mock projects
const createMockProject = (overrides?: Partial<Project>): Project => ({
  id: '1',
  title: 'Test Project',
  description: 'Test Description',
  created_by: 'user1',
  created_by_name: 'Test User',
  organization_id: 'org1',
  label_config: '<View></View>',
  show_instruction: false,
  show_skip_button: true,
  show_submit_button: true,
  require_comment_on_skip: false,
  require_confirm_before_submit: false,
  enable_empty_annotation: false,
  maximum_annotations: 1,
  min_annotations_to_start_training: 10,
  num_tasks: 10,
  num_annotations: 5,
  is_archived: false,
  created_at: '2025-01-01T00:00:00Z',
  ...overrides,
})

// Helper to create mock tasks
const createMockTask = (overrides?: Partial<Task>): Task => ({
  id: '1',
  project_id: '1',
  data: { text: 'Test task' },
  is_labeled: false,
  total_annotations: 0,
  cancelled_annotations: 0,
  total_predictions: 0,
  created_at: '2025-01-01T00:00:00Z',
  ...overrides,
})

// Helper to create mock annotations
const createMockAnnotation = (overrides?: Partial<Annotation>): Annotation => ({
  id: '1',
  task_id: 1,
  project_id: '1',
  completed_by: 'user1',
  result: [],
  was_cancelled: false,
  ground_truth: false,
  created_at: '2025-01-01T00:00:00Z',
  ...overrides,
})

// The 403 the API sends while an exam's tasks are not released yet.
const examNotReadyError = () =>
  Object.assign(new Error('Exam not released yet'), {
    response: { status: 403, data: { detail: { code: 'exam_not_ready' } } },
  })

describe('ProjectStore', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    // Reset store to initial state
    act(() => {
      useProjectStore.setState({
        projects: [],
        currentProject: null,
        currentTask: null,
        currentTaskPosition: null,
        currentTaskTotal: null,
        loading: false,
        error: null,
        searchQuery: '',
        taskCycle: [],
        currentTaskIndex: 0,
        currentPage: 1,
        pageSize: 50,
        totalProjects: 0,
        totalPages: 0,
        labelConfigVersion: 0,
        lastIsArchived: false,
        lastIncludeAllPrivate: false,
      })
    })
  })

  describe('Store Initialization', () => {
    it('should initialize with correct default state', () => {
      const state = useProjectStore.getState()

      expect(state.projects).toEqual([])
      expect(state.currentProject).toBeNull()
      expect(state.currentTask).toBeNull()
      expect(state.currentTaskPosition).toBeNull()
      expect(state.currentTaskTotal).toBeNull()
      expect(state.loading).toBe(false)
      expect(state.error).toBeNull()
      expect(state.searchQuery).toBe('')
      expect(state.taskCycle).toEqual([])
      expect(state.currentTaskIndex).toBe(0)
      expect(state.currentPage).toBe(1)
      expect(state.pageSize).toBe(50)
      expect(state.totalProjects).toBe(0)
      expect(state.totalPages).toBe(0)
      expect(state.labelConfigVersion).toBe(0)
    })
  })

  describe('fetchProjects', () => {
    it('should fetch projects successfully', async () => {
      const mockProjects = [
        createMockProject({ id: '1', title: 'Project 1' }),
        createMockProject({ id: '2', title: 'Project 2' }),
      ]

      mockProjectsAPI.list.mockResolvedValue({
        items: mockProjects,
        total: 2,
        page: 1,
        page_size: 30,
        pages: 1,
      })

      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      const state = useProjectStore.getState()
      expect(state.projects).toEqual(mockProjects)
      expect(state.totalProjects).toBe(2)
      expect(state.totalPages).toBe(1)
      expect(state.loading).toBe(false)
      expect(state.error).toBeNull()
    })

    it('should handle pagination parameters', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 100,
        page: 2,
        page_size: 50,
        pages: 2,
      })

      await act(async () => {
        await useProjectStore.getState().fetchProjects(2, 50)
      })

      // Omitted filter args resolve to the persisted defaults (false), not
      // undefined — so a bare paginate call never drops the archive scope.
      expect(mockProjectsAPI.list).toHaveBeenCalledWith(
        2,
        50,
        '',
        false,
        false,
        false,
        false,
      )
      const state = useProjectStore.getState()
      expect(state.currentPage).toBe(2)
      expect(state.pageSize).toBe(50)
    })

    it('sends the search only when the projects list passes it', async () => {
      act(() => {
        useProjectStore.setState({ searchQuery: 'test search' })
      })

      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 30,
        pages: 0,
      })

      // Another caller (leaderboard, project picker) fetches every project,
      // whatever the projects page searched for.
      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        50,
        '',
        false,
        false,
        false,
        false,
      )

      await act(async () => {
        await useProjectStore
          .getState()
          .fetchProjects(
            undefined,
            undefined,
            false,
            false,
            false,
            'test search',
          )
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        50,
        'test search',
        false,
        false,
        false,
        false,
      )
    })

    it('keeps the list search when paging', async () => {
      act(() => {
        useProjectStore.setState({ searchQuery: 'test search' })
      })
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 2,
        page_size: 50,
        pages: 2,
      })

      await act(async () => {
        await useProjectStore.getState().setCurrentPage(2)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        2,
        50,
        'test search',
        false,
        false,
        false,
        false,
      )

      await act(async () => {
        await useProjectStore.getState().setPageSize(25)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        25,
        'test search',
        false,
        false,
        false,
        false,
      )
    })

    it('should handle archived filter', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 30,
        pages: 0,
      })

      await act(async () => {
        await useProjectStore.getState().fetchProjects(1, 30, true)
      })

      expect(mockProjectsAPI.list).toHaveBeenCalledWith(
        1,
        30,
        '',
        true,
        false,
        false,
        false,
      )
    })

    it('reuses the last-used archive + visibility filters when omitted (pagination)', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 30,
        pages: 0,
      })

      // First call establishes the filter scope (archived view + superadmin
      // include-all-private).
      await act(async () => {
        await useProjectStore.getState().fetchProjects(1, 30, true, true)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        30,
        '',
        true,
        true,
        false,
        false,
      )

      // A bare paginate call (the setCurrentPage path) must keep that scope
      // instead of dropping isArchived/includeAllPrivate back to undefined.
      await act(async () => {
        await useProjectStore.getState().fetchProjects(2)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        2,
        30,
        '',
        true,
        true,
        false,
        false,
      )
    })

    it('the deleted lens drops the archive filter, survives pagination and is never inherited', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 30,
        pages: 0,
      })

      // The deleted view lists deleted projects whatever their archive state.
      await act(async () => {
        await useProjectStore
          .getState()
          .fetchProjects(1, 30, false, false, true)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        30,
        '',
        undefined,
        false,
        true,
        false,
      )

      // Paging inside the deleted view keeps it.
      await act(async () => {
        await useProjectStore.getState().setCurrentPage(2)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        2,
        30,
        '',
        undefined,
        false,
        true,
        false,
      )
      await act(async () => {
        await useProjectStore.getState().setPageSize(50)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        50,
        '',
        undefined,
        false,
        true,
        false,
      )

      // A plain fetch elsewhere (dashboard, model pickers) must not pull
      // deleted projects into the shared store.
      await act(async () => {
        await useProjectStore.getState().fetchProjects(1, 100)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        100,
        '',
        false,
        false,
        false,
        false,
      )
    })

    it('asks for the locked rows when the list does, keeps them while paging and never passes them on', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 30,
        pages: 0,
      })

      // The projects list asks for what opens later.
      await act(async () => {
        await useProjectStore
          .getState()
          .fetchProjects(1, 30, false, false, false, '', true)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        30,
        '',
        false,
        false,
        false,
        true,
      )

      // Its pagination keeps them.
      await act(async () => {
        await useProjectStore.getState().setCurrentPage(2)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        2,
        30,
        '',
        false,
        false,
        false,
        true,
      )

      // Another caller (pickers) never gets them.
      await act(async () => {
        await useProjectStore.getState().fetchProjects(1, 100)
      })
      expect(mockProjectsAPI.list).toHaveBeenLastCalledWith(
        1,
        100,
        '',
        false,
        false,
        false,
        false,
      )
    })

    it('should handle undefined response gracefully', async () => {
      mockProjectsAPI.list.mockResolvedValue(undefined as any)

      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      const state = useProjectStore.getState()
      expect(state.projects).toEqual([])
      expect(state.totalProjects).toBe(0)
      expect(state.totalPages).toBe(1)
    })

    it('should handle response without items array', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        total: 5,
        pages: 1,
      } as any)

      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      const state = useProjectStore.getState()
      expect(state.projects).toEqual([])
      expect(state.totalProjects).toBe(5)
    })

    it('should handle response with non-array items', async () => {
      mockProjectsAPI.list.mockResolvedValue({
        items: 'not an array' as any,
        total: 5,
        pages: 1,
      } as any)

      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      const state = useProjectStore.getState()
      expect(state.projects).toEqual([])
    })

    it('should handle API errors', async () => {
      mockProjectsAPI.list.mockRejectedValue(new Error('Network error'))

      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('Network error')
      expect(state.loading).toBe(false)
      expect(state.projects).toEqual([])
      expect(mockToast.error).toHaveBeenCalledWith('Network error')
    })

    it('should set loading state correctly', async () => {
      mockProjectsAPI.list.mockImplementation(
        () =>
          new Promise((resolve) =>
            setTimeout(
              () =>
                resolve({
                  items: [],
                  total: 0,
                  page: 1,
                  page_size: 30,
                  pages: 0,
                }),
              100,
            ),
          ),
      )

      const fetchPromise = act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      // Check loading state is true during fetch
      expect(useProjectStore.getState().loading).toBe(true)

      await fetchPromise

      // Check loading state is false after fetch
      expect(useProjectStore.getState().loading).toBe(false)
    })

    it('keeps the newest list when an older request resolves after it', async () => {
      // A page restoring its filters can have a default-scope request and the
      // restored-scope request in flight at once; the older one landing last
      // must not replace the list the filters asked for.
      const resolvers: Array<(value: any) => void> = []
      mockProjectsAPI.list.mockImplementation(
        () => new Promise((resolve) => resolvers.push(resolve)),
      )
      const ownOnly = [createMockProject({ id: '1', title: 'Own' })]
      const allPrivate = [
        createMockProject({ id: '1', title: 'Own' }),
        createMockProject({ id: '2', title: 'Other user private' }),
      ]

      let older!: Promise<void>
      let newer!: Promise<void>
      act(() => {
        older = useProjectStore
          .getState()
          .fetchProjects(undefined, undefined, false, false)
        newer = useProjectStore
          .getState()
          .fetchProjects(undefined, undefined, false, true)
      })

      await act(async () => {
        resolvers[1]({ items: allPrivate, total: 2, page: 1, pages: 1 })
        await newer
      })
      await act(async () => {
        resolvers[0]({ items: ownOnly, total: 1, page: 1, pages: 1 })
        await older
      })

      const state = useProjectStore.getState()
      expect(state.projects).toEqual(allPrivate)
      expect(state.totalProjects).toBe(2)
      expect(state.lastIncludeAllPrivate).toBe(true)
      expect(state.loading).toBe(false)
    })

    it('ignores the failure of a request a newer one replaced', async () => {
      const handlers: Array<{
        resolve: (value: any) => void
        reject: (error: Error) => void
      }> = []
      mockProjectsAPI.list.mockImplementation(
        () =>
          new Promise((resolve, reject) => handlers.push({ resolve, reject })),
      )
      const projects = [createMockProject({ id: '1' })]

      let older!: Promise<void>
      let newer!: Promise<void>
      act(() => {
        older = useProjectStore.getState().fetchProjects()
        newer = useProjectStore.getState().fetchProjects()
      })

      await act(async () => {
        handlers[1].resolve({ items: projects, total: 1, page: 1, pages: 1 })
        await newer
      })
      await act(async () => {
        handlers[0].reject(new Error('stale failure'))
        await older
      })

      const state = useProjectStore.getState()
      expect(state.projects).toEqual(projects)
      expect(state.error).toBeNull()
      expect(mockToast.error).not.toHaveBeenCalledWith('stale failure')
    })
  })

  describe('fetchProject', () => {
    it.each([403, 404])(
      'does not toast a %s: the page shows its own "not found"',
      async (status) => {
        mockProjectsAPI.get.mockRejectedValue(
          Object.assign(new Error('Access denied'), {
            response: { status, data: { detail: 'Access denied' } },
          }),
        )

        await act(async () => {
          await useProjectStore.getState().fetchProject(`denied-${status}`)
        })

        expect(useProjectStore.getState().error).toBe('Access denied')
        expect(toast.error).not.toHaveBeenCalled()
      },
    )

    it('remembers when a project that has not opened yet opens', async () => {
      mockProjectsAPI.get.mockRejectedValue(
        Object.assign(new Error('This project is not open yet.'), {
          response: {
            status: 403,
            data: {
              detail: {
                code: 'project_window_upcoming',
                message: 'This project is not open yet.',
                window_start_at: '2027-01-10T09:00:00+00:00',
                window_end_at: null,
              },
            },
          },
        }),
      )

      await act(async () => {
        await useProjectStore.getState().fetchProject('later')
      })

      expect(useProjectStore.getState().lockedProject).toEqual({
        id: 'later',
        opensAt: '2027-01-10T09:00:00+00:00',
      })
      expect(toast.error).not.toHaveBeenCalled()

      // Any other refusal, or a successful read, forgets it.
      mockProjectsAPI.get.mockRejectedValue(
        Object.assign(new Error('Access denied'), {
          response: { status: 403, data: { detail: 'Access denied' } },
        }),
      )
      await act(async () => {
        await useProjectStore.getState().fetchProject('denied')
      })
      expect(useProjectStore.getState().lockedProject).toBeNull()
    })

    it('still toasts other failures', async () => {
      mockProjectsAPI.get.mockRejectedValue(
        Object.assign(new Error('Server error'), {
          response: { status: 500, data: {} },
        }),
      )

      await act(async () => {
        await useProjectStore.getState().fetchProject('broken')
      })

      expect(toast.error).toHaveBeenCalled()
    })

    it('should fetch single project successfully', async () => {
      const mockProject = createMockProject({ id: '1', title: 'Test Project' })
      mockProjectsAPI.get.mockResolvedValue(mockProject)

      await act(async () => {
        await useProjectStore.getState().fetchProject('1')
      })

      const state = useProjectStore.getState()
      expect(state.currentProject).toEqual(mockProject)
      expect(state.projects).toContainEqual(mockProject)
      expect(state.taskCycle).toEqual([])
      expect(state.currentTaskIndex).toBe(0)
    })

    it('should update existing project in list', async () => {
      const existingProject = createMockProject({ id: '1', title: 'Old Title' })
      act(() => {
        useProjectStore.setState({ projects: [existingProject] })
      })

      const updatedProject = createMockProject({ id: '1', title: 'New Title' })
      mockProjectsAPI.get.mockResolvedValue(updatedProject)

      await act(async () => {
        await useProjectStore.getState().fetchProject('1')
      })

      const state = useProjectStore.getState()
      expect(state.projects).toHaveLength(1)
      expect(state.projects[0].title).toBe('New Title')
    })

    it('should add new project to list if not exists', async () => {
      const existingProject = createMockProject({ id: '1' })
      act(() => {
        useProjectStore.setState({ projects: [existingProject] })
      })

      const newProject = createMockProject({ id: '2', title: 'New Project' })
      mockProjectsAPI.get.mockResolvedValue(newProject)

      await act(async () => {
        await useProjectStore.getState().fetchProject('2')
      })

      const state = useProjectStore.getState()
      expect(state.projects).toHaveLength(2)
      expect(state.projects).toContainEqual(newProject)
    })

    it('should handle fetch errors', async () => {
      mockProjectsAPI.get.mockRejectedValue(new Error('Project not found'))

      await act(async () => {
        await useProjectStore.getState().fetchProject('999')
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('Project not found')
      expect(mockToast.error).toHaveBeenCalledWith('Project not found')
    })

    it('shares one request per project while it is in flight', async () => {
      const project = createMockProject({ id: '5', title: 'Shared' })
      let resolve: (p: Project) => void = () => {}
      mockProjectsAPI.get.mockClear()
      mockProjectsAPI.get.mockReturnValue(
        new Promise<Project>((r) => {
          resolve = r
        }),
      )

      const store = useProjectStore.getState()
      const first = store.fetchProject('5')
      const second = store.fetchProject('5', { shared: true })
      expect(second).toBe(first)
      expect(mockProjectsAPI.get).toHaveBeenCalledTimes(1)

      await act(async () => {
        resolve(project)
        await first
      })
      await expect(second).resolves.toEqual(project)

      // Once settled, the next read goes to the server again.
      mockProjectsAPI.get.mockResolvedValue(project)
      await act(async () => {
        await useProjectStore.getState().fetchProject('5')
      })
      expect(mockProjectsAPI.get).toHaveBeenCalledTimes(2)
    })

    it('reads anew after a write instead of joining an earlier read', async () => {
      const before = createMockProject({ id: '8', title: 'Before save' })
      const after = createMockProject({ id: '8', title: 'After save' })
      let resolveBefore: (p: Project) => void = () => {}
      let resolveAfter: (p: Project) => void = () => {}
      mockProjectsAPI.get.mockClear()
      mockProjectsAPI.get
        .mockReturnValueOnce(
          new Promise<Project>((r) => {
            resolveBefore = r
          }),
        )
        .mockReturnValueOnce(
          new Promise<Project>((r) => {
            resolveAfter = r
          }),
        )

      const store = useProjectStore.getState()
      const mountRead = store.fetchProject('8', { shared: true })
      const refresh = store.fetchProject('8')
      expect(refresh).not.toBe(mountRead)
      expect(mockProjectsAPI.get).toHaveBeenCalledTimes(2)

      await act(async () => {
        resolveAfter(after)
        await refresh
      })
      await expect(refresh).resolves.toEqual(after)
      expect(useProjectStore.getState().currentProject?.title).toBe(
        'After save',
      )

      // The earlier read lands last and must not undo the refresh.
      await act(async () => {
        resolveBefore(before)
        await mountRead
      })
      expect(useProjectStore.getState().currentProject?.title).toBe(
        'After save',
      )
    })

    it('keeps requests for different projects apart and frees a failed one', async () => {
      mockProjectsAPI.get.mockClear()
      mockProjectsAPI.get.mockRejectedValueOnce(new Error('boom'))
      mockProjectsAPI.get.mockResolvedValueOnce(createMockProject({ id: '7' }))

      const store = useProjectStore.getState()
      const failed = store.fetchProject('6')
      const other = store.fetchProject('7')
      expect(other).not.toBe(failed)

      await act(async () => {
        await expect(failed).resolves.toBeNull()
        await other
      })
      expect(mockProjectsAPI.get).toHaveBeenCalledTimes(2)

      mockProjectsAPI.get.mockResolvedValue(createMockProject({ id: '6' }))
      await act(async () => {
        await useProjectStore.getState().fetchProject('6')
      })
      expect(mockProjectsAPI.get).toHaveBeenCalledTimes(3)
    })
  })

  describe('createProject', () => {
    it('should create project successfully', async () => {
      const projectData = {
        title: 'New Project',
        description: 'New Description',
        label_config: '<View></View>',
      }
      const createdProject = createMockProject(projectData)
      mockProjectsAPI.create.mockResolvedValue(createdProject)

      let result: Project | undefined
      await act(async () => {
        result = await useProjectStore.getState().createProject(projectData)
      })

      expect(result).toEqual(createdProject)
      const state = useProjectStore.getState()
      expect(state.projects).toContainEqual(createdProject)
      expect(state.currentProject).toEqual(createdProject)
      expect(mockToast.success).toHaveBeenCalledWith('store.project.created')
    })

    it('should handle creation errors', async () => {
      mockProjectsAPI.create.mockRejectedValue(new Error('Creation failed'))

      await expect(
        act(async () => {
          await useProjectStore.getState().createProject({ title: 'Test' })
        }),
      ).rejects.toThrow('Creation failed')

      const state = useProjectStore.getState()
      expect(state.error).toBe('Creation failed')
      expect(mockToast.error).toHaveBeenCalledWith('Creation failed')
    })
  })

  describe('updateProject', () => {
    it('should update project successfully', async () => {
      const existingProject = createMockProject({ id: '1', title: 'Old Title' })
      act(() => {
        useProjectStore.setState({
          projects: [existingProject],
          currentProject: existingProject,
        })
      })

      const updatedProject = createMockProject({ id: '1', title: 'New Title' })
      mockProjectsAPI.update.mockResolvedValue(updatedProject)

      await act(async () => {
        await useProjectStore
          .getState()
          .updateProject('1', { title: 'New Title' })
      })

      const state = useProjectStore.getState()
      expect(state.projects[0].title).toBe('New Title')
      expect(state.currentProject?.title).toBe('New Title')
      // The caller confirms the save once; the store adds no second toast.
      expect(mockToast.success).not.toHaveBeenCalled()
    })

    it('should increment label config version when label_config changes', async () => {
      const existingProject = createMockProject({ id: '1' })
      act(() => {
        useProjectStore.setState({
          projects: [existingProject],
          labelConfigVersion: 5,
        })
      })

      mockProjectsAPI.update.mockResolvedValue(existingProject)

      await act(async () => {
        await useProjectStore.getState().updateProject('1', {
          label_config: '<View>New</View>',
        })
      })

      const state = useProjectStore.getState()
      expect(state.labelConfigVersion).toBe(6)
    })

    it('should not increment version when other fields change', async () => {
      const existingProject = createMockProject({ id: '1' })
      act(() => {
        useProjectStore.setState({
          projects: [existingProject],
          labelConfigVersion: 5,
        })
      })

      mockProjectsAPI.update.mockResolvedValue(existingProject)

      await act(async () => {
        await useProjectStore
          .getState()
          .updateProject('1', { title: 'New Title' })
      })

      const state = useProjectStore.getState()
      expect(state.labelConfigVersion).toBe(5)
    })

    it('should rethrow update errors without toasting (callers own the toast)', async () => {
      mockProjectsAPI.update.mockRejectedValue(new Error('Update failed'))

      await act(async () => {
        await expect(
          useProjectStore.getState().updateProject('1', { title: 'New' }),
        ).rejects.toThrow('Update failed')
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('Update failed')
      // Issue #289: the store rethrows so card savers can keep their edit
      // state; the specific error toast is the caller's responsibility.
      expect(mockToast.error).not.toHaveBeenCalled()
    })
  })

  describe('selectProject', () => {
    it('should select existing project', () => {
      const project1 = createMockProject({ id: '1', title: 'Project 1' })
      const project2 = createMockProject({ id: '2', title: 'Project 2' })

      act(() => {
        useProjectStore.setState({ projects: [project1, project2] })
        useProjectStore.getState().selectProject('2')
      })

      const state = useProjectStore.getState()
      expect(state.currentProject).toEqual(project2)
    })

    it('should set null for non-existent project', () => {
      act(() => {
        useProjectStore.setState({ projects: [] })
        useProjectStore.getState().selectProject('999')
      })

      const state = useProjectStore.getState()
      expect(state.currentProject).toBeNull()
    })
  })

  describe('archiveProject', () => {
    it('should archive project', async () => {
      const project = createMockProject({ id: '1', is_archived: false })
      const archivedProject = createMockProject({ id: '1', is_archived: true })

      act(() => {
        useProjectStore.setState({ projects: [project] })
      })

      mockProjectsAPI.update.mockResolvedValue(archivedProject)

      await act(async () => {
        await useProjectStore.getState().archiveProject('1')
      })

      expect(mockProjectsAPI.update).toHaveBeenCalledWith('1', {
        is_archived: true,
      })
    })

    it('should unarchive project', async () => {
      const project = createMockProject({ id: '1', is_archived: true })
      const unarchivedProject = createMockProject({
        id: '1',
        is_archived: false,
      })

      act(() => {
        useProjectStore.setState({ projects: [project] })
      })

      mockProjectsAPI.update.mockResolvedValue(unarchivedProject)

      // Access unarchiveProject directly from the store
      await act(async () => {
        await (useProjectStore.getState() as any).unarchiveProject('1')
      })

      expect(mockProjectsAPI.update).toHaveBeenCalledWith('1', {
        is_archived: false,
      })
    })

    it('should swallow update failures and toast (no-throw contract)', async () => {
      mockProjectsAPI.update.mockRejectedValue(new Error('Archive failed'))

      // updateProject rethrows (issue #289), but archiveProject keeps its
      // historical no-throw contract and surfaces the error itself.
      await act(async () => {
        await expect(
          useProjectStore.getState().archiveProject('1'),
        ).resolves.toBeUndefined()
      })

      expect(mockToast.error).toHaveBeenCalledWith('Archive failed')
    })

    it('should swallow non-Error unarchive failures with the fallback message', async () => {
      mockProjectsAPI.update.mockRejectedValue('nope')

      await act(async () => {
        await expect(
          (useProjectStore.getState() as any).unarchiveProject('1'),
        ).resolves.toBeUndefined()
      })

      expect(mockToast.error).toHaveBeenCalledWith('store.project.updateFailed')
    })
  })

  describe('deleteProject', () => {
    it('should delete project successfully', async () => {
      const project = createMockProject({ id: '1' })
      act(() => {
        useProjectStore.setState({ projects: [project] })
      })

      mockProjectsAPI.delete.mockResolvedValue(undefined)

      await act(async () => {
        await useProjectStore.getState().deleteProject('1')
      })

      const state = useProjectStore.getState()
      expect(state.projects).toHaveLength(0)
      expect(mockToast.success).toHaveBeenCalledWith('store.project.deleted')
    })

    it('should clear current project if deleted', async () => {
      const project = createMockProject({ id: '1' })
      act(() => {
        useProjectStore.setState({
          projects: [project],
          currentProject: project,
        })
      })

      mockProjectsAPI.delete.mockResolvedValue(undefined)

      await act(async () => {
        await useProjectStore.getState().deleteProject('1')
      })

      const state = useProjectStore.getState()
      expect(state.currentProject).toBeNull()
    })

    it('should handle deletion errors', async () => {
      mockProjectsAPI.delete.mockRejectedValue(new Error('Delete failed'))

      await act(async () => {
        await useProjectStore.getState().deleteProject('1')
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('Delete failed')
      expect(mockToast.error).toHaveBeenCalledWith('Delete failed')
    })
  })

  describe('fetchProjectTasks', () => {
    it('should fetch all tasks with pagination', async () => {
      const tasks1 = Array.from({ length: 100 }, (_, i) =>
        createMockTask({ id: `${i + 1}`, project_id: '1' }),
      )
      const tasks2 = Array.from({ length: 50 }, (_, i) =>
        createMockTask({ id: `${i + 101}`, project_id: '1' }),
      )

      mockProjectsAPI.getTasks
        .mockResolvedValueOnce(tasks1)
        .mockResolvedValueOnce(tasks2)

      let result: Task[] = []
      await act(async () => {
        result = await useProjectStore.getState().fetchProjectTasks('1')
      })

      expect(result).toHaveLength(150)
      expect(mockProjectsAPI.getTasks).toHaveBeenCalledTimes(2)
    })

    it('should handle empty task list', async () => {
      mockProjectsAPI.getTasks.mockResolvedValue([])

      let result: Task[] = []
      await act(async () => {
        result = await useProjectStore.getState().fetchProjectTasks('1')
      })

      expect(result).toEqual([])
    })

    it('should handle fetch errors', async () => {
      mockProjectsAPI.getTasks.mockRejectedValue(new Error('Fetch failed'))

      let result: Task[] = []
      await act(async () => {
        result = await useProjectStore.getState().fetchProjectTasks('1')
      })

      expect(result).toEqual([])
      const state = useProjectStore.getState()
      expect(state.error).toBe('Fetch failed')
      expect(mockToast.error).toHaveBeenCalledWith('Fetch failed')
    })

    it('marks the project as not released instead of failing while the exam is closed', async () => {
      mockProjectsAPI.getTasks.mockRejectedValue(examNotReadyError())

      let result: Task[] | null = null
      await act(async () => {
        result = await useProjectStore.getState().fetchProjectTasks('exam-1')
      })

      expect(result).toEqual([])
      const state = useProjectStore.getState()
      expect(state.examNotReadyProjectId).toBe('exam-1')
      expect(state.error).toBeNull()
      expect(state.loading).toBe(false)
      expect(mockToast.error).not.toHaveBeenCalled()
    })

    it('treats a plain 403 as an error, not as a closed exam', async () => {
      mockProjectsAPI.getTasks.mockRejectedValue(
        Object.assign(new Error('Forbidden'), {
          response: { status: 403, data: { detail: 'Forbidden' } },
        }),
      )

      await act(async () => {
        await useProjectStore.getState().fetchProjectTasks('1')
      })

      const state = useProjectStore.getState()
      expect(state.examNotReadyProjectId).toBeNull()
      expect(state.error).toBe('Forbidden')
      expect(mockToast.error).toHaveBeenCalledWith('Forbidden')
    })

    it('clears an earlier not-released mark once the tasks load', async () => {
      act(() => {
        useProjectStore.setState({ examNotReadyProjectId: '1' })
      })
      mockProjectsAPI.getTasks.mockResolvedValue([createMockTask()])

      await act(async () => {
        await useProjectStore.getState().fetchProjectTasks('1')
      })

      expect(useProjectStore.getState().examNotReadyProjectId).toBeNull()
    })
  })

  describe('getNextTask', () => {
    it('does not ask the server for the next task while the exam is closed', async () => {
      mockProjectsAPI.getTasks.mockRejectedValue(examNotReadyError())

      let result: Task | null = createMockTask()
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('exam-1')
      })

      expect(result).toBeNull()
      expect(mockProjectsAPI.getNextTask).not.toHaveBeenCalled()
      const state = useProjectStore.getState()
      expect(state.examNotReadyProjectId).toBe('exam-1')
      expect(state.error).toBeNull()
      expect(mockToast.error).not.toHaveBeenCalled()
      expect(mockToastSetup.info).not.toHaveBeenCalled()
    })

    it('marks the project as not released when /next refuses for a closed exam', async () => {
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'exam-2',
            assignment_mode: 'auto',
          }),
        })
      })
      mockProjectsAPI.getNextTask.mockRejectedValue(examNotReadyError())

      let result: Task | null = createMockTask()
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('exam-2')
      })

      expect(result).toBeNull()
      expect(mockProjectsAPI.getTasks).not.toHaveBeenCalled()
      const state = useProjectStore.getState()
      expect(state.examNotReadyProjectId).toBe('exam-2')
      expect(state.error).toBeNull()
      expect(state.loading).toBe(false)
      expect(mockToast.error).not.toHaveBeenCalled()
    })

    it('should load task cycle and return first task', async () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]

      mockProjectsAPI.getTasks.mockResolvedValue(tasks)

      let result: Task | null = null
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('1')
      })

      const state = useProjectStore.getState()
      expect(result).toEqual(tasks[0])
      expect(state.taskCycle).toEqual(tasks)
      expect(state.currentTaskIndex).toBe(0)
      expect(state.currentTask).toEqual(tasks[0])
      expect(state.currentTaskPosition).toBe(1)
      expect(state.currentTaskTotal).toBe(3)
    })

    it('should use existing task cycle', async () => {
      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 1,
        })
      })

      let result: Task | null = null
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('1')
      })

      expect(result).toEqual(tasks[1])
      expect(mockProjectsAPI.getTasks).not.toHaveBeenCalled()
    })

    it('should fallback to API if no tasks in cycle', async () => {
      mockProjectsAPI.getTasks.mockResolvedValue([])
      mockProjectsAPI.getNextTask.mockResolvedValue({
        task: createMockTask({ id: '1' }),
        remaining: 5,
        current_position: 1,
        total_tasks: 5,
      })

      let result: Task | null = null
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('1')
      })

      expect(result).toBeTruthy()
      expect(mockProjectsAPI.getNextTask).toHaveBeenCalled()
    })

    it('should handle no tasks available', async () => {
      mockProjectsAPI.getTasks.mockResolvedValue([])
      mockProjectsAPI.getNextTask.mockResolvedValue({
        task: null,
        remaining: 0,
      })

      let result: Task | null = null
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('1')
      })

      expect(result).toBeNull()
      expect(mockToastSetup.info).toHaveBeenCalledWith(
        'store.project.noMoreTasks',
      )
    })

    it('should handle errors', async () => {
      mockProjectsAPI.getTasks.mockRejectedValue(new Error('Task fetch failed'))

      let result: Task | null = null
      await act(async () => {
        result = await useProjectStore.getState().getNextTask('1')
      })

      expect(result).toBeNull()
      expect(mockToast.error).toHaveBeenCalledWith('Task fetch failed')
    })
  })

  describe('setTaskByIndex', () => {
    it('should set task by valid index', () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]

      act(() => {
        useProjectStore.setState({ taskCycle: tasks, currentTaskIndex: 0 })
        useProjectStore.getState().setTaskByIndex(2)
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(2)
      expect(state.currentTask).toEqual(tasks[2])
      expect(state.currentTaskPosition).toBe(3)
    })

    it('should not change state for invalid index', () => {
      const tasks = [createMockTask({ id: '1' })]

      act(() => {
        useProjectStore.setState({ taskCycle: tasks, currentTaskIndex: 0 })
        useProjectStore.getState().setTaskByIndex(5)
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0)
    })

    it('should handle negative index', () => {
      const tasks = [createMockTask({ id: '1' })]

      act(() => {
        useProjectStore.setState({ taskCycle: tasks, currentTaskIndex: 0 })
        useProjectStore.getState().setTaskByIndex(-1)
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0)
    })
  })

  describe('advanceToNextTask', () => {
    it('should advance to next task', () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
        })
        useProjectStore.getState().advanceToNextTask()
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(1)
      expect(state.currentTask).toEqual(tasks[1])
      expect(state.currentTaskPosition).toBe(2)
    })

    it('should wrap around to first task', () => {
      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 1,
        })
        useProjectStore.getState().advanceToNextTask()
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0)
      expect(state.currentTask).toEqual(tasks[0])
      expect(mockToastSetup.info).toHaveBeenCalledWith(
        'store.project.allTasksCompletedRestart',
      )
    })

    it('should handle empty task cycle', () => {
      act(() => {
        useProjectStore.setState({ taskCycle: [], currentTaskIndex: 0 })
        useProjectStore.getState().advanceToNextTask()
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0)
    })
  })

  describe('importData', () => {
    it('should import data successfully', async () => {
      const importData = [{ text: 'Task 1' }, { text: 'Task 2' }]
      // Async job flow: the store serializes the envelope to a File, uploads it
      // and polls the nested-import job to completion.
      mockProjectsAPI.runNestedImportJob.mockResolvedValue({
        job_id: 'job-1',
        status: 'completed',
        result: { created_tasks: 2 },
      } as any)

      const project = createMockProject({ id: '1' })
      mockProjectsAPI.get.mockResolvedValue(project)

      act(() => {
        useProjectStore.setState({ currentProject: project })
      })

      await act(async () => {
        await useProjectStore.getState().importData('1', importData)
      })

      expect(mockProjectsAPI.runNestedImportJob).toHaveBeenCalledWith(
        '1',
        expect.any(File),
      )
      expect(mockToast.success).toHaveBeenCalledWith('store.project.imported')
      expect(mockProjectsAPI.get).toHaveBeenCalledWith('1')
    })

    it('warns when task schedules of the file were not applied', async () => {
      // task_schedules off for the importer: the tasks inherit the
      // project's window and limit, and the job result names them.
      mockProjectsAPI.runNestedImportJob.mockResolvedValue({
        job_id: 'job-2',
        status: 'completed',
        result: {
          created_tasks: 2,
          skipped_task_schedules: [
            { source_task_id: 't1', title: 'Klausur 1' },
            { source_task_id: 't2', title: 'Klausur 2' },
          ],
        },
      } as any)
      mockProjectsAPI.get.mockResolvedValue(createMockProject({ id: '1' }))
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ id: '1' }),
        })
      })

      await act(async () => {
        await useProjectStore.getState().importData('1', [{ text: 'a' }])
      })

      expect(mockToast.warning).toHaveBeenCalledWith(
        'projects.list.importSkippedTaskSchedules',
      )
    })

    it('says nothing was added when the project already imported the data', async () => {
      mockProjectsAPI.runNestedImportJob.mockResolvedValue({
        job_id: 'job-3',
        status: 'completed',
        duplicate_of_job_id: 'job-1',
        result: { project_id: '1', no_op: true },
      } as any)
      mockProjectsAPI.get.mockResolvedValue(createMockProject({ id: '1' }))
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ id: '1' }),
        })
      })

      await act(async () => {
        await useProjectStore.getState().importData('1', [{ text: 'Task 1' }])
      })

      expect(mockToastSetup.info).toHaveBeenCalledWith(
        'store.project.alreadyImported',
      )
      expect(mockToast.success).not.toHaveBeenCalledWith(
        'store.project.imported',
      )
    })

    it('should refresh projects list if not current project', async () => {
      mockProjectsAPI.runNestedImportJob.mockResolvedValue({
        job_id: 'job-2',
        status: 'completed',
        result: { created_tasks: 1 },
      } as any)

      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 30,
        pages: 0,
      })

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ id: '1' }),
        })
      })

      await act(async () => {
        await useProjectStore.getState().importData('2', [])
      })

      expect(mockProjectsAPI.list).toHaveBeenCalled()
    })

    it('should handle import errors', async () => {
      mockProjectsAPI.runNestedImportJob.mockRejectedValue(
        new Error('Import failed'),
      )

      await act(async () => {
        await useProjectStore.getState().importData('1', [])
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('Import failed')
      expect(mockToast.error).toHaveBeenCalledWith('Import failed')
    })
  })

  describe('createAnnotationInternal', () => {
    it('should create annotation without advancing when skipAdvance is true', async () => {
      const annotation = createMockAnnotation()
      mockProjectsAPI.createAnnotation.mockResolvedValue(annotation)

      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]
      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().createAnnotationInternal('1', {}, true)
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0) // Should not advance
    })

    it('should auto-advance when skipAdvance is false', async () => {
      const annotation = createMockAnnotation()
      mockProjectsAPI.createAnnotation.mockResolvedValue(annotation)

      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]
      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore
          .getState()
          .createAnnotationInternal('1', {}, false)
      })

      // Task should be removed from cycle, index stays at 0 (now pointing to task 2)
      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0)
      expect(state.taskCycle).toHaveLength(1)
      expect(state.currentTask?.id).toBe('2')
    })

    it('pulls the next task in auto mode and ends the queue when none is left', async () => {
      mockProjectsAPI.createAnnotation.mockResolvedValue(createMockAnnotation())
      mockProjectsAPI.getNextTask.mockResolvedValue({ task: null })
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            assignment_mode: 'auto',
          }),
          currentTask: createMockTask({ id: '1' }),
          allTasksCompleted: false,
        })
      })

      await act(async () => {
        await useProjectStore
          .getState()
          .createAnnotationInternal('1', {}, false)
      })

      expect(mockProjectsAPI.getNextTask).toHaveBeenCalledWith('p1')
      expect(useProjectStore.getState().allTasksCompleted).toBe(true)
    })
  })

  describe('leaveFullTask', () => {
    it('pulls the next task in auto mode', async () => {
      const next = createMockTask({ id: '2' })
      mockProjectsAPI.getNextTask.mockResolvedValue({ task: next })
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            assignment_mode: 'auto',
          }),
          currentTask: createMockTask({ id: '1' }),
          allTasksCompleted: false,
        })
      })
      await act(async () => {
        await useProjectStore.getState().leaveFullTask()
      })
      expect(mockProjectsAPI.getNextTask).toHaveBeenCalledWith('p1')
      expect(useProjectStore.getState().allTasksCompleted).toBe(false)
    })

    it('ends an auto-mode queue when no task is left', async () => {
      mockProjectsAPI.getNextTask.mockResolvedValue({ task: null })
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            assignment_mode: 'auto',
          }),
          currentTask: createMockTask({ id: '1' }),
          allTasksCompleted: false,
        })
      })
      await act(async () => {
        await useProjectStore.getState().leaveFullTask()
      })
      expect(useProjectStore.getState().allTasksCompleted).toBe(true)
    })

    it('drops the current task from an open-mode cycle', async () => {
      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ assignment_mode: 'open' }),
          currentTask: tasks[0],
          taskCycle: tasks,
          currentTaskIndex: 0,
        })
      })
      await act(async () => {
        await useProjectStore.getState().leaveFullTask()
      })
      const state = useProjectStore.getState()
      expect(state.taskCycle.map((t) => t.id)).toEqual(['2'])
      expect(state.currentTask?.id).toBe('2')
    })

    it('ends the queue when the full task was the last one', async () => {
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ assignment_mode: 'open' }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })
      await act(async () => {
        await useProjectStore.getState().leaveFullTask()
      })
      const state = useProjectStore.getState()
      expect(state.currentTask).toBeNull()
      expect(state.allTasksCompleted).toBe(true)
    })

    it('recognises the refusal by its message', () => {
      expect(
        isMaximumAnnotationsError(
          new Error(
            'Maximum annotations limit reached (1). Cannot add more annotations to this task.',
          ),
        ),
      ).toBe(true)
      expect(isMaximumAnnotationsError(new Error('nope'))).toBe(false)
      expect(
        isMaximumAnnotationsError('Maximum annotations limit reached'),
      ).toBe(false)
    })
  })

  describe('skipTask', () => {
    it('should skip task and advance', async () => {
      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]
      const project = createMockProject({ id: '1' })

      mockProjectsAPI.getNextTask.mockResolvedValue({
        task: tasks[1],
        remaining: 1,
      })

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
          currentProject: project,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      expect(mockToastSetup.info).toHaveBeenCalledWith(
        'store.project.taskSkipped',
      )
    })

    it('should handle missing current task', async () => {
      act(() => {
        useProjectStore.setState({
          currentTask: null,
          currentProject: createMockProject(),
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      // Should not throw error
      expect(mockToastSetup.info).not.toHaveBeenCalledWith(
        'store.project.taskSkipped',
      )
    })

    it('should handle missing current project', async () => {
      act(() => {
        useProjectStore.setState({
          currentTask: createMockTask({ id: '1' }),
          currentProject: null,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      // Should not throw error and not call toast
      expect(mockToastSetup.info).not.toHaveBeenCalledWith(
        'store.project.taskSkipped',
      )
    })

    it('should remove task from cycle when skip_queue is requeue_for_others', async () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]
      const project = createMockProject({
        id: '1',
        skip_queue: 'requeue_for_others',
      })

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
          currentProject: project,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      const state = useProjectStore.getState()
      // Task '1' should be removed from cycle
      expect(state.taskCycle).toHaveLength(2)
      expect(state.taskCycle.map((t) => t.id)).toEqual(['2', '3'])
      // Should now be on task '2' (index 0 in updated cycle)
      expect(state.currentTask?.id).toBe('2')
      expect(state.currentTaskIndex).toBe(0)
    })

    it('should remove task from cycle when skip_queue is ignore_skipped', async () => {
      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]
      const project = createMockProject({
        id: '1',
        skip_queue: 'ignore_skipped',
      })

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
          currentProject: project,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      const state = useProjectStore.getState()
      expect(state.taskCycle).toHaveLength(1)
      expect(state.currentTask?.id).toBe('2')
    })

    it('should keep task in cycle when skip_queue is requeue_for_me', async () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]
      const project = createMockProject({
        id: '1',
        skip_queue: 'requeue_for_me',
      })

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
          currentProject: project,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      const state = useProjectStore.getState()
      // Task '1' should still be in cycle
      expect(state.taskCycle).toHaveLength(3)
      // Should advance to task '2'
      expect(state.currentTask?.id).toBe('2')
      expect(state.currentTaskIndex).toBe(1)
    })

    it('should set allTasksCompleted when last task is skipped with requeue_for_others', async () => {
      const tasks = [createMockTask({ id: '1' })]
      const project = createMockProject({
        id: '1',
        skip_queue: 'requeue_for_others',
      })

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
          currentProject: project,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      const state = useProjectStore.getState()
      expect(state.taskCycle).toHaveLength(0)
      expect(state.currentTask).toBeNull()
      expect(state.allTasksCompleted).toBe(true)
    })

    it('should default to requeue_for_others when skip_queue is undefined', async () => {
      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]
      // Project without skip_queue set (legacy/default)
      const project = createMockProject({ id: '1' })

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 0,
          currentTask: tasks[0],
          currentProject: project,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      const state = useProjectStore.getState()
      // Should remove task (default behavior = requeue_for_others)
      expect(state.taskCycle).toHaveLength(1)
      expect(state.currentTask?.id).toBe('2')
    })
  })

  describe('UI Actions', () => {
    describe('setSearchQuery', () => {
      it('should update search query and reset page', () => {
        act(() => {
          useProjectStore.setState({ currentPage: 5 })
          useProjectStore.getState().setSearchQuery('test search')
        })

        const state = useProjectStore.getState()
        expect(state.searchQuery).toBe('test search')
        expect(state.currentPage).toBe(1)
      })
    })

    describe('setCurrentPage', () => {
      it('should update page and fetch projects', async () => {
        mockProjectsAPI.list.mockResolvedValue({
          items: [],
          total: 0,
          page: 2,
          page_size: 30,
          pages: 1,
        })

        await act(async () => {
          await useProjectStore.getState().setCurrentPage(2)
        })

        const state = useProjectStore.getState()
        expect(state.currentPage).toBe(2)
        // Pagination preserves the persisted archive/visibility filters (default
        // false) instead of dropping them to undefined.
        expect(mockProjectsAPI.list).toHaveBeenCalledWith(
          2,
          50,
          '',
          false,
          false,
          false,
          false,
        )
      })
    })

    describe('setPageSize', () => {
      it('should update page size and reset to page 1', async () => {
        mockProjectsAPI.list.mockResolvedValue({
          items: [],
          total: 0,
          page: 1,
          page_size: 50,
          pages: 1,
        })

        act(() => {
          useProjectStore.setState({ currentPage: 5 })
        })

        await act(async () => {
          await useProjectStore.getState().setPageSize(50)
        })

        const state = useProjectStore.getState()
        expect(state.pageSize).toBe(50)
        expect(state.currentPage).toBe(1)
        expect(mockProjectsAPI.list).toHaveBeenCalledWith(
          1,
          50,
          '',
          false,
          false,
          false,
          false,
        )
      })
    })

    describe('clearError', () => {
      it('should clear error state', () => {
        act(() => {
          useProjectStore.setState({ error: 'Some error' })
          useProjectStore.getState().clearError()
        })

        const state = useProjectStore.getState()
        expect(state.error).toBeNull()
      })
    })
  })

  describe('State Reset and Cleanup', () => {
    it('should clear task cycle when fetching new project', async () => {
      const tasks = [createMockTask({ id: '1' })]
      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 5,
        })
      })

      mockProjectsAPI.get.mockResolvedValue(createMockProject({ id: '2' }))

      await act(async () => {
        await useProjectStore.getState().fetchProject('2')
      })

      const state = useProjectStore.getState()
      expect(state.taskCycle).toEqual([])
      expect(state.currentTaskIndex).toBe(0)
    })
  })

  describe('Edge Cases', () => {
    it('should handle concurrent fetchProjects calls', async () => {
      mockProjectsAPI.list.mockImplementation(
        () =>
          new Promise((resolve) =>
            setTimeout(
              () =>
                resolve({
                  items: [createMockProject()],
                  total: 1,
                  page: 1,
                  page_size: 30,
                  pages: 1,
                }),
              50,
            ),
          ),
      )

      await act(async () => {
        await Promise.all([
          useProjectStore.getState().fetchProjects(),
          useProjectStore.getState().fetchProjects(),
        ])
      })

      // Should handle gracefully without crashing
      const state = useProjectStore.getState()
      expect(state.projects).toBeDefined()
    })

    it('should handle rapid task advancement', () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]

      act(() => {
        useProjectStore.setState({ taskCycle: tasks, currentTaskIndex: 0 })
        useProjectStore.getState().advanceToNextTask()
        useProjectStore.getState().advanceToNextTask()
        useProjectStore.getState().advanceToNextTask()
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskIndex).toBe(0) // Wrapped around
    })

    it('should handle non-Error thrown objects', async () => {
      mockProjectsAPI.list.mockRejectedValue('String error')

      await act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('store.project.fetchFailed')
    })

    it('should handle null currentProject on delete', async () => {
      mockProjectsAPI.delete.mockResolvedValue(undefined)

      act(() => {
        useProjectStore.setState({ currentProject: null })
      })

      await act(async () => {
        await useProjectStore.getState().deleteProject('1')
      })

      // Should not crash
      const state = useProjectStore.getState()
      expect(state.currentProject).toBeNull()
    })
  })

  describe('Concurrent Operations', () => {
    it('should handle concurrent project updates', async () => {
      const project = createMockProject({ id: '1' })
      act(() => {
        useProjectStore.setState({ projects: [project] })
      })

      mockProjectsAPI.update.mockResolvedValue(project)

      await act(async () => {
        await Promise.all([
          useProjectStore.getState().updateProject('1', { title: 'Title 1' }),
          useProjectStore
            .getState()
            .updateProject('1', { description: 'Desc 1' }),
        ])
      })

      // Should complete without errors
      expect(mockProjectsAPI.update).toHaveBeenCalledTimes(2)
    })

    it('should handle concurrent task fetching', async () => {
      mockProjectsAPI.getTasks.mockResolvedValue([createMockTask()])

      await act(async () => {
        await Promise.all([
          useProjectStore.getState().fetchProjectTasks('1'),
          useProjectStore.getState().fetchProjectTasks('1'),
        ])
      })

      // Should not crash
      expect(mockProjectsAPI.getTasks).toHaveBeenCalled()
    })

    it('should handle state updates during async operations', async () => {
      mockProjectsAPI.list.mockImplementation(
        () =>
          new Promise((resolve) =>
            setTimeout(
              () =>
                resolve({
                  items: [createMockProject()],
                  total: 1,
                  page: 1,
                  page_size: 30,
                  pages: 1,
                }),
              100,
            ),
          ),
      )

      const fetchPromise = act(async () => {
        await useProjectStore.getState().fetchProjects()
      })

      // Update state during fetch
      act(() => {
        useProjectStore.getState().setSearchQuery('test')
      })

      await fetchPromise

      // Should complete successfully
      const state = useProjectStore.getState()
      expect(state.searchQuery).toBe('test')
    })
  })

  describe('completeCurrentTask', () => {
    it('should fetch next task in auto mode', async () => {
      const mockNextTask = createMockTask({ id: '2' })
      mockProjectsAPI.getNextTask.mockResolvedValue(mockNextTask)

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: '1',
            assignment_mode: 'auto',
          }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().completeCurrentTask()
      })

      expect(mockProjectsAPI.getNextTask).toHaveBeenCalledWith('1')
    })

    it('should set allTasksCompleted when no next task in auto mode', async () => {
      mockProjectsAPI.getNextTask.mockResolvedValue(null)

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: '1',
            assignment_mode: 'auto',
          }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().completeCurrentTask()
      })

      expect(useProjectStore.getState().allTasksCompleted).toBe(true)
    })

    it('should remove task from cycle in open mode', async () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ assignment_mode: undefined }),
          currentTask: tasks[0],
          taskCycle: tasks,
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().completeCurrentTask()
      })

      const state = useProjectStore.getState()
      expect(state.taskCycle).toHaveLength(2)
      expect(state.currentTask?.id).toBe('2')
    })

    it('should set allTasksCompleted when last task completed in open mode', async () => {
      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ assignment_mode: undefined }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().completeCurrentTask()
      })

      const state = useProjectStore.getState()
      expect(state.allTasksCompleted).toBe(true)
      expect(state.taskCycle).toHaveLength(0)
      expect(state.currentTask).toBeNull()
    })
  })

  describe('importData', () => {
    it('should import data and refresh current project', async () => {
      mockProjectsAPI.runNestedImportJob.mockResolvedValue({
        job_id: 'job-1',
        status: 'completed',
        result: { created_tasks: 5 },
      } as any)
      // fetchProject internally calls projectsAPI.get
      mockProjectsAPI.get.mockResolvedValue(createMockProject({ id: 'p1' }))

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ id: 'p1' }),
        })
      })

      await act(async () => {
        await useProjectStore.getState().importData('p1', [{ text: 'test' }])
      })

      expect(mockProjectsAPI.runNestedImportJob).toHaveBeenCalledWith(
        'p1',
        expect.any(File),
      )
    })

    it('should refresh project list when importing to non-current project', async () => {
      mockProjectsAPI.runNestedImportJob.mockResolvedValue({
        job_id: 'job-2',
        status: 'completed',
        result: { created_tasks: 3 },
      } as any)
      mockProjectsAPI.list.mockResolvedValue({
        items: [],
        total: 0,
        pages: 0,
      })

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ id: 'other' }),
        })
      })

      await act(async () => {
        await useProjectStore.getState().importData('p1', [{ text: 'test' }])
      })

      expect(mockProjectsAPI.list).toHaveBeenCalled()
    })

    it('should handle import error', async () => {
      mockProjectsAPI.runNestedImportJob.mockRejectedValue(
        new Error('Import failed'),
      )

      await act(async () => {
        await useProjectStore.getState().importData('p1', [{ text: 'test' }])
      })

      const state = useProjectStore.getState()
      expect(state.error).toBe('Import failed')
      expect(state.loading).toBe(false)
    })
  })

  describe('skipTask', () => {
    it('should skip task with requeue_for_me (keeps task in cycle)', async () => {
      mockProjectsAPI.skipTask.mockResolvedValue({})

      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            skip_queue: 'requeue_for_me',
          }),
          currentTask: tasks[0],
          taskCycle: tasks,
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask('Test comment')
      })

      expect(mockProjectsAPI.skipTask).toHaveBeenCalledWith(
        'p1',
        '1',
        'Test comment',
      )

      // Task should still be in cycle (requeue_for_me)
      expect(useProjectStore.getState().taskCycle).toHaveLength(2)
    })

    it('should skip task with requeue_for_others (removes from cycle)', async () => {
      mockProjectsAPI.skipTask.mockResolvedValue({})

      const tasks = [createMockTask({ id: '1' }), createMockTask({ id: '2' })]

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            skip_queue: 'requeue_for_others',
          }),
          currentTask: tasks[0],
          taskCycle: tasks,
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      expect(useProjectStore.getState().taskCycle).toHaveLength(1)
    })

    it('should handle skip error', async () => {
      // The API client turns the refusal's detail into the error message.
      mockProjectsAPI.skipTask.mockRejectedValue(new Error('Skip failed'))

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({ id: 'p1' }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })

      await expect(
        act(async () => {
          await useProjectStore.getState().skipTask()
        }),
      ).rejects.toThrow('Skip failed')
    })

    it('should do nothing when no current task or project', async () => {
      act(() => {
        useProjectStore.setState({
          currentProject: null,
          currentTask: null,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      // Should not throw, just return early
    })

    it('should set allTasksCompleted when skipping last task', async () => {
      mockProjectsAPI.skipTask.mockResolvedValue({})

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            skip_queue: 'requeue_for_others',
          }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      expect(useProjectStore.getState().allTasksCompleted).toBe(true)
    })

    it('should skip task in auto mode and fetch next', async () => {
      mockProjectsAPI.skipTask.mockResolvedValue({})

      const mockNextTask = createMockTask({ id: '2' })
      mockProjectsAPI.getNextTask.mockResolvedValue(mockNextTask)

      act(() => {
        useProjectStore.setState({
          currentProject: createMockProject({
            id: 'p1',
            assignment_mode: 'auto',
          }),
          currentTask: createMockTask({ id: '1' }),
          taskCycle: [createMockTask({ id: '1' })],
          currentTaskIndex: 0,
        })
      })

      await act(async () => {
        await useProjectStore.getState().skipTask()
      })

      expect(mockProjectsAPI.getNextTask).toHaveBeenCalledWith('p1')
    })
  })

  describe('resetAnnotationCompletion', () => {
    it('should reset allTasksCompleted flag', () => {
      act(() => {
        useProjectStore.setState({ allTasksCompleted: true })
      })

      act(() => {
        useProjectStore.getState().resetAnnotationCompletion()
      })

      expect(useProjectStore.getState().allTasksCompleted).toBe(false)
    })
  })

  describe('Selectors and Computed Values', () => {
    it('should derive task position correctly', () => {
      const tasks = [
        createMockTask({ id: '1' }),
        createMockTask({ id: '2' }),
        createMockTask({ id: '3' }),
      ]

      act(() => {
        useProjectStore.setState({
          taskCycle: tasks,
          currentTaskIndex: 1,
        })
        useProjectStore.getState().setTaskByIndex(1)
      })

      const state = useProjectStore.getState()
      expect(state.currentTaskPosition).toBe(2)
      expect(state.currentTaskTotal).toBe(3)
    })

    it('should calculate pagination correctly', () => {
      act(() => {
        useProjectStore.setState({
          totalProjects: 150,
          pageSize: 30,
          totalPages: 5,
        })
      })

      const state = useProjectStore.getState()
      expect(state.totalPages).toBe(5)
      expect(state.pageSize).toBe(30)
    })
  })
})
