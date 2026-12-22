/**
 * @jest-environment jsdom
 */

import { announceNotification } from '@/hooks/useRefreshOnActivity'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
const mockSetAlias = jest.fn()
jest.mock('@/lib/api/inviteLinks', () => {
  const actual = jest.requireActual('@/lib/api/inviteLinks')
  return {
    ...actual,
    inviteLinksAPI: {
      list: (...args: unknown[]) => mockList(...args),
      create: (...args: unknown[]) => mockCreate(...args),
      revoke: (...args: unknown[]) => mockRevoke(...args),
      setAlias: (...args: unknown[]) => mockSetAlias(...args),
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
    alias: null,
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
      'inviteLinks.pendingOne',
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

  it('counts one join in the singular and many in the plural', async () => {
    mockList.mockResolvedValue([
      link({ id: 'one', max_uses: null, use_count: 1, pending_count: 0 }),
      link({ id: 'two', max_uses: null, use_count: 2, pending_count: 2 }),
    ])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    expect(await screen.findByTestId('invite-link-uses-one')).toHaveTextContent(
      'inviteLinks.usesOne',
    )
    expect(screen.getByTestId('invite-link-uses-two')).toHaveTextContent(
      'inviteLinks.uses {"count":2} · inviteLinks.pending {"count":2}',
    )
  })

  it('names the group and both roles of a group link in the org list', async () => {
    mockList.mockResolvedValue([
      link({
        group_id: 'g1',
        group_name: 'Lehrstuhl A',
        group_role: 'CONTRIBUTOR',
      }),
    ])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    const grants = await screen.findByTestId('invite-link-grants-l1')
    expect(grants).toHaveTextContent(
      'inviteLinks.grantsGroup {"group":"Lehrstuhl A"}',
    )
    expect(grants).toHaveTextContent(
      'inviteLinks.grantsGroupRole {"role":"admin.organizations.roleContributor"}',
    )
    expect(grants).toHaveTextContent(
      'inviteLinks.grantsOrgRole {"role":"admin.organizations.roleAnnotator"}',
    )
  })

  it('leaves out the group name inside the group itself', async () => {
    mockList.mockResolvedValue([
      link({
        group_id: 'g1',
        group_name: 'Lehrstuhl A',
        group_role: 'ANNOTATOR',
      }),
    ])
    render(<InviteLinks organizationId="org1" groupId="g1" targetName="A" />)
    const grants = await screen.findByTestId('invite-link-grants-l1')
    expect(grants).not.toHaveTextContent('inviteLinks.grantsGroup ')
    expect(grants).toHaveTextContent('inviteLinks.grantsOrgRole')
  })

  it('creates a link without an expiry date', async () => {
    mockList.mockResolvedValue([])
    mockCreate.mockResolvedValue(
      link({ id: 'open', token: 'tok-open', expires_at: null }),
    )
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))

    const date = screen.getByTestId(
      'invite-link-expires-input',
    ) as HTMLInputElement
    expect(date).not.toBeDisabled()
    fireEvent.click(screen.getByTestId('invite-link-no-expiry-checkbox'))
    expect(date).toBeDisabled()
    expect(date.required).toBe(false)
    fireEvent.click(screen.getByTestId('invite-link-create-submit'))

    await waitFor(() => expect(mockCreate).toHaveBeenCalled())
    expect(mockCreate.mock.calls[0][0].expires_at).toBeNull()
    expect(
      await screen.findByTestId('invite-link-grants-open'),
    ).toHaveTextContent('inviteLinks.noExpiry')
  })

  it('offers dates from tomorrow on with no upper bound', async () => {
    mockList.mockResolvedValue([])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))
    const date = screen.getByTestId(
      'invite-link-expires-input',
    ) as HTMLInputElement
    const tomorrow = new Date()
    tomorrow.setDate(tomorrow.getDate() + 1)
    const iso = (d: Date) =>
      [
        d.getFullYear(),
        String(d.getMonth() + 1).padStart(2, '0'),
        String(d.getDate()).padStart(2, '0'),
      ].join('-')
    expect(date.min).toBe(iso(tomorrow))
    expect(date.max).toBe('')

    // Today is refused before the API is asked.
    fireEvent.change(date, { target: { value: iso(new Date()) } })
    fireEvent.submit(date.closest('form') as HTMLFormElement)
    expect(await screen.findByTestId('invite-links-message')).toHaveTextContent(
      'inviteLinks.errors.expiry',
    )
    expect(mockCreate).not.toHaveBeenCalled()

    // Years ahead is fine.
    mockCreate.mockResolvedValue(link({ id: 'far' }))
    fireEvent.change(date, { target: { value: '2036-06-30' } })
    fireEvent.click(screen.getByTestId('invite-link-create-submit'))
    await waitFor(() => expect(mockCreate).toHaveBeenCalled())
    expect(new Date(mockCreate.mock.calls[0][0].expires_at).getFullYear()).toBe(
      2036,
    )
  })

  it('reports an expiry the API refuses as too soon', async () => {
    mockList.mockResolvedValue([])
    mockCreate.mockRejectedValue({
      response: { data: { detail: { code: 'expiry_too_soon', min_days: 1 } } },
    })
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))
    fireEvent.click(screen.getByTestId('invite-link-create-submit'))
    expect(await screen.findByTestId('invite-links-message')).toHaveTextContent(
      'inviteLinks.errors.expiry',
    )
  })

  it('lists a link without an expiry date as such', async () => {
    mockList.mockResolvedValue([link({ expires_at: null })])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    const grants = await screen.findByTestId('invite-link-grants-l1')
    expect(grants).toHaveTextContent('inviteLinks.noExpiry')
    expect(grants).not.toHaveTextContent('inviteLinks.validUntil')
  })

  it('bounds the cap with a minimum below its maximum', async () => {
    mockList.mockResolvedValue([])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-links-empty')
    fireEvent.click(screen.getByText('inviteLinks.createTitle'))
    const input = screen.getByTestId(
      'invite-link-max-uses-input',
    ) as HTMLInputElement
    expect(Number(input.min)).toBe(1)
    expect(Number(input.max)).toBe(100000)
    fireEvent.change(input, { target: { value: '100001' } })
    fireEvent.submit(input.closest('form') as HTMLFormElement)
    expect(await screen.findByTestId('invite-links-message')).toHaveTextContent(
      'inviteLinks.errors.maxUses',
    )
    expect(mockCreate).not.toHaveBeenCalled()
  })

  it('refreshes the counts after a join notification, keeping the list', async () => {
    mockList.mockResolvedValueOnce([link({ use_count: 3 })])
    mockList.mockResolvedValueOnce([link({ use_count: 4 })])
    render(<InviteLinks organizationId="org1" targetName="Uni" />)
    await screen.findByTestId('invite-link-l1')
    act(() => {
      announceNotification({ type: 'organization_invitation_accepted' })
    })
    await waitFor(() =>
      expect(screen.getByTestId('invite-link-uses-l1')).toHaveTextContent(
        'inviteLinks.usesOf {"count":4,"max":50}',
      ),
    )
    expect(mockList).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('inviteLinks.loading')).toBeNull()
  })

  it('ignores other notifications', async () => {
    jest.useFakeTimers()
    try {
      mockList.mockResolvedValue([link()])
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      await act(async () => {
        await Promise.resolve()
      })
      act(() => {
        announceNotification({ type: 'evaluation_completed' })
        jest.advanceTimersByTime(2000)
      })
      expect(mockList).toHaveBeenCalledTimes(1)
    } finally {
      jest.useRealTimers()
    }
  })

  describe('short name', () => {
    const origin = window.location.origin

    it('creates a link with a short name, typed in any case', async () => {
      mockList.mockResolvedValue([])
      mockCreate.mockResolvedValue(
        link({ id: 'new', token: 'tok-new', alias: 'probeklausur' }),
      )
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      await screen.findByTestId('invite-links-empty')
      fireEvent.click(screen.getByText('inviteLinks.createTitle'))
      const input = screen.getByTestId(
        'invite-link-alias-input',
      ) as HTMLInputElement
      expect(screen.getByText('inviteLinks.aliasHint')).toBeInTheDocument()
      fireEvent.change(input, { target: { value: 'Probeklausur' } })
      expect(input.value).toBe('probeklausur')
      expect(
        screen.getByText(
          `inviteLinks.aliasPreview {"url":"${origin}/join/probeklausur"}`,
        ),
      ).toBeInTheDocument()
      fireEvent.click(screen.getByTestId('invite-link-create-submit'))

      await waitFor(() => expect(mockCreate).toHaveBeenCalled())
      expect(mockCreate.mock.calls[0][0].alias).toBe('probeklausur')
      // The new link opens with the QR code of its short address.
      expect(await screen.findByTestId('invite-link-qr-new')).toHaveTextContent(
        `${origin}/join/probeklausur`,
      )
    })

    it('creates a link without a short name by default', async () => {
      mockList.mockResolvedValue([])
      mockCreate.mockResolvedValue(link({ id: 'new' }))
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      await screen.findByTestId('invite-links-empty')
      fireEvent.click(screen.getByText('inviteLinks.createTitle'))
      fireEvent.click(screen.getByTestId('invite-link-create-submit'))
      await waitFor(() => expect(mockCreate).toHaveBeenCalled())
      expect(mockCreate.mock.calls[0][0].alias).toBeNull()
    })

    it.each(['ab', 'kurs_a', '-kurs', 'kurs--a'])(
      'refuses the malformed short name %s before asking the API',
      async (value) => {
        mockList.mockResolvedValue([])
        render(<InviteLinks organizationId="org1" targetName="Uni" />)
        await screen.findByTestId('invite-links-empty')
        fireEvent.click(screen.getByText('inviteLinks.createTitle'))
        fireEvent.change(screen.getByTestId('invite-link-alias-input'), {
          target: { value },
        })
        fireEvent.click(screen.getByTestId('invite-link-create-submit'))
        expect(
          await screen.findByTestId('invite-links-message'),
        ).toHaveTextContent('inviteLinks.errors.aliasInvalid')
        expect(mockCreate).not.toHaveBeenCalled()
      },
    )

    it.each([
      ['invite_link_alias_taken', 'inviteLinks.errors.aliasTaken'],
      ['invite_link_alias_reserved', 'inviteLinks.errors.aliasReserved'],
    ])('explains the refusal %s', async (code, key) => {
      mockList.mockResolvedValue([])
      mockCreate.mockRejectedValue({ response: { data: { detail: { code } } } })
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      await screen.findByTestId('invite-links-empty')
      fireEvent.click(screen.getByText('inviteLinks.createTitle'))
      fireEvent.change(screen.getByTestId('invite-link-alias-input'), {
        target: { value: 'probeklausur' },
      })
      fireEvent.click(screen.getByTestId('invite-link-create-submit'))
      expect(
        await screen.findByTestId('invite-links-message'),
      ).toHaveTextContent(key)
    })

    it('hands out the short address of a link that has one', async () => {
      mockList.mockResolvedValue([link({ alias: 'probeklausur' })])
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      expect(
        await screen.findByTestId('invite-link-alias-url-l1'),
      ).toHaveTextContent(`${origin}/join/probeklausur`)
      // The token address keeps working and stays visible.
      expect(screen.getByTestId('invite-link-url-l1')).toHaveTextContent(
        `${origin}/join/tok-1`,
      )
      fireEvent.click(screen.getByTestId('invite-link-copy-l1'))
      await waitFor(() =>
        expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
          `${origin}/join/probeklausur`,
        ),
      )
      fireEvent.click(screen.getByTestId('invite-link-qr-toggle-l1'))
      expect(screen.getByTestId('invite-link-qr-l1')).toHaveTextContent(
        `${origin}/join/probeklausur`,
      )
    })

    it('gives an existing link a short name', async () => {
      mockList.mockResolvedValue([link()])
      mockSetAlias.mockResolvedValue(link({ alias: 'probeklausur' }))
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      const edit = await screen.findByTestId('invite-link-alias-edit-l1')
      expect(edit).toHaveTextContent('inviteLinks.aliasSet')
      expect(screen.queryByTestId('invite-link-alias-url-l1')).toBeNull()
      fireEvent.click(edit)
      const save = screen.getByTestId('invite-link-alias-save-l1')
      // Nothing to save yet.
      expect(save).toBeDisabled()
      expect(screen.queryByTestId('invite-link-alias-remove-l1')).toBeNull()
      fireEvent.change(screen.getByTestId('invite-link-alias-input-l1'), {
        target: { value: 'ProbeKlausur' },
      })
      fireEvent.click(save)

      await waitFor(() =>
        expect(mockSetAlias).toHaveBeenCalledWith('l1', 'probeklausur'),
      )
      expect(
        await screen.findByTestId('invite-link-alias-url-l1'),
      ).toHaveTextContent(`${origin}/join/probeklausur`)
      expect(screen.getByTestId('invite-links-message')).toHaveTextContent(
        'inviteLinks.aliasSaved',
      )
      expect(screen.queryByTestId('invite-link-alias-form-l1')).toBeNull()
      expect(screen.getByTestId('invite-link-alias-edit-l1')).toHaveTextContent(
        'inviteLinks.aliasChange',
      )
    })

    it('removes the short name of a link', async () => {
      mockList.mockResolvedValue([link({ alias: 'probeklausur' })])
      mockSetAlias.mockResolvedValue(link({ alias: null }))
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      fireEvent.click(await screen.findByTestId('invite-link-alias-edit-l1'))
      expect(
        (screen.getByTestId('invite-link-alias-input-l1') as HTMLInputElement)
          .value,
      ).toBe('probeklausur')
      fireEvent.click(screen.getByTestId('invite-link-alias-remove-l1'))
      await waitFor(() => expect(mockSetAlias).toHaveBeenCalledWith('l1', null))
      expect(
        await screen.findByTestId('invite-links-message'),
      ).toHaveTextContent('inviteLinks.aliasRemoved')
      expect(screen.queryByTestId('invite-link-alias-url-l1')).toBeNull()
    })

    it('keeps the editor open when the API refuses the short name', async () => {
      mockList.mockResolvedValue([link()])
      mockSetAlias.mockRejectedValue({
        response: { data: { detail: { code: 'invite_link_alias_taken' } } },
      })
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      fireEvent.click(await screen.findByTestId('invite-link-alias-edit-l1'))
      fireEvent.change(screen.getByTestId('invite-link-alias-input-l1'), {
        target: { value: 'probeklausur' },
      })
      fireEvent.click(screen.getByTestId('invite-link-alias-save-l1'))
      expect(
        await screen.findByTestId('invite-links-message'),
      ).toHaveTextContent('inviteLinks.errors.aliasTaken')
      expect(
        screen.getByTestId('invite-link-alias-form-l1'),
      ).toBeInTheDocument()
    })

    it('offers no short name on an ended link', async () => {
      mockList.mockResolvedValue([
        link({ status: 'revoked', token: null, alias: 'probeklausur' }),
      ])
      render(<InviteLinks organizationId="org1" targetName="Uni" />)
      await screen.findByTestId('invite-links-empty')
      fireEvent.click(screen.getByText('inviteLinks.ended'))
      expect(screen.queryByTestId('invite-link-alias-edit-l1')).toBeNull()
      expect(screen.queryByTestId('invite-link-alias-url-l1')).toBeNull()
    })
  })
})
