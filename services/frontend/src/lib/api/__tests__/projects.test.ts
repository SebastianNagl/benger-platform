/**
 * Tests for the projectsAPI
 */

import apiClient from '@/lib/api'
import {
  Annotation,
  PaginatedResponse,
  Project,
  Task,
} from '@/types/labelStudio'
import { ImportJobTimeoutError, projectsAPI } from '../projects'

// Mock the apiClient
jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: {
    get: jest.fn(),
    post: jest.fn(),
    patch: jest.fn(),
    delete: jest.fn(),
    put: jest.fn(),
    invalidateCache: jest.fn(),
  },
}))

describe('projectsAPI', () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  describe('list', () => {
    it('should list projects with default parameters', async () => {
      const mockResponse: PaginatedResponse<Project> = {
        items: [
          {
            id: 'proj-1',
            title: 'Project 1',
            description: 'Description 1',
            created_at: '2024-01-01T00:00:00Z',
          } as Project,
        ],
        total: 1,
        page: 1,
        page_size: 100,
        total_pages: 1,
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.list()

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/^\/projects\/\?page=1&page_size=100&_=\d+$/),
      )
      expect(result).toEqual(mockResponse)
    })

    it('should list projects with pagination', async () => {
      const mockResponse: PaginatedResponse<Project> = {
        items: [],
        total: 50,
        page: 2,
        page_size: 20,
        total_pages: 3,
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      await projectsAPI.list(2, 20)

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/page=2&page_size=20/),
      )
    })

    it('should list projects with search filter', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [], total: 0 })

      await projectsAPI.list(1, 100, 'test search')

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/search=test\+search/),
      )
    })

    it('should list archived projects only', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [], total: 0 })

      await projectsAPI.list(1, 100, undefined, true)

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/is_archived=true/),
      )
    })

    it('should list active projects only', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [], total: 0 })

      await projectsAPI.list(1, 100, undefined, false)

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/is_archived=false/),
      )
    })

    it('should not include is_archived param when undefined', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [], total: 0 })

      await projectsAPI.list(1, 100, undefined, undefined)

      const callArg = (apiClient.get as jest.Mock).mock.calls[0][0]
      expect(callArg).not.toMatch(/is_archived/)
    })

    it('asks for the locked rows only when told to', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [], total: 0 })

      await projectsAPI.list(1, 100, undefined, false, false, false, true)
      expect((apiClient.get as jest.Mock).mock.calls[0][0]).toMatch(
        /include_locked=true/,
      )

      await projectsAPI.list(1, 100, undefined, false, false, false)
      expect((apiClient.get as jest.Mock).mock.calls[1][0]).not.toMatch(
        /include_locked/,
      )
    })

    it('should include cache-busting parameter', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [], total: 0 })

      await projectsAPI.list()

      expect(apiClient.get).toHaveBeenCalledWith(expect.stringMatching(/_=\d+/))
    })
  })

  describe('get', () => {
    it('should get a specific project', async () => {
      const mockProject: Project = {
        id: 'proj-1',
        title: 'Project 1',
        description: 'Description',
        created_at: '2024-01-01T00:00:00Z',
      } as Project

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockProject)

      const result = await projectsAPI.get('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/^\/projects\/proj-1\?_=\d+$/),
      )
      expect(result).toEqual(mockProject)
    })

    it('should include cache-busting parameter', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({} as Project)

      await projectsAPI.get('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/\?_=\d+$/),
      )
    })
  })

  describe('create', () => {
    it('should create a new project', async () => {
      const projectData = {
        title: 'New Project',
        description: 'New Description',
      }

      const mockResponse: Project = {
        id: 'proj-new',
        title: 'New Project',
        description: 'New Description',
        created_at: '2024-01-01T00:00:00Z',
      } as Project

      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.create(projectData)

      expect(apiClient.post).toHaveBeenCalledWith('/projects/', projectData)
      expect(result).toEqual(mockResponse)
    })
  })

  describe('update', () => {
    it('should update a project', async () => {
      const updateData = {
        title: 'Updated Title',
        description: 'Updated Description',
      }

      const mockResponse: Project = {
        id: 'proj-1',
        title: 'Updated Title',
        description: 'Updated Description',
        created_at: '2024-01-01T00:00:00Z',
      } as Project

      ;(apiClient.patch as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.update('proj-1', updateData)

      expect(apiClient.patch).toHaveBeenCalledWith(
        '/projects/proj-1',
        updateData,
      )
      expect(result).toEqual(mockResponse)
    })
  })

  describe('delete', () => {
    it('should delete a project', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue(undefined)

      await projectsAPI.delete('proj-1')

      expect(apiClient.delete).toHaveBeenCalledWith('/projects/proj-1')
    })
  })

  describe('getTasks', () => {
    it('should get tasks with default parameters', async () => {
      const mockResponse = {
        items: [
          { id: 'task-1', data: { text: 'Task 1' } } as Task,
          { id: 'task-2', data: { text: 'Task 2' } } as Task,
        ],
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.getTasks('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(
          /^\/projects\/proj-1\/tasks\?page=1&page_size=30$/,
        ),
      )
      expect(result).toEqual(mockResponse.items)
    })

    it('should get tasks with pagination', async () => {
      const mockResponse = { items: [] }
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      await projectsAPI.getTasks('proj-1', { page: 2, pageSize: 50 })

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/page=2&page_size=50/),
      )
    })

    it('should filter only labeled tasks', async () => {
      const mockResponse = { items: [] }
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      await projectsAPI.getTasks('proj-1', { onlyLabeled: true })

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/only_labeled=true/),
      )
    })

    it('should filter only unlabeled tasks', async () => {
      const mockResponse = { items: [] }
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      await projectsAPI.getTasks('proj-1', { onlyUnlabeled: true })

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/only_unlabeled=true/),
      )
    })

    it('should pass excludeMyAnnotations to the API', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [] })
      await projectsAPI.getTasks('proj-1', { excludeMyAnnotations: true })
      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(/exclude_my_annotations=true/),
      )
    })

    it('should pass search / date / sort options when set', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ items: [] })
      await projectsAPI.getTasks('proj-1', {
        search: 'hello',
        dateFrom: '2025-01-01',
        dateTo: '2025-12-31',
        sortBy: 'created',
        sortOrder: 'desc',
      })
      const url = (apiClient.get as jest.Mock).mock.calls[0][0] as string
      expect(url).toMatch(/search=hello/)
      expect(url).toMatch(/date_from=2025-01-01/)
      expect(url).toMatch(/date_to=2025-12-31/)
      expect(url).toMatch(/sort_by=created/)
      expect(url).toMatch(/sort_order=desc/)
    })

    it('should handle array response format', async () => {
      const mockResponse = [{ id: 'task-1', data: { text: 'Task 1' } } as Task]

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.getTasks('proj-1')

      expect(result).toEqual(mockResponse)
    })

    it('should handle empty response', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue(null)

      const result = await projectsAPI.getTasks('proj-1')

      expect(result).toEqual([])
    })
  })

  describe('getTasksPage', () => {
    it('should return the full pagination envelope on default options', async () => {
      const mockResponse = {
        items: [{ id: 't1' } as Task],
        total: 1,
        page: 1,
        page_size: 50,
        pages: 1,
      }
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.getTasksPage('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        expect.stringMatching(
          /^\/projects\/proj-1\/tasks\?page=1&page_size=50$/,
        ),
      )
      expect(result).toEqual(mockResponse)
    })

    it('should forward all filter options to the API', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        items: [],
        total: 0,
        page: 2,
        page_size: 25,
        pages: 0,
      })
      await projectsAPI.getTasksPage('proj-1', {
        page: 2,
        pageSize: 25,
        onlyLabeled: true,
        onlyUnlabeled: false,
        excludeMyAnnotations: true,
        search: 'hello',
        dateFrom: '2025-01-01',
        dateTo: '2025-12-31',
        sortBy: 'annotations',
        sortOrder: 'asc',
      })
      const url = (apiClient.get as jest.Mock).mock.calls[0][0] as string
      expect(url).toMatch(/page=2&page_size=25/)
      expect(url).toMatch(/only_labeled=true/)
      expect(url).toMatch(/only_unlabeled=false/)
      expect(url).toMatch(/exclude_my_annotations=true/)
      expect(url).toMatch(/search=hello/)
      expect(url).toMatch(/date_from=2025-01-01/)
      expect(url).toMatch(/date_to=2025-12-31/)
      expect(url).toMatch(/sort_by=annotations/)
      expect(url).toMatch(/sort_order=asc/)
    })

    it('should fall back to defaults when the response shape is an array', async () => {
      const mockResponse = [{ id: 't1' } as Task]
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)
      const result = await projectsAPI.getTasksPage('proj-1', { pageSize: 100 })
      expect(result).toEqual({
        items: mockResponse,
        total: 1,
        page: 1,
        page_size: 100,
        pages: 1,
      })
    })

    it('should return zeros on a null response', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue(null)
      const result = await projectsAPI.getTasksPage('proj-1', { pageSize: 75 })
      expect(result).toEqual({
        items: [],
        total: 0,
        page: 1,
        page_size: 75,
        pages: 0,
      })
    })

    it('should fill missing envelope fields with caller defaults', async () => {
      // Backend that returns just { items: [...] } without total/page/pages.
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        items: [{ id: 't1' } as Task],
      })
      const result = await projectsAPI.getTasksPage('proj-1', { page: 3 })
      expect(result.items).toHaveLength(1)
      expect(result.page).toBe(3)
      expect(result.pages).toBe(0)
    })
  })

  describe('getTaskIds', () => {
    it('should hit /tasks?ids_only=true and return the ID envelope', async () => {
      const mockResponse = { ids: ['t1', 't2'], total: 2, truncated: false }
      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)
      const result = await projectsAPI.getTaskIds('proj-1')
      const url = (apiClient.get as jest.Mock).mock.calls[0][0] as string
      expect(url).toMatch(/ids_only=true/)
      expect(result).toEqual(mockResponse)
    })

    it('should forward every filter option', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        ids: [],
        total: 0,
        truncated: false,
      })
      await projectsAPI.getTaskIds('proj-1', {
        onlyLabeled: true,
        onlyUnlabeled: false,
        excludeMyAnnotations: true,
        search: 'foo',
        dateFrom: '2025-01-01',
        dateTo: '2025-12-31',
        idsLimit: 1000,
      })
      const url = (apiClient.get as jest.Mock).mock.calls[0][0] as string
      expect(url).toMatch(/only_labeled=true/)
      expect(url).toMatch(/only_unlabeled=false/)
      expect(url).toMatch(/exclude_my_annotations=true/)
      expect(url).toMatch(/search=foo/)
      expect(url).toMatch(/date_from=2025-01-01/)
      expect(url).toMatch(/date_to=2025-12-31/)
      expect(url).toMatch(/ids_limit=1000/)
    })

    it('should default to empty + total=0 when API returns falsy', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue(null)
      const result = await projectsAPI.getTaskIds('proj-1')
      expect(result).toEqual({ ids: [], total: 0, truncated: false })
    })

    it('should preserve truncated=true on a capped response', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        ids: ['t1'],
        total: 50000,
        truncated: true,
      })
      const result = await projectsAPI.getTaskIds('proj-1')
      expect(result.truncated).toBe(true)
      expect(result.total).toBe(50000)
    })
  })

  describe('getNextTask', () => {
    it('should get next task to annotate', async () => {
      const mockResponse = {
        task: { id: 'task-1', data: { text: 'Next task' } } as Task,
        remaining: 5,
        current_position: 1,
        total_tasks: 10,
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.getNextTask('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith('/projects/proj-1/next')
      expect(result).toEqual(mockResponse)
    })

    it('should handle no tasks remaining', async () => {
      const mockResponse = {
        task: null,
        remaining: 0,
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.getNextTask('proj-1')

      expect(result.task).toBeNull()
      expect(result.remaining).toBe(0)
    })
  })

  describe('getTask', () => {
    it('should get a specific task', async () => {
      const mockTask: Task = {
        id: 'task-1',
        data: { text: 'Task data' },
        project: 'proj-1',
      } as Task

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockTask)

      const result = await projectsAPI.getTask('task-1')

      expect(apiClient.get).toHaveBeenCalledWith('/projects/tasks/task-1')
      expect(result).toEqual(mockTask)
    })
  })

  describe('createAnnotation', () => {
    it('should create an annotation', async () => {
      const annotationData = {
        result: [{ value: { text: 'annotation' } }],
      }

      const mockAnnotation: Annotation = {
        id: 'ann-1',
        task: 'task-1',
        result: annotationData.result,
        created_at: '2024-01-01T00:00:00Z',
      } as Annotation

      ;(apiClient.post as jest.Mock).mockResolvedValue(mockAnnotation)

      const result = await projectsAPI.createAnnotation(
        'task-1',
        annotationData,
      )

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/tasks/task-1/annotations',
        annotationData,
      )
      expect(result).toEqual(mockAnnotation)
    })
  })

  describe('getTaskAnnotations', () => {
    it('should get annotations for a task', async () => {
      const mockAnnotations: Annotation[] = [
        { id: 'ann-1', task: 'task-1' } as Annotation,
        { id: 'ann-2', task: 'task-1' } as Annotation,
      ]

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockAnnotations)

      const result = await projectsAPI.getTaskAnnotations('task-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/tasks/task-1/annotations',
      )
      expect(result).toEqual(mockAnnotations)
    })
  })

  describe('updateAnnotation', () => {
    it('should update an annotation', async () => {
      const updateData = {
        result: [{ value: { text: 'updated annotation' } }],
      }

      const mockAnnotation: Annotation = {
        id: 'ann-1',
        task: 'task-1',
        result: updateData.result,
      } as Annotation

      ;(apiClient.patch as jest.Mock).mockResolvedValue(mockAnnotation)

      const result = await projectsAPI.updateAnnotation('ann-1', updateData)

      expect(apiClient.patch).toHaveBeenCalledWith(
        '/projects/annotations/ann-1',
        updateData,
      )
      expect(result).toEqual(mockAnnotation)
    })
  })

  describe('bulk operations on tasks', () => {
    it('should bulk delete tasks', async () => {
      const mockResponse = { deleted: 3 }
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.bulkDeleteTasks('proj-1', [
        'task-1',
        'task-2',
        'task-3',
      ])

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/bulk-delete',
        {
          task_ids: ['task-1', 'task-2', 'task-3'],
        },
      )
      expect(result).toEqual(mockResponse)
    })

    it('should bulk archive tasks', async () => {
      const mockResponse = { archived: 2 }
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.bulkArchiveTasks('proj-1', [
        'task-1',
        'task-2',
      ])

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/bulk-archive',
        {
          task_ids: ['task-1', 'task-2'],
        },
      )
      expect(result).toEqual(mockResponse)
    })
  })

  describe('bulk operations on projects', () => {
    it('should bulk delete projects', async () => {
      const mockResponse = { deleted: 3 }
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.bulkDeleteProjects([
        'proj-1',
        'proj-2',
        'proj-3',
      ])

      expect(apiClient.post).toHaveBeenCalledWith('/projects/bulk-delete', {
        project_ids: ['proj-1', 'proj-2', 'proj-3'],
      })
      expect(result).toEqual(mockResponse)
    })

    it('should bulk archive projects', async () => {
      const mockResponse = { archived: 2 }
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.bulkArchiveProjects(['proj-1', 'proj-2'])

      expect(apiClient.post).toHaveBeenCalledWith('/projects/bulk-archive', {
        project_ids: ['proj-1', 'proj-2'],
      })
      expect(result).toEqual(mockResponse)
    })

    it('should bulk unarchive projects', async () => {
      const mockResponse = { unarchived: 2 }
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.bulkUnarchiveProjects([
        'proj-1',
        'proj-2',
      ])

      expect(apiClient.post).toHaveBeenCalledWith('/projects/bulk-unarchive', {
        project_ids: ['proj-1', 'proj-2'],
      })
      expect(result).toEqual(mockResponse)
    })

    it('should bulk export projects', async () => {
      const mockBlob = new Blob(['test data'], { type: 'application/json' })
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockBlob)

      const result = await projectsAPI.bulkExportProjects(
        ['proj-1', 'proj-2'],
        'json',
        true,
      )

      expect(apiClient.post).toHaveBeenCalledWith('/projects/bulk-export', {
        project_ids: ['proj-1', 'proj-2'],
        format: 'json',
        include_data: true,
      })
      expect(result).toEqual(mockBlob)
    })

    it('should bulk export full projects', async () => {
      const mockBlob = new Blob(['test data'], { type: 'application/zip' })
      ;(apiClient.post as jest.Mock).mockResolvedValue(mockBlob)

      const result = await projectsAPI.bulkExportFullProjects([
        'proj-1',
        'proj-2',
      ])

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/bulk-export-full',
        {
          project_ids: ['proj-1', 'proj-2'],
        },
      )
      expect(result).toEqual(mockBlob)
    })
  })

  describe('async import jobs', () => {
    // The presigned-POST descriptor the *.../imports/upload-url endpoints return.
    const presigned = {
      upload_url: 'https://storage/bucket',
      method: 'POST',
      file_key: 'imports/user-1/abc.json',
      fields: { key: 'imports/user-1/abc.json', policy: 'p' },
      expires_at: null,
    }

    it('createImportUploadUrl mints a project-scoped upload URL', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue(presigned)

      const res = await projectsAPI.createImportUploadUrl('proj-1', 'data.json')

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/imports/upload-url?filename=data.json',
      )
      expect(res).toEqual(presigned)
    })

    it('createFullImportUploadUrl mints a user-scoped upload URL', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue(presigned)

      await projectsAPI.createFullImportUploadUrl('data.json')

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/project-imports/upload-url?filename=data.json',
      )
    })

    it('uploadToPresignedUrl PUTs the file via multipart with fields before file', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      const file = new File(['{}'], 'data.json', { type: 'application/json' })

      await projectsAPI.uploadToPresignedUrl(presigned, file)

      expect(fetchSpy).toHaveBeenCalledTimes(1)
      const [url, init] = fetchSpy.mock.calls[0]
      expect(url).toBe(presigned.upload_url)
      expect(init?.method).toBe('POST')
      const sentForm = init?.body as FormData
      // The presigned fields must precede the file part, and file is last.
      const keys = Array.from(sentForm.keys())
      expect(keys).toEqual(['key', 'policy', 'file'])
      expect(sentForm.get('file')).toBe(file)

      fetchSpy.mockRestore()
    })

    it('uploadToPresignedUrl throws on a non-ok storage response', async () => {
      const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValue({
        ok: false,
        status: 403,
        text: () => Promise.resolve('AccessDenied'),
      } as Response)
      const file = new File(['{}'], 'data.json', { type: 'application/json' })

      await expect(
        projectsAPI.uploadToPresignedUrl(presigned, file),
      ).rejects.toThrow(/403/)

      fetchSpy.mockRestore()
    })

    it('createImportJob enqueues a nested import for an uploaded key', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'pending',
      })

      const res = await projectsAPI.createImportJob('proj-1', 'imports/k.json')

      expect(apiClient.post).toHaveBeenCalledWith('/projects/proj-1/imports', {
        object_key: 'imports/k.json',
      })
      expect(res).toEqual({ job_id: 'job-1', status: 'pending' })
    })

    it('createFullImportJob enqueues a full-project import', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-2',
        status: 'pending',
      })

      await projectsAPI.createFullImportJob('imports/k.json')

      expect(apiClient.post).toHaveBeenCalledWith('/projects/project-imports', {
        object_key: 'imports/k.json',
      })
    })

    it('createFullImportJob names the owning organization when given', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-3',
        status: 'pending',
      })

      await projectsAPI.createFullImportJob('imports/k.json', 'org-lmu')

      expect(apiClient.post).toHaveBeenCalledWith('/projects/project-imports', {
        object_key: 'imports/k.json',
        organization_id: 'org-lmu',
      })
    })

    it('createFullImportJob scopes the import to a group of that organization', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-4',
        status: 'pending',
      })

      await projectsAPI.createFullImportJob(
        'imports/k.json',
        'org-lmu',
        'grp-ls-b',
      )

      expect(apiClient.post).toHaveBeenCalledWith('/projects/project-imports', {
        object_key: 'imports/k.json',
        organization_id: 'org-lmu',
        organization_group_id: 'grp-ls-b',
      })
    })

    it('createFullImportJob never sends a group without its organization', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-5',
        status: 'pending',
      })

      await projectsAPI.createFullImportJob('imports/k.json', null, 'grp-x')

      expect(apiClient.post).toHaveBeenCalledWith('/projects/project-imports', {
        object_key: 'imports/k.json',
      })
    })

    it('getImportJob / getFullImportJob poll the right status endpoints', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'running',
      })

      await projectsAPI.getImportJob('proj-1', 'job-1')
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/imports/job-1',
        { cache: 'no-store' },
      )

      await projectsAPI.getFullImportJob('job-2')
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/project-imports/job-2',
        { cache: 'no-store' },
      )
    })

    it('job status polls bypass the GET cache', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({ status: 'running' })

      await projectsAPI.getImportJob('proj-1', 'job-1')
      await projectsAPI.getFullImportJob('job-2')
      await projectsAPI.getExportJob('proj-1', 'job-3')

      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/imports/job-1',
        { cache: 'no-store' },
      )
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/project-imports/job-2',
        { cache: 'no-store' },
      )
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/exports/job-3',
        { cache: 'no-store' },
      )
    })

    it('runNestedImportJob presigns, uploads, enqueues, then polls to completion', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
        if (url.includes('upload-url')) return Promise.resolve(presigned)
        return Promise.resolve({ job_id: 'job-1', status: 'pending' })
      })
      const statuses = [
        { job_id: 'job-1', status: 'running', result: null },
        {
          job_id: 'job-1',
          status: 'completed',
          result: { created_tasks: 3, created_annotations: 1 },
        },
      ]
      let poll = 0
      ;(apiClient.get as jest.Mock).mockImplementation(() =>
        Promise.resolve(statuses[Math.min(poll++, statuses.length - 1)]),
      )

      const file = new File(['{}'], 'data.json', { type: 'application/json' })
      const onStatus = jest.fn()
      const final = await projectsAPI.runNestedImportJob(
        'proj-1',
        file,
        { onStatus },
        { pollIntervalMs: 1 },
      )

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/imports/upload-url?filename=data.json',
      )
      expect(fetchSpy).toHaveBeenCalledTimes(1)
      expect(apiClient.post).toHaveBeenCalledWith('/projects/proj-1/imports', {
        object_key: presigned.file_key,
      })
      expect(onStatus).toHaveBeenCalledTimes(2)
      expect(final.result?.created_tasks).toBe(3)

      fetchSpy.mockRestore()
    })

    it('runMergeImportJob enqueues a merge with its model id map and polls', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
        if (url.includes('upload-url')) return Promise.resolve(presigned)
        return Promise.resolve({ job_id: 'job-3', status: 'pending' })
      })
      const statuses = [
        { job_id: 'job-3', status: 'running', result: null },
        {
          job_id: 'job-3',
          status: 'completed',
          result: { statistics: { merged: true, matched_tasks: 2 } },
        },
      ]
      let poll = 0
      ;(apiClient.get as jest.Mock).mockImplementation(() =>
        Promise.resolve(statuses[Math.min(poll++, statuses.length - 1)]),
      )

      const file = new File(['{}'], 'copy.ndjson', { type: 'application/json' })
      const onStatus = jest.fn()
      const final = await projectsAPI.runMergeImportJob(
        'proj-1',
        file,
        { onStatus },
        { pollIntervalMs: 1, modelIdMap: { 'custom-local': 'custom-prod' } },
      )

      expect(apiClient.post).toHaveBeenCalledWith('/projects/proj-1/imports', {
        object_key: presigned.file_key,
        mode: 'merge',
        model_id_map: { 'custom-local': 'custom-prod' },
      })
      expect(onStatus).toHaveBeenCalledTimes(2)
      expect(final.result?.statistics?.matched_tasks).toBe(2)

      fetchSpy.mockRestore()
    })

    it('runMergeImportJob without a map sends no map and surfaces a refusal', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
        if (url.includes('upload-url')) return Promise.resolve(presigned)
        return Promise.resolve({ job_id: 'job-4', status: 'pending' })
      })
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-4',
        status: 'failed',
        error_message: '409: merge_task_mismatch: no match',
        result: null,
      })

      const file = new File(['{}'], 'other.json', { type: 'application/json' })
      await expect(
        projectsAPI.runMergeImportJob('proj-1', file, undefined, {
          pollIntervalMs: 1,
        }),
      ).rejects.toThrow('merge_task_mismatch')
      expect(apiClient.post).toHaveBeenCalledWith('/projects/proj-1/imports', {
        object_key: presigned.file_key,
        mode: 'merge',
      })

      fetchSpy.mockRestore()
    })

    it('runMergeImportJob merges an uploaded key without re-uploading and carries the error code', async () => {
      const fetchSpy = jest.spyOn(global, 'fetch')
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-6',
        status: 'pending',
      })
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-6',
        status: 'failed',
        error_message: '409: merge_unknown_models: 1 model id(s) ...',
        error_status: 409,
        error_code: 'merge_unknown_models',
        result: null,
      })

      const rejection = projectsAPI.runMergeImportJob(
        'proj-1',
        null,
        undefined,
        {
          pollIntervalMs: 1,
          objectKey: 'imports/2026/11/proj-1/copy.ndjson',
        },
      )
      await expect(rejection).rejects.toMatchObject({
        name: 'ImportJobError',
        code: 'merge_unknown_models',
        status: 409,
      })
      expect(fetchSpy).not.toHaveBeenCalled()
      expect(apiClient.post).toHaveBeenCalledTimes(1)
      expect(apiClient.post).toHaveBeenCalledWith('/projects/proj-1/imports', {
        object_key: 'imports/2026/11/proj-1/copy.ndjson',
        mode: 'merge',
      })
      fetchSpy.mockRestore()
    })

    it('previewMergeImport runs a dry-run merge job and returns its preview', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-p',
        status: 'pending',
      })
      const model = {
        source_model_id: 'custom-elsewhere',
        model_id: 'custom-elsewhere',
        mapped: false,
        known: false,
        name: null,
        rows_added: 1,
        rows_present: 0,
      }
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-p',
        status: 'completed',
        format: 'merge_preview',
        result: {
          statistics: {
            dry_run: true,
            matched_tasks: 3,
            added_counts: { generations: 1 },
            skipped_present_counts: {},
            models_added_to_project: [],
            models: [model],
            unknown_models: ['custom-elsewhere'],
            available_models: [{ id: 'm', name: 'M', is_custom: true }],
          },
        },
      })

      const preview = await projectsAPI.previewMergeImport(
        'proj-1',
        'imports/k',
        { a: 'b' },
        { pollIntervalMs: 1 },
      )
      expect(apiClient.post).toHaveBeenCalledWith('/projects/proj-1/imports', {
        object_key: 'imports/k',
        mode: 'merge',
        dry_run: true,
        model_id_map: { a: 'b' },
      })
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/imports/job-p',
        { cache: 'no-store' },
      )
      expect(preview).toEqual({
        matched_tasks: 3,
        added_counts: { generations: 1 },
        skipped_present_counts: {},
        models_added_to_project: [],
        models: [model],
        unknown_models: ['custom-elsewhere'],
        available_models: [{ id: 'm', name: 'M', is_custom: true }],
      })
    })

    it('previewMergeImport rejects with the code of a refused dry run', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-q',
        status: 'pending',
      })
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-q',
        status: 'failed',
        error_message: '409: merge_task_mismatch: no match',
        error_status: 409,
        error_code: 'merge_task_mismatch',
        result: null,
      })
      await expect(
        projectsAPI.previewMergeImport('proj-1', 'imports/k', undefined, {
          pollIntervalMs: 1,
        }),
      ).rejects.toMatchObject({ code: 'merge_task_mismatch' })
    })

    it('runMergeImportJob stops polling once aborted', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
        if (url.includes('upload-url')) return Promise.resolve(presigned)
        return Promise.resolve({ job_id: 'job-5', status: 'pending' })
      })
      const controller = new AbortController()
      controller.abort()
      const file = new File(['{}'], 'copy.json', { type: 'application/json' })
      await expect(
        projectsAPI.runMergeImportJob('proj-1', file, undefined, {
          signal: controller.signal,
        }),
      ).rejects.toThrow('Import polling aborted')

      fetchSpy.mockRestore()
    })

    it('runProjectImportJob creates a project and returns the new id', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
        if (url.includes('upload-url')) return Promise.resolve(presigned)
        return Promise.resolve({ job_id: 'job-2', status: 'pending' })
      })
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-2',
        project_id: 'proj-new',
        status: 'completed',
        result: {
          project_id: 'proj-new',
          project_title: 'Imported',
          project_url: '/projects/proj-new',
        },
      })

      const file = new File(['{}'], 'project.json', {
        type: 'application/json',
      })
      const final = await projectsAPI.runProjectImportJob(file, undefined, {
        pollIntervalMs: 1,
      })

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/project-imports/upload-url?filename=project.json',
      )
      expect(apiClient.post).toHaveBeenCalledWith('/projects/project-imports', {
        object_key: presigned.file_key,
      })
      expect(final.project_id).toBe('proj-new')
      expect(final.result?.project_url).toBe('/projects/proj-new')

      fetchSpy.mockRestore()
    })

    it('runNestedImportJob throws the worker error message when the job fails', async () => {
      const fetchSpy = jest
        .spyOn(global, 'fetch')
        .mockResolvedValue({ ok: true } as Response)
      ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
        if (url.includes('upload-url')) return Promise.resolve(presigned)
        return Promise.resolve({ job_id: 'job-1', status: 'pending' })
      })
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'failed',
        error_message: 'bad payload',
        result: null,
      })

      const file = new File(['{}'], 'data.json', { type: 'application/json' })
      await expect(
        projectsAPI.runNestedImportJob('proj-1', file, undefined, {
          pollIntervalMs: 1,
        }),
      ).rejects.toThrow('bad payload')

      fetchSpy.mockRestore()
    })

    // Rubric e2e D01: a job no worker ever settles (crashed task, dead worker)
    // kept every poller, and with it the project wizard, waiting forever.
    describe('a job that never settles', () => {
      let fetchSpy: jest.SpyInstance
      beforeEach(() => {
        fetchSpy = jest
          .spyOn(global, 'fetch')
          .mockResolvedValue({ ok: true } as Response)
        ;(apiClient.post as jest.Mock).mockImplementation((url: string) => {
          if (url.includes('upload-url')) return Promise.resolve(presigned)
          if (url.includes('cloud-imports')) {
            return Promise.resolve({
              jobs: [
                { job_id: 'job-9', object_key: 'a.json', status: 'pending' },
              ],
            })
          }
          return Promise.resolve({ job_id: 'job-9', status: 'pending' })
        })
        ;(apiClient.get as jest.Mock).mockResolvedValue({
          job_id: 'job-9',
          status: 'pending',
          error_message: null,
          result: null,
        })
      })
      afterEach(() => fetchSpy.mockRestore())

      const file = () =>
        new File(['{}'], 'data.json', { type: 'application/json' })

      it('runNestedImportJob gives up at its deadline with an ImportJobTimeoutError', async () => {
        const rejection = projectsAPI.runNestedImportJob(
          'proj-1',
          file(),
          undefined,
          {
            pollIntervalMs: 1,
            timeoutMs: 20,
          },
        )
        await expect(rejection).rejects.toBeInstanceOf(ImportJobTimeoutError)
        await expect(rejection).rejects.toMatchObject({
          jobId: 'job-9',
          lastStatus: 'pending',
        })
        // It polled while the deadline ran, then stopped.
        const polls = (apiClient.get as jest.Mock).mock.calls.length
        expect(polls).toBeGreaterThan(1)
        await new Promise((r) => setTimeout(r, 30))
        expect((apiClient.get as jest.Mock).mock.calls.length).toBe(polls)
      })

      it('runProjectImportJob and runCloudImportJobs share the deadline', async () => {
        await expect(
          projectsAPI.runProjectImportJob(file(), undefined, {
            pollIntervalMs: 1,
            timeoutMs: 10,
          }),
        ).rejects.toBeInstanceOf(ImportJobTimeoutError)
        await expect(
          projectsAPI.runCloudImportJobs(
            'proj-1',
            { connection_id: 'conn-1', object_keys: ['a.json'] },
            undefined,
            { pollIntervalMs: 1, timeoutMs: 10 },
          ),
        ).rejects.toBeInstanceOf(ImportJobTimeoutError)
      })

      it('a job that settles before the deadline still resolves', async () => {
        ;(apiClient.get as jest.Mock)
          .mockResolvedValueOnce({ job_id: 'job-9', status: 'running' })
          .mockResolvedValue({
            job_id: 'job-9',
            status: 'completed',
            result: null,
          })
        const final = await projectsAPI.runNestedImportJob(
          'proj-1',
          file(),
          undefined,
          {
            pollIntervalMs: 1,
            timeoutMs: 1000,
          },
        )
        expect(final.status).toBe('completed')
      })
    })
  })

  describe('member management', () => {
    it('should get project members', async () => {
      const mockMembers = [
        {
          id: 'member-1',
          user_id: 'user-1',
          name: 'User One',
          email: 'user1@example.com',
          role: 'ANNOTATOR',
          is_direct_member: true,
          organization_id: null,
          organization_name: null,
          added_at: '2024-01-01T00:00:00Z',
        },
      ]

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockMembers)

      const result = await projectsAPI.getMembers('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith('/projects/proj-1/members')
      expect(result).toEqual(mockMembers)
    })
  })

  describe('task management', () => {
    it('should update task data', async () => {
      const taskData = { text: 'Updated text', metadata: { key: 'value' } }
      const mockTask: Task = {
        id: 'task-1',
        data: taskData,
        project: 'proj-1',
      } as Task

      ;(apiClient.put as jest.Mock).mockResolvedValue(mockTask)

      const result = await projectsAPI.updateTaskData(
        'proj-1',
        'task-1',
        taskData,
      )

      expect(apiClient.put).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/task-1',
        {
          data: taskData,
        },
      )
      expect(result).toEqual(mockTask)
    })

    it('sets a task title with a PATCH on the task', async () => {
      const saved = {
        id: 'task-1',
        project_id: 'proj-1',
        inner_id: 1,
        title: 'Klausur 1',
        updated_at: null,
      }
      ;(apiClient.patch as jest.Mock).mockResolvedValue(saved)

      const result = await projectsAPI.updateTaskTitle(
        'proj-1',
        'task-1',
        'Klausur 1',
      )

      expect(apiClient.patch).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/task-1',
        { title: 'Klausur 1' },
      )
      expect(result).toEqual(saved)
    })

    it('removes a task title by sending null', async () => {
      ;(apiClient.patch as jest.Mock).mockResolvedValue({ title: null })

      await projectsAPI.updateTaskTitle('proj-1', 'task-1', null)

      expect(apiClient.patch).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/task-1',
        { title: null },
      )
    })

    it('should assign tasks to users', async () => {
      const assignData = {
        task_ids: ['task-1', 'task-2'],
        user_ids: ['user-1', 'user-2'],
      }

      const mockResponse = {
        assignments_created: 4,
        skipped_existing: 0,
        message: 'Tasks assigned successfully',
      }

      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.assignTasks('proj-1', assignData)

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/assign',
        assignData,
      )
      expect(result).toEqual(mockResponse)
    })

    it('should recalculate project statistics', async () => {
      const mockResponse = {
        message: 'Statistics recalculated',
        project_id: 'proj-1',
        task_count: 100,
        annotation_count: 50,
        completed_tasks_count: 40,
        progress_percentage: 40.0,
      }

      ;(apiClient.post as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.recalculateStats('proj-1')

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/recalculate-stats',
      )
      expect(result).toEqual(mockResponse)
    })

    it('should get user assigned tasks', async () => {
      const mockResponse: PaginatedResponse<Task> = {
        items: [{ id: 'task-1', data: { text: 'Task 1' } } as Task],
        total: 1,
        page: 1,
        page_size: 50,
        total_pages: 1,
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      const result = await projectsAPI.getMyTasks('proj-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/my-tasks?page=1&page_size=50',
        { cache: 'no-store' },
      )
      expect(result).toEqual(mockResponse)
    })

    it('should get user assigned tasks with status filter', async () => {
      const mockResponse: PaginatedResponse<Task> = {
        items: [],
        total: 0,
        page: 1,
        page_size: 50,
        total_pages: 0,
      }

      ;(apiClient.get as jest.Mock).mockResolvedValue(mockResponse)

      await projectsAPI.getMyTasks('proj-1', {
        page: 2,
        pageSize: 20,
        status: 'completed',
        search: 'contract',
      })

      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/my-tasks?page=2&page_size=20&status=completed&search=contract',
        { cache: 'no-store' },
      )
    })

    it('should skip a task with its comment', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({})

      await projectsAPI.skipTask('proj-1', 'task-1', 'Unclear wording')
      await projectsAPI.skipTask('proj-1', 'task-2')

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/task-1/skip',
        { comment: 'Unclear wording' },
      )
      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/task-2/skip',
        { comment: null },
      )
    })

    it('should remove task assignment', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue(undefined)

      await projectsAPI.removeTaskAssignment('proj-1', 'task-1', 'assignment-1')

      expect(apiClient.delete).toHaveBeenCalledWith(
        '/projects/proj-1/tasks/task-1/assignments/assignment-1',
      )
    })
  })

  describe('error handling', () => {
    it('should handle network errors', async () => {
      ;(apiClient.get as jest.Mock).mockRejectedValue(
        new Error('Network error'),
      )

      await expect(projectsAPI.list()).rejects.toThrow('Network error')
    })

    it('should handle API errors', async () => {
      ;(apiClient.post as jest.Mock).mockRejectedValue(
        new Error('HTTP error! status: 400'),
      )

      await expect(projectsAPI.create({ title: 'Test' })).rejects.toThrow(
        'HTTP error! status: 400',
      )
    })

    it('should handle unauthorized errors', async () => {
      ;(apiClient.delete as jest.Mock).mockRejectedValue(
        new Error('HTTP error! status: 403'),
      )

      await expect(projectsAPI.delete('proj-1')).rejects.toThrow(
        'HTTP error! status: 403',
      )
    })
  })

  describe('project purge jobs', () => {
    const job = (status: string, extra: Record<string, unknown> = {}) => ({
      job_id: 'purge-1',
      project_id: 'proj-1',
      project_title: 'P',
      status,
      progress: 0,
      error_message: null,
      result: null,
      created_at: null,
      updated_at: null,
      ...extra,
    })

    it('purgeProject queues the job and polls it until it completes', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue(job('pending'))
      ;(apiClient.get as jest.Mock)
        .mockResolvedValueOnce(job('running', { progress: 40 }))
        .mockResolvedValueOnce(
          job('completed', { progress: 100, result: { tasks: 3 } }),
        )

      const seen: number[] = []
      const done = await projectsAPI.purgeProject('proj-1', {
        pollIntervalMs: 0,
        onStatus: (status) => seen.push(status.progress),
      })
      expect(seen).toEqual([0, 40, 100])

      expect(apiClient.delete).toHaveBeenCalledWith('/projects/proj-1/purge')
      expect(apiClient.get).toHaveBeenCalledTimes(2)
      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/purge-jobs/purge-1',
        { cache: 'no-store' },
      )
      expect(done.result).toEqual({ tasks: 3 })
    })

    it('purgeProject throws the job error when the purge fails', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue(job('running'))
      ;(apiClient.get as jest.Mock).mockResolvedValueOnce(
        job('failed', { error_message: 'OperationalError: boom' }),
      )

      await expect(
        projectsAPI.purgeProject('proj-1', { pollIntervalMs: 0 }),
      ).rejects.toThrow('OperationalError: boom')
    })

    it('purgeProject stops polling when the signal is aborted', async () => {
      ;(apiClient.delete as jest.Mock).mockResolvedValue(job('pending'))
      const controller = new AbortController()
      controller.abort()

      await expect(
        projectsAPI.purgeProject('proj-1', {
          pollIntervalMs: 0,
          signal: controller.signal,
        }),
      ).rejects.toThrow(/abort/i)
      expect(apiClient.get).not.toHaveBeenCalled()
    })

    it('bulkPurgeProjects posts the ids and returns the queued jobs', async () => {
      const response = {
        queued: 1,
        jobs: [job('pending')],
        failed: 0,
        failed_projects: [],
      }
      ;(apiClient.post as jest.Mock).mockResolvedValue(response)

      await expect(projectsAPI.bulkPurgeProjects(['proj-1'])).resolves.toEqual(
        response,
      )
      expect(apiClient.post).toHaveBeenCalledWith('/projects/bulk-purge', {
        project_ids: ['proj-1'],
      })
    })
  })

  describe('async export jobs', () => {
    it('createExportJob posts to the exports endpoint with the format', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'pending',
      })

      const res = await projectsAPI.createExportJob('proj-1', 'csv')

      // No task subset → the body is omitted (whole-project export).
      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/exports?format=csv',
        undefined,
      )
      expect(res).toEqual({ job_id: 'job-1', status: 'pending' })
    })

    it('createExportJob defaults to the json format', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'pending',
      })

      await projectsAPI.createExportJob('proj-1')

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/exports?format=json',
        undefined,
      )
    })

    it('createExportJob passes a task subset in the request body', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'pending',
      })

      await projectsAPI.createExportJob('proj-1', 'json', ['t-1', 't-2'])

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/exports?format=json',
        { task_ids: ['t-1', 't-2'] },
      )
    })

    it('getExportJob polls the status endpoint', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-1',
        status: 'running',
      })

      const res = await projectsAPI.getExportJob('proj-1', 'job-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/exports/job-1',
        { cache: 'no-store' },
      )
      expect(res.status).toBe('running')
    })

    it('getExportDownloadUrl requests the presigned URL in json mode', async () => {
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        url: 'https://storage/presigned',
        expires_in: 300,
      })

      const res = await projectsAPI.getExportDownloadUrl('proj-1', 'job-1')

      expect(apiClient.get).toHaveBeenCalledWith(
        '/projects/proj-1/exports/job-1/download?json=1',
      )
      expect(res).toEqual({ url: 'https://storage/presigned', expires_in: 300 })
    })

    it('runProjectExportJob enqueues, polls to completion, and triggers a download', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-9',
        status: 'pending',
      })

      const statuses = [
        {
          job_id: 'job-9',
          project_id: 'proj-1',
          status: 'pending',
          progress: 0,
        },
        {
          job_id: 'job-9',
          project_id: 'proj-1',
          status: 'running',
          progress: 50,
        },
        {
          job_id: 'job-9',
          project_id: 'proj-1',
          status: 'completed',
          progress: 100,
        },
      ]
      let pollCount = 0
      ;(apiClient.get as jest.Mock).mockImplementation((url: string) => {
        if (url.endsWith('/download?json=1')) {
          return Promise.resolve({
            url: 'https://storage/presigned',
            expires_in: 300,
          })
        }
        return Promise.resolve(
          statuses[Math.min(pollCount++, statuses.length - 1)],
        )
      })

      const clickSpy = jest.fn()
      const link = { href: '', download: '', click: clickSpy } as any
      const createSpy = jest
        .spyOn(document, 'createElement')
        .mockReturnValue(link)
      const appendSpy = jest
        .spyOn(document.body, 'appendChild')
        .mockImplementation((node) => node as any)
      const removeSpy = jest
        .spyOn(document.body, 'removeChild')
        .mockImplementation((node) => node as any)

      const onStatus = jest.fn()
      await projectsAPI.runProjectExportJob(
        'proj-1',
        'json',
        { onStatus },
        { pollIntervalMs: 1 },
      )

      expect(apiClient.post).toHaveBeenCalledWith(
        '/projects/proj-1/exports?format=json',
        undefined,
      )
      // pending → running → completed: three status callbacks.
      expect(onStatus).toHaveBeenCalledTimes(3)
      // The presigned URL drives a direct browser download (bypasses JS heap).
      expect(link.href).toBe('https://storage/presigned')
      expect(clickSpy).toHaveBeenCalledTimes(1)

      createSpy.mockRestore()
      appendSpy.mockRestore()
      removeSpy.mockRestore()
    })

    it('runProjectExportJob throws the worker error message when the job fails', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-x',
        status: 'pending',
      })
      ;(apiClient.get as jest.Mock).mockResolvedValue({
        job_id: 'job-x',
        project_id: 'proj-1',
        status: 'failed',
        progress: 0,
        error_message: 'boom in worker',
      })

      await expect(
        projectsAPI.runProjectExportJob('proj-1', 'json', undefined, {
          pollIntervalMs: 1,
        }),
      ).rejects.toThrow('boom in worker')
    })

    it('runProjectExportJob aborts polling when the signal is already aborted', async () => {
      ;(apiClient.post as jest.Mock).mockResolvedValue({
        job_id: 'job-a',
        status: 'pending',
      })
      const controller = new AbortController()
      controller.abort()

      await expect(
        projectsAPI.runProjectExportJob('proj-1', 'json', undefined, {
          signal: controller.signal,
        }),
      ).rejects.toThrow(/abort/i)
    })
  })
})
