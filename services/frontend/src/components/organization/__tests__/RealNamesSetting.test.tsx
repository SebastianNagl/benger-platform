/**
 * @jest-environment jsdom
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import { annotatorLabel } from '@/lib/utils/displayName'
import {
  GroupRealNamesSetting,
  OrgRealNamesSetting,
  RealNameMarker,
} from '../RealNamesSetting'

const mockGetOrganization = jest.fn()
const mockGetEvents = jest.fn()
const mockUpdateOrg = jest.fn()
const mockUpdateGroup = jest.fn()
const mockAddToast = jest.fn()

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))
jest.mock('@/lib/api/organizations', () => ({
  organizationsAPI: {
    getOrganization: (...args: unknown[]) => mockGetOrganization(...args),
    getOrganizationSettingEvents: (...args: unknown[]) =>
      mockGetEvents(...args),
    updateOrganizationRealNames: (...args: unknown[]) => mockUpdateOrg(...args),
    updateGroupRealNames: (...args: unknown[]) => mockUpdateGroup(...args),
  },
}))

const EVENT = {
  id: 'e1',
  organization_id: 'o1',
  group_id: 'g1',
  group_name: 'Kurs A',
  setting: 'admins_see_real_names',
  old_value: false,
  new_value: true,
  actor_user_id: 'u1',
  actor_name: 'Org Admin',
  created_at: '2026-12-01T10:00:00Z',
}

beforeEach(() => {
  mockGetOrganization.mockReset()
  mockGetEvents.mockReset()
  mockUpdateOrg.mockReset()
  mockUpdateGroup.mockReset()
  mockAddToast.mockReset()
})

describe('OrgRealNamesSetting', () => {
  it('starts off, turns on and reloads the history', async () => {
    mockGetOrganization.mockResolvedValue({
      id: 'o1',
      admins_see_real_names: false,
    })
    mockGetEvents.mockResolvedValueOnce([]).mockResolvedValueOnce([EVENT])
    mockUpdateOrg.mockResolvedValue({
      organization_id: 'o1',
      admins_see_real_names: true,
    })
    render(<OrgRealNamesSetting organizationId="o1" />)

    const toggle = await screen.findByRole('switch')
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(
      screen.getByText(/sehen die Admins dieser Organisation/),
    ).toBeInTheDocument()

    fireEvent.click(toggle)
    await waitFor(() =>
      expect(screen.getByRole('switch')).toHaveAttribute(
        'aria-checked',
        'true',
      ),
    )
    expect(mockUpdateOrg).toHaveBeenCalledWith('o1', true)
    expect(mockAddToast).toHaveBeenCalledWith(
      'Klarnamen für Admins eingeschaltet',
      'success',
    )

    fireEvent.click(screen.getByTestId('org-real-names-history-toggle'))
    expect(screen.getByTestId('org-real-names-history')).toHaveTextContent(
      'Org Admin hat den Schalter eingeschaltet (Gruppe Kurs A)',
    )
  })

  it('a failed save keeps the switch as it was', async () => {
    jest.spyOn(console, 'error').mockImplementation(() => {})
    mockGetOrganization.mockResolvedValue({
      id: 'o1',
      admins_see_real_names: false,
    })
    mockGetEvents.mockResolvedValue([])
    mockUpdateOrg.mockRejectedValue(new Error('403'))
    render(<OrgRealNamesSetting organizationId="o1" />)

    fireEvent.click(await screen.findByRole('switch'))
    await waitFor(() =>
      expect(mockAddToast).toHaveBeenCalledWith(expect.any(String), 'error'),
    )
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
  })

  it('renders nothing when the viewer may not read the setting', async () => {
    jest.spyOn(console, 'error').mockImplementation(() => {})
    mockGetOrganization.mockRejectedValue(new Error('403'))
    mockGetEvents.mockRejectedValue(new Error('403'))
    const { container } = render(<OrgRealNamesSetting organizationId="o1" />)
    await waitFor(() => expect(mockGetOrganization).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})

describe('GroupRealNamesSetting', () => {
  it('saves the group switch and reports it', async () => {
    mockUpdateGroup.mockResolvedValue({ admins_see_real_names: true })
    const onSaved = jest.fn()
    render(
      <GroupRealNamesSetting
        organizationId="o1"
        groupId="g1"
        enabled={false}
        onSaved={onSaved}
      />,
    )
    expect(
      screen.getByText(/sehen die Admins dieser Gruppe/),
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch'))
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(true))
    expect(mockUpdateGroup).toHaveBeenCalledWith('o1', 'g1', true)
  })
})

describe('RealNameMarker', () => {
  it('shows only for names revealed by a switch', () => {
    const { container, rerender } = render(<RealNameMarker />)
    expect(container).toBeEmptyDOMElement()
    rerender(<RealNameMarker shown data-testid="m" />)
    expect(screen.getByTestId('m')).toHaveTextContent('Klarname')
  })
})

describe('annotatorLabel', () => {
  it('prefers the server label and falls back to the column id', () => {
    expect(annotatorLabel('annotator:Kluge Eule', 'Annotator: Lena Lms')).toBe(
      'Lena Lms',
    )
    expect(annotatorLabel('annotator:Kluge Eule', undefined)).toBe('Kluge Eule')
    expect(annotatorLabel('annotator:Kluge Eule', 'Something else')).toBe(
      'Kluge Eule',
    )
  })
})
