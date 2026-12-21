/**
 * ProjectLockedCard: a project page refused because the project has not
 * opened yet says when it opens, in the viewer's language and time zone,
 * and leads back to the project list.
 *
 * @jest-environment jsdom
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'
import { ProjectLockedCard } from '../ProjectLockedCard'

let mockLocale: 'de' | 'en' | 'fr' = 'de'
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => mockLocale),
)
const mockPush = jest.fn()
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush }),
}))

// 5 March 2026, 14:30 in the test's own time zone.
const OPENS_AT = new Date(2026, 2, 5, 14, 30).toISOString()

beforeEach(() => {
  mockLocale = 'de'
  mockPush.mockClear()
})

it('says when the project opens, per language', () => {
  const { unmount } = render(<ProjectLockedCard opensAt={OPENS_AT} />)
  expect(screen.getByTestId('project-locked')).toHaveTextContent(
    'Noch nicht geöffnet',
  )
  expect(screen.getByTestId('project-locked')).toHaveTextContent(
    'Dieses Projekt öffnet am 05.03.2026, 14:30.',
  )
  unmount()
  mockLocale = 'en'
  const second = render(<ProjectLockedCard opensAt={OPENS_AT} />)
  expect(screen.getByTestId('project-locked')).toHaveTextContent(
    'This project opens on 5 Mar 2026, 14:30.',
  )
  second.unmount()
  mockLocale = 'fr'
  render(<ProjectLockedCard opensAt={OPENS_AT} />)
  expect(screen.getByTestId('project-locked')).toHaveTextContent(
    'Ce projet ouvre le 5 mars 2026, 14:30.',
  )
})

it('says "not open yet" without an opening time', () => {
  mockLocale = 'en'
  render(<ProjectLockedCard opensAt={null} />)
  expect(screen.getByTestId('project-locked')).toHaveTextContent(
    'This project is not open yet.',
  )
})

it('leads back to the project list', () => {
  mockLocale = 'en'
  render(<ProjectLockedCard opensAt={OPENS_AT} />)
  fireEvent.click(screen.getByRole('button', { name: 'Back to Projects' }))
  expect(mockPush).toHaveBeenCalledWith('/projects')
})
