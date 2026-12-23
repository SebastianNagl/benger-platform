/**
 * @jest-environment jsdom
 *
 * A submission handed in after the closing time (`submitted_late`) carries
 * the "Verspätet abgegeben" badge with its hand-in time in the lecturer's
 * comparison view; an on-time one carries none.
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import { formatOpeningTime } from '@/utils/projectWindow'

const mockGetTaskAnnotations = jest.fn()
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    getTaskAnnotations: (...args: unknown[]) => mockGetTaskAnnotations(...args),
    get: jest
      .fn()
      .mockResolvedValue({ id: 'project-1', label_config: '<View/>' }),
  },
}))
jest.mock('@/lib/api/users', () => ({
  UsersClient: jest.fn().mockImplementation(() => ({
    getAllUsers: jest.fn().mockResolvedValue([
      { id: 'late', username: 'Late Student' },
      { id: 'ontime', username: 'On Time Student' },
    ]),
  })),
}))
jest.mock('@/contexts/AuthContext', () => ({
  useOptionalAuth: () => null,
  useAuth: () => ({ user: { id: 'teacher' } }),
}))
jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('de'),
)
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn() }),
  usePathname: () => '/',
  useSearchParams: () => new URLSearchParams(),
}))

import { TaskAnnotationComparisonModal } from '../TaskAnnotationComparisonModal'

const TASK = {
  id: 'task-1',
  project_id: 'project-1',
  data: { text: 'Sachverhalt' },
  meta: {},
  is_labeled: true,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
} as any

const row = (id: string, user: string, createdAt: string, late: boolean) => ({
  id,
  task_id: 'task-1',
  project_id: 'project-1',
  completed_by: user,
  result: [
    {
      from_name: 'loesung',
      to_name: 'text',
      type: 'textarea',
      value: { text: ['Antwort'] },
    },
  ],
  was_cancelled: false,
  ground_truth: false,
  submitted_late: late,
  created_at: createdAt,
})

it('marks the late submission with its hand-in time, and only that one', async () => {
  const lateAt = '2026-12-23T11:05:00Z'
  mockGetTaskAnnotations.mockResolvedValue([
    row('a-late', 'late', lateAt, true),
    row('a-ontime', 'ontime', '2026-12-23T09:00:00Z', false),
  ])
  render(
    <TaskAnnotationComparisonModal
      task={TASK}
      isOpen
      onClose={() => {}}
      projectId="project-1"
    />,
  )
  // The latest submission's tab is open first: the late one.
  const badge = await screen.findByTestId('comparison-late-submission')
  expect(badge).toHaveTextContent(
    `Verspätet abgegeben ${formatOpeningTime(lateAt, 'de')}`,
  )
  expect(screen.getAllByTestId('comparison-late-submission')).toHaveLength(1)
})

it('shows no badge for on-time submissions', async () => {
  mockGetTaskAnnotations.mockResolvedValue([
    row('a-ontime', 'ontime', '2026-12-23T09:00:00Z', false),
  ])
  render(
    <TaskAnnotationComparisonModal
      task={TASK}
      isOpen
      onClose={() => {}}
      projectId="project-1"
    />,
  )
  await screen.findByText('On Time Student', { selector: 'h3' })
  expect(
    screen.queryByTestId('comparison-late-submission'),
  ).not.toBeInTheDocument()
})
