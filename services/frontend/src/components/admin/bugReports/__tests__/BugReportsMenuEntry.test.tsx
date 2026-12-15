/**
 * @jest-environment jsdom
 *
 * BugReportsMenuEntry: the account dropdown's link to /admin/bug-reports,
 * for superadmins only and only while the `bug_reports` flag is on.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'

import { BugReportsMenuEntry } from '../BugReportsMenuEntry'

let mockUser: { is_superadmin?: boolean } | null = null
let mockFlagOn = true
jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: mockUser }),
}))
jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key, locale: 'de' }),
}))
jest.mock('@/lib/featureFlags', () => ({
  useFeatureFlag: () => mockFlagOn,
}))
jest.mock('next/link', () => {
  const Link = ({ children, href, ...rest }: any) => (
    <a href={href} {...rest}>
      {children}
    </a>
  )
  return { __esModule: true, default: Link }
})

beforeEach(() => {
  mockFlagOn = true
})

it('renders nothing for a regular user or when signed out', () => {
  mockUser = { is_superadmin: false }
  const { container, rerender } = render(<BugReportsMenuEntry />)
  expect(container).toBeEmptyDOMElement()
  mockUser = null
  rerender(<BugReportsMenuEntry />)
  expect(container).toBeEmptyDOMElement()
})

it('renders nothing for a superadmin while the flag is off', () => {
  mockUser = { is_superadmin: true }
  mockFlagOn = false
  const { container } = render(<BugReportsMenuEntry />)
  expect(container).toBeEmptyDOMElement()
})

it('links superadmins to the report list and reports navigation', () => {
  mockUser = { is_superadmin: true }
  const onNavigate = jest.fn()
  render(<BugReportsMenuEntry onNavigate={onNavigate} />)
  const link = screen.getByTestId('auth-menu-bug-reports')
  expect(link).toHaveAttribute('href', '/admin/bug-reports')
  expect(link).toHaveTextContent('bugReport.admin.menu')
  fireEvent.click(link)
  expect(onNavigate).toHaveBeenCalled()
})
