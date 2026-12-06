import apiClient from '@/lib/api'
import { projectsAPI } from '../projects'

jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: { put: jest.fn() },
}))

beforeEach(() => jest.clearAllMocks())

it('orders background and manual writes to the same task so older text cannot overwrite Save', async () => {
  let finishBackground!: () => void
  jest
    .mocked(apiClient.put)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finishBackground = () => resolve(undefined)
      }),
    )
    .mockResolvedValueOnce(undefined)
  const background = projectsAPI.saveDraft('project', 'task', [
    { value: 'old' },
  ])
  const manual = projectsAPI.saveDraft('project', 'task', [{ value: 'new' }])
  await Promise.resolve()
  await Promise.resolve()
  expect(apiClient.put).toHaveBeenCalledTimes(1)
  finishBackground()
  await Promise.all([background, manual])
  expect(apiClient.put).toHaveBeenNthCalledWith(
    2,
    '/projects/project/tasks/task/draft',
    { result: [{ value: 'new' }] },
  )
})

it('does not let a failed background write prevent the next manual save', async () => {
  jest
    .mocked(apiClient.put)
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(undefined)
  const background = projectsAPI.saveDraft('project', 'task', [
    { value: 'old' },
  ])
  const manual = projectsAPI.saveDraft('project', 'task', [{ value: 'new' }])
  await expect(background).rejects.toThrow('offline')
  await expect(manual).resolves.toBeUndefined()
  expect(apiClient.put).toHaveBeenCalledTimes(2)
})

it('saves different tasks independently', async () => {
  let finish!: () => void
  jest
    .mocked(apiClient.put)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = () => resolve(undefined)
      }),
    )
    .mockResolvedValue(undefined)
  const first = projectsAPI.saveDraft('project', 'first', [])
  await projectsAPI.saveDraft('project', 'second', [])
  expect(apiClient.put).toHaveBeenCalledTimes(2)
  finish()
  await first
})
