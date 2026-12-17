/**
 * @jest-environment jsdom
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { InviteLinks } from '../InviteLinks'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    locale: 'de',
  }),
}))

jest.mock('@/components/shared/QrCode', () => ({
  QrCode: ({ value, 'data-testid': testId }: any) => (
    <div data-testid={testId}>{value}</div>
  ),
}))

const mockList = jest.fn()
const mockCreate = jest.fn()
const mockRevoke = jest.fn()
jest.mock('@/lib/api/inviteLinks', () => {
  const actual = jest.requireActual('@/lib/api/inviteLinks')
  return {
    ...actual,
    inviteLinksAPI: {
      list: (...args: unknown[]) => mockList(...args),
      create: (...args: unknown[]) => mockCreate(...args),
      revoke: (...args: unknown[]) => mockRevoke(...args),
    },
  }
})

const future = new Date(Date.now() + 7 * 86400000).toISOString()

function link(overrides: Record<string, unknown> = {}) {
  return {
    id: 'l1',
    organization_id: 'org1',
    group_id: null,
    group_name: null,
    role: 'ANNOTATOR',
    group_role: null,
    label: 'Vorlesung',
    token: 'tok-1',
    status: 'active',
    expires_at: future,
    max_uses: 50,
    use_count: 3,
    joined_count: 2,
    pending_count: 1,
    created_at: future,
    created_by_name: 'Admin',
    revoked_at: null,
    ...overrides,
  }
}

describe('InviteLinks', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    Object.assign(navigator, {
      clipboard: { writeText: jest.fn().mockResolvedValue(undefined) },
    })
  })

  it('lists active links with their uses and the full link', async () => {
    mockList.mockResolvedValue([link()])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    expect(await screen.findByTestId('invite-link-l1')).toBeInTheDocument()
    expect(mockList).toHaveBeenCalledWith('org1', null)
    expect(screen.getByTestId('invite-link-uses-l1')).toHaveTextContent(
      'inviteLinks.usesOf {"count":3,"max":50}',
    )
    expect(screen.getByTestId('invite-link-uses-l1')).toHaveTextContent(
      'inviteLinks.pending {"count":1}',
    )
    expect(screen.getByTestId('invite-link-url-l1')).toHaveTextContent(
      `${window.location.origin}/join/tok-1`,
    )
  })

  it('creates an org link with the chosen role, expiry and cap', async () => {
    mockList.mockResolvedValue([])
    mockCreate.mockResolvedValue(link({ id: 'new', token: 'tok-new' }))
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))

    fireEvent.change(screen.getByTestId('invite-link-label-input'), {
      target: { value: ' Kurs ' },
    })
    fireEvent.change(screen.getByTestId('invite-link-max-uses-input'), {
      target: { value: '30' },
    })
    const inThirtyDays = new Date(Date.now() + 30 * 86400000)
    const day = [
      inThirtyDays.getFullYear(),
      String(inThirtyDays.getMonth() + 1).padStart(2, '0'),
      String(inThirtyDays.getDate()).padStart(2, '0'),
    ].join('-')
    fireEvent.change(screen.getByTestId('invite-link-expires-input'), {
      target: { value: day },
    })
    fireEvent.click(screen.getByTestId('invite-link-create-submit'))

    await waitFor(() => expect(mockCreate).toHaveBeenCalled())
    const body = mockCreate.mock.calls[0][0]
    expect(body).toMatchObject({
      organization_id: 'org1',
      role: 'ANNOTATOR',
      max_uses: 30,
      label: 'Kurs',
    })
    expect(body.group_id).toBeUndefined()
    // End of the chosen day in the viewer's zone.
    const expires = new Date(body.expires_at)
    expect(expires.getDate()).toBe(inThirtyDays.getDate())
    expect(expires.getHours()).toBe(23)
    // The new link opens with its QR code.
    expect(await screen.findByTestId('invite-link-qr-new')).toHaveTextContent(
      '/join/tok-new',
    )
  })

  it('creates a group link with the group role and the lowest org role', async () => {
    mockList.mockResolvedValue([])
    mockCreate.mockResolvedValue(link({ id: 'g', group_id: 'grp' }))
    render(
      <InviteLinks
        organizationId="org1"
        groupId="grp"
        targetName="Lehrstuhl"
      />,
    )
    await screen.findByTestId('invite-links-empty')
    expect(mockList).toHaveBeenCalledWith('org1', 'grp')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))
    fireEvent.click(screen.getByTestId('invite-link-create-submit'))
    await waitFor(() => expect(mockCreate).toHaveBeenCalled())
    expect(mockCreate.mock.calls[0][0]).toMatchObject({
      group_id: 'grp',
      group_role: 'ANNOTATOR',
      role: 'ANNOTATOR',
      max_uses: null,
    })
  })

  it('refuses a cap below one without calling the API', async () => {
    mockList.mockResolvedValue([])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))
    fireEvent.change(screen.getByTestId('invite-link-max-uses-input'), {
      target: { value: '0' },
    })
    fireEvent.click(screen.getByTestId('invite-link-create-submit'))
    // The field's own minimum stops the form before the API is called.
    expect(
      (screen.getByTestId('invite-link-max-uses-input') as HTMLInputElement)
        .validity.valid,
    ).toBe(false)
    expect(mockCreate).not.toHaveBeenCalled()
  })

  it('copies the link', async () => {
    mockList.mockResolvedValue([link()])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    fireEvent.click(await screen.findByTestId('invite-link-copy-l1'))
    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
        `${window.location.origin}/join/tok-1`,
      ),
    )
    expect(
      await screen.findByText('inviteLinks.copied', { exact: false }),
    ).toBeInTheDocument()
  })

  it('shows and hides the QR code', async () => {
    mockList.mockResolvedValue([link()])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    fireEvent.click(await screen.findByTestId('invite-link-qr-toggle-l1'))
    expect(screen.getByTestId('invite-link-qr-l1')).toHaveTextContent(
      '/join/tok-1',
    )
    fireEvent.click(screen.getByTestId('invite-link-qr-toggle-l1'))
    expect(screen.queryByTestId('invite-link-qr-l1')).toBeNull()
  })

  it('revokes only after confirming and moves the link to the ended ones', async () => {
    mockList.mockResolvedValue([link()])
    mockRevoke.mockResolvedValue(link({ status: 'revoked', token: null }))
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    fireEvent.click(await screen.findByTestId('invite-link-revoke-l1'))
    expect(mockRevoke).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('invite-link-revoke-confirm-l1'))
    await waitFor(() => expect(mockRevoke).toHaveBeenCalledWith('l1'))
    expect(await screen.findByTestId('invite-links-empty')).toBeInTheDocument()
    expect(screen.getByTestId('invite-links-ended')).toBeInTheDocument()
  })

  it('explains a link nobody can join any more', async () => {
    mockList.mockResolvedValue([link({ status: 'invalid', token: null })])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.ended'))
    expect(screen.getByTestId('invite-link-invalid-l1')).toHaveTextContent(
      'inviteLinks.invalidHint',
    )
    expect(screen.queryByTestId('invite-link-copy-l1')).toBeNull()
  })

  it('shows ended links without a token or actions', async () => {
    mockList.mockResolvedValue([link({ status: 'expired', token: null })])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.ended'))
    expect(screen.getByTestId('invite-link-status-l1')).toHaveTextContent(
      'inviteLinks.status.expired',
    )
    expect(screen.queryByTestId('invite-link-copy-l1')).toBeNull()
    expect(screen.queryByTestId('invite-link-url-l1')).toBeNull()
  })
})
