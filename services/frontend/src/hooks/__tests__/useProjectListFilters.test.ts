/**
 * Tests for useProjectListFilters: the project list's filters are restored
 * per user, a blocked or corrupt storage falls back to the
 * defaults, and setting the defaults forgets the stored entry.
 *
 * @jest-environment jsdom
 */

import { act, renderHook } from '@testing-library/react'
import {
  DEFAULT_PROJECT_LIST_FILTERS,
  isDefaultProjectListFilters,
  projectListFiltersStorageKey,
  useProjectListFilters,
} from '../useProjectListFilters'

const key = (user = 'user-1') => projectListFiltersStorageKey(user)

describe('useProjectListFilters', () => {
  beforeEach(() => {
    window.localStorage.clear()
    jest.restoreAllMocks()
  })

  it('starts from the defaults when nothing is stored', () => {
    const { result } = renderHook(() => useProjectListFilters('user-1'))

    expect(result.current.ready).toBe(true)
    expect(result.current.filters).toEqual(DEFAULT_PROJECT_LIST_FILTERS)
  })

  it('restores stored filters', () => {
    const stored = {
      search: 'Vertrag',
      sortField: 'title',
      sortOrder: 'asc',
      includeAllPrivate: true,
    }
    window.localStorage.setItem(key(), JSON.stringify(stored))

    const { result } = renderHook(() => useProjectListFilters('user-1'))

    expect(result.current.ready).toBe(true)
    expect(result.current.filters).toEqual(stored)
  })

  it('keeps users apart', () => {
    window.localStorage.setItem(
      key('user-1'),
      JSON.stringify({ search: 'mine' }),
    )

    const { result } = renderHook(() => useProjectListFilters('user-2'))

    expect(result.current.filters.search).toBe('')
  })

  it('switches to the filters of the next user when the user changes', () => {
    window.localStorage.setItem(
      key('user-2'),
      JSON.stringify({ sortField: 'progress' }),
    )
    const { result, rerender } = renderHook(
      ({ user }) => useProjectListFilters(user),
      { initialProps: { user: 'user-1' } },
    )
    expect(result.current.filters.sortField).toBe('created_at')

    rerender({ user: 'user-2' })

    expect(result.current.ready).toBe(true)
    expect(result.current.filters.sortField).toBe('progress')
  })

  it('replaces invalid stored values with the defaults', () => {
    window.localStorage.setItem(
      key(),
      JSON.stringify({
        search: 42,
        sortField: 'dropped_column',
        sortOrder: 'sideways',
        includeAllPrivate: 'yes',
      }),
    )

    const { result } = renderHook(() => useProjectListFilters('user-1'))

    expect(result.current.filters).toEqual(DEFAULT_PROJECT_LIST_FILTERS)
  })

  it('falls back to the defaults on a corrupt entry', () => {
    window.localStorage.setItem(key(), '{not json')

    const { result } = renderHook(() => useProjectListFilters('user-1'))

    expect(result.current.ready).toBe(true)
    expect(result.current.filters).toEqual(DEFAULT_PROJECT_LIST_FILTERS)
  })

  it('works without storage when the browser blocks it', () => {
    jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    jest.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })

    const { result } = renderHook(() => useProjectListFilters('user-1'))
    expect(result.current.ready).toBe(true)
    expect(result.current.filters).toEqual(DEFAULT_PROJECT_LIST_FILTERS)

    act(() => result.current.setFilters({ search: 'still applies' }))

    expect(result.current.filters.search).toBe('still applies')
  })

  it('persists changes and merges partial updates', () => {
    const { result } = renderHook(() => useProjectListFilters('user-1'))

    act(() => result.current.setFilters({ sortField: 'title' }))
    act(() => result.current.setFilters({ sortOrder: 'asc' }))

    expect(result.current.filters).toEqual({
      ...DEFAULT_PROJECT_LIST_FILTERS,
      sortField: 'title',
      sortOrder: 'asc',
    })
    expect(JSON.parse(window.localStorage.getItem(key())!)).toEqual(
      result.current.filters,
    )
  })

  it('setting the defaults removes the stored entry', () => {
    window.localStorage.setItem(
      key(),
      JSON.stringify({ search: 'x', includeAllPrivate: true }),
    )
    const { result } = renderHook(() => useProjectListFilters('user-1'))

    act(() => result.current.setFilters(DEFAULT_PROJECT_LIST_FILTERS))

    expect(result.current.filters).toEqual(DEFAULT_PROJECT_LIST_FILTERS)
    expect(window.localStorage.getItem(key())).toBeNull()
  })

  it('applies but does not store filters without a signed-in user', () => {
    const { result } = renderHook(() => useProjectListFilters(undefined))
    expect(result.current.ready).toBe(true)

    act(() => result.current.setFilters({ search: 'guest' }))

    expect(result.current.filters.search).toBe('guest')
    expect(window.localStorage.length).toBe(0)
  })

  it('treats a whitespace-only search as no filter', () => {
    expect(
      isDefaultProjectListFilters({
        ...DEFAULT_PROJECT_LIST_FILTERS,
        search: '   ',
      }),
    ).toBe(true)
    expect(
      isDefaultProjectListFilters({
        ...DEFAULT_PROJECT_LIST_FILTERS,
        sortOrder: 'asc',
      }),
    ).toBe(false)
  })
})
