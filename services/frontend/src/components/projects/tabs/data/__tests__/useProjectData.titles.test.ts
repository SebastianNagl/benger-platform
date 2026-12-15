/**
 * useProjectData: sorting by title on the server and applying a saved title
 * to one row in place (core 2.125).
 * @jest-environment jsdom
 */

import { act, renderHook, waitFor } from '@testing-library/react'

import { projectsAPI } from '@/lib/api/projects'

import { useProjectData } from '../useProjectData'

jest.unmock('@/hooks/useColumnSettings')
jest.unmock('@/lib/api/projects')

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: { getTasksPage: jest.fn() },
}))

const row = (id: string, title: string | null) => ({
  id,
  inner_id: Number(id.slice(-1)),
  title,
  data: {},
})

describe('useProjectData titles', () => {
  beforeEach(() => {
    localStorage.clear()
    ;(projectsAPI.getTasksPage as jest.Mock).mockResolvedValue({
      items: [row('task-1', 'Klausur A'), row('task-2', null)],
      total: 2,
      page: 1,
      page_size: 50,
      pages: 1,
    })
  })

  it('asks the server to sort by title', async () => {
    const { result } = renderHook(() =>
      useProjectData({ projectId: 'p1', userId: 'u1' }),
    )
    await waitFor(() => expect(result.current.tasks).toHaveLength(2))

    act(() => result.current.setSortBy('title'))

    await waitFor(() =>
      expect(projectsAPI.getTasksPage).toHaveBeenLastCalledWith(
        'p1',
        expect.objectContaining({ sortBy: 'title' }),
      ),
    )
    expect(result.current.serverSortBy).toBe('title')
  })

  it('applies a saved title to its row only', async () => {
    const { result } = renderHook(() =>
      useProjectData({ projectId: 'p1', userId: 'u1' }),
    )
    await waitFor(() => expect(result.current.tasks).toHaveLength(2))
    const calls = (projectsAPI.getTasksPage as jest.Mock).mock.calls.length

    act(() =>
      result.current.updateTaskInPlace('task-2', { title: 'Klausur B' }),
    )

    expect(result.current.tasks.map((t) => t.title)).toEqual([
      'Klausur A',
      'Klausur B',
    ])
    expect(result.current.filteredTasks.map((t) => t.title)).toEqual([
      'Klausur A',
      'Klausur B',
    ])
    // No refetch: the page and its order stay as they are.
    expect(projectsAPI.getTasksPage).toHaveBeenCalledTimes(calls)
  })
})
