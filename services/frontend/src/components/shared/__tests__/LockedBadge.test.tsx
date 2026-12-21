/**
 * The note of a locked list entry: a warning badge with a lock and the
 * opening date and time in the viewer's language, the full sentence as
 * tooltip and accessible name.
 *
 * @jest-environment jsdom
 */

import { formatOpeningTime } from '@/utils/projectWindow'
import { render, screen } from '@testing-library/react'
import { LOCKED_ENTRY_CLASS, LockedBadge } from '../LockedBadge'

let mockLocale: 'de' | 'en' | 'fr' = 'en'
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => mockLocale),
)

const OPENS_AT = '2026-12-22T08:00:00Z'

afterEach(() => {
  mockLocale = 'en'
})

it('shows when the entry opens, as date and time in the viewer language', () => {
  render(<LockedBadge opensAt={OPENS_AT} data-testid="badge" />)
  const date = formatOpeningTime(OPENS_AT, 'en')
  const badge = screen.getByTestId('badge')
  expect(badge).toHaveTextContent(`Opens ${date}`)
  expect(badge).toHaveAttribute('title', `Not open yet. It opens on ${date}.`)
  expect(badge).toHaveAccessibleName(`Not open yet. It opens on ${date}.`)
  // The shared warning look, no colours of its own.
  expect(badge).toHaveClass('rounded-full', 'bg-amber-100')
  // The time, not only the day.
  expect(date).toMatch(/\d{1,2}:\d{2}/)
})

it('speaks German and French', () => {
  mockLocale = 'de'
  const { unmount } = render(<LockedBadge opensAt={OPENS_AT} data-testid="b" />)
  expect(screen.getByTestId('b')).toHaveTextContent(
    `Öffnet ${formatOpeningTime(OPENS_AT, 'de')}`,
  )
  unmount()
  mockLocale = 'fr'
  render(<LockedBadge opensAt={OPENS_AT} data-testid="b" />)
  expect(screen.getByTestId('b')).toHaveTextContent(
    `Ouvre le ${formatOpeningTime(OPENS_AT, 'fr')}`,
  )
})

it('says "not open yet" without an opening time', () => {
  render(<LockedBadge opensAt={null} data-testid="badge" />)
  expect(screen.getByTestId('badge')).toHaveTextContent('Not open yet')
})

it('greys a locked entry out', () => {
  expect(LOCKED_ENTRY_CLASS).toBe('opacity-60')
})

describe('formatOpeningTime', () => {
  it('formats in the locale with date and time', () => {
    const iso = '2026-03-05T14:30:00Z'
    const d = new Date(iso)
    expect(formatOpeningTime(iso, 'de')).toBe(
      d.toLocaleString('de-DE', { dateStyle: 'medium', timeStyle: 'short' }),
    )
    expect(formatOpeningTime(iso, 'en')).toBe(
      d.toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' }),
    )
  })
})
