/**
 * @jest-environment jsdom
 *
 * useMemberOrganizationsPassing: the user's member organizations that pass
 * the caller's check, by display name.
 */
import { renderHook, waitFor } from '@testing-library/react'

const mockAuth: { organizations: any[] } = { organizations: [] }
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => mockAuth,
}))

import { useMemberOrganizationsPassing } from '../useMemberOrganizationsPassing'

beforeEach(() => {
  mockAuth.organizations = [
    { id: 'o1', name: 'alpha', display_name: 'Alpha', role: 'CONTRIBUTOR' },
    { id: 'o2', name: 'Beta', role: 'ANNOTATOR' },
    { id: 'o3', name: 'Other', role: null },
  ]
})

describe('useMemberOrganizationsPassing', () => {
  it('names the member organizations that pass, skipping failed checks', async () => {
    const check = jest.fn((id: string) =>
      id === 'o1'
        ? Promise.resolve(true)
        : id === 'o2'
          ? Promise.reject(new Error('403'))
          : Promise.resolve(false),
    )
    const { result } = renderHook(() =>
      useMemberOrganizationsPassing({ enabled: true, check }),
    )
    await waitFor(() => expect(result.current).toEqual(['Alpha']))
    // Only memberships are checked, never an org listed without a role.
    expect(check.mock.calls.map(([id]) => id)).toEqual(['o1', 'o2'])
  })

  it('falls back to the name without a display name', async () => {
    const { result } = renderHook(() =>
      useMemberOrganizationsPassing({
        enabled: true,
        check: (id) => Promise.resolve(id === 'o2'),
      }),
    )
    await waitFor(() => expect(result.current).toEqual(['Beta']))
  })

  it('checks nothing while disabled and answers an empty list', () => {
    const check = jest.fn(() => Promise.resolve(true))
    const { result } = renderHook(() =>
      useMemberOrganizationsPassing({ enabled: false, check }),
    )
    expect(check).not.toHaveBeenCalled()
    expect(result.current).toEqual([])
  })

  it('does not check again when only the check function changes identity', async () => {
    const calls: string[] = []
    const { result, rerender } = renderHook(() =>
      useMemberOrganizationsPassing({
        enabled: true,
        check: (id) => {
          calls.push(id)
          return Promise.resolve(true)
        },
      }),
    )
    await waitFor(() => expect(result.current).toEqual(['Alpha', 'Beta']))
    rerender()
    rerender()
    expect(calls).toEqual(['o1', 'o2'])
  })
})
