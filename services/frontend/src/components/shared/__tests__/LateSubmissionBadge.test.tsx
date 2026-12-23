/**
 * The mark of a late submission: a warning badge with the hand-in date and
 * time in the viewer's language, the full sentence as tooltip and
 * accessible name.
 *
 * @jest-environment jsdom
 */

import { formatOpeningTime } from '@/utils/projectWindow'
import { render, screen } from '@testing-library/react'
import { LateSubmissionBadge } from '../LateSubmissionBadge'

let mockLocale: 'de' | 'en' | 'fr' = 'en'
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock(() => mockLocale),
)

const AT = '2026-12-23T09:05:00Z'

afterEach(() => {
  mockLocale = 'en'
})

it('shows when it was handed in, as date and time', () => {
  render(<LateSubmissionBadge submittedAt={AT} data-testid="badge" />)
  const date = formatOpeningTime(AT, 'en')
  const badge = screen.getByTestId('badge')
  expect(badge).toHaveTextContent(`Submitted late ${date}`)
  expect(badge).toHaveAttribute(
    'title',
    `Handed in after the closing time, on ${date}.`,
  )
  expect(badge).toHaveAccessibleName(
    `Handed in after the closing time, on ${date}.`,
  )
  // The shared warning look, no colours of its own.
  expect(badge).toHaveClass('rounded-full', 'bg-amber-100')
  expect(date).toMatch(/\d{1,2}:\d{2}/)
})

it('speaks German and French', () => {
  mockLocale = 'de'
  const { unmount } = render(
    <LateSubmissionBadge submittedAt={AT} data-testid="b" />,
  )
  expect(screen.getByTestId('b')).toHaveTextContent(
    `Verspätet abgegeben ${formatOpeningTime(AT, 'de')}`,
  )
  unmount()
  mockLocale = 'fr'
  render(<LateSubmissionBadge submittedAt={AT} data-testid="b" />)
  expect(screen.getByTestId('b')).toHaveTextContent(
    `Rendu en retard ${formatOpeningTime(AT, 'fr')}`,
  )
})

it('says it without a time when none is known', () => {
  render(<LateSubmissionBadge data-testid="b" />)
  expect(screen.getByTestId('b')).toHaveTextContent('Submitted late')
  expect(screen.getByTestId('b')).toHaveAccessibleName(
    'Handed in after the closing time.',
  )
})
