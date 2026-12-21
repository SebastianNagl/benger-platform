/**
 * freshGet: a GET that skips the API client's response cache, for pollers.
 */
const mockInvalidate = jest.fn()
const mockGet = jest.fn()
jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: {
    invalidateCache: (...a: unknown[]) => mockInvalidate(...a),
    get: (...a: unknown[]) => mockGet(...a),
  },
}))

import { freshGet } from '../freshGet'

it('drops the cached answer of the path, then reads it', async () => {
  const order: string[] = []
  mockInvalidate.mockImplementation(() => order.push('invalidate'))
  mockGet.mockImplementation(async () => {
    order.push('get')
    return { status: 'done' }
  })
  await expect(freshGet('/jobs/1')).resolves.toEqual({ status: 'done' })
  expect(mockInvalidate).toHaveBeenCalledWith('/jobs/1')
  expect(mockGet).toHaveBeenCalledWith('/jobs/1')
  expect(order).toEqual(['invalidate', 'get'])
})
