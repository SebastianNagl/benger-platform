/**
 * The registration form's account check and the invite link helpers.
 */

const mockPost = jest.fn()
jest.mock('@/lib/api', () => ({
  __esModule: true,
  default: { post: (...args: unknown[]) => mockPost(...args) },
}))

import { inviteLinkTargetName } from '../inviteLinks'
import { signupAPI } from '../signup'

describe('signupAPI.checkAvailability', () => {
  it('asks the API about the username and the address', async () => {
    mockPost.mockResolvedValue({ username_taken: false, email_taken: true })
    await expect(
      signupAPI.checkAvailability({ username: 'nora', email: 'n@x.de' }),
    ).resolves.toEqual({ username_taken: false, email_taken: true })
    expect(mockPost).toHaveBeenCalledWith('/auth/signup/check', {
      username: 'nora',
      email: 'n@x.de',
    })
  })
})

describe('inviteLinkTargetName', () => {
  const t = (key: string, vars?: Record<string, string | number>) =>
    `${key} ${JSON.stringify(vars ?? {})}`

  it('is the organization for an organization link', () => {
    expect(
      inviteLinkTargetName({ organization_name: 'Uni', group_name: null }, t),
    ).toBe('Uni')
  })

  it('names group and organization for a group link', () => {
    expect(
      inviteLinkTargetName(
        { organization_name: 'Uni', group_name: 'Lehrstuhl A' },
        t,
      ),
    ).toBe('joinLink.targetGroup {"group":"Lehrstuhl A","organization":"Uni"}')
  })
})
