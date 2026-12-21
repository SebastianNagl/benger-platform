/**
 * @jest-environment jsdom
 *
 * A member opening /projects/<id>/label of a project that has not opened to
 * them yet (the project read is refused with 403 `project_window_upcoming`)
 * sees when it opens, not the "Initialization error: no tasks available"
 * screen. Runs the real project store against a mocked API.
 */

import { projectsAPI } from '@/lib/api/projects'
import { useProjectStore } from '@/stores/projectStore'
import { apiError } from '@/test-utils/examNotReady'
import { mockToast } from '@/test-utils/setupTests'
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'
import { useRouter, useSearchParams } from 'next/navigation'
import { LabelingInterface } from '../LabelingInterface'

jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
  useSearchParams: jest.fn(),
}))

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: {
    get: jest.fn(),
    getTasks: jest.fn(),
    getNextTask: jest.fn(),
    getTaskAnnotations: jest.fn().mockResolvedValue([]),
  },
}))

jest.mock('../DynamicAnnotationInterface', () => ({
  DynamicAnnotationInterface: () => <div data-testid="annotation-editor" />,
}))

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)

// 10 January 2027, 09:00 in the test's own time zone.
const OPENS_AT = new Date(2027, 0, 10, 9, 0).toISOString()

const initialStore = useProjectStore.getState()

beforeEach(() => {
  jest.clearAllMocks()
  useProjectStore.setState(initialStore, true)
  window.localStorage.clear()
  ;(useRouter as jest.Mock).mockReturnValue({ push: jest.fn() })
  ;(useSearchParams as jest.Mock).mockReturnValue({ get: () => null })
  const notOpen = apiError(
    403,
    {
      code: 'project_window_upcoming',
      message: 'This project is not open yet.',
      window_start_at: OPENS_AT,
      window_end_at: null,
    },
    'This project is not open yet.',
  )
  ;(projectsAPI.get as jest.Mock).mockRejectedValue(notOpen)
  ;(projectsAPI.getTasks as jest.Mock).mockRejectedValue(notOpen)
  ;(projectsAPI.getNextTask as jest.Mock).mockRejectedValue(notOpen)
})

it('shows when the project opens instead of an initialization error', async () => {
  render(<LabelingInterface projectId="later-1" />)

  const card = await screen.findByTestId('project-locked')
  expect(card).toHaveTextContent('This project opens on 10 Jan 2027, 09:00.')
  expect(screen.queryByText('Initialization Error')).not.toBeInTheDocument()
  expect(
    screen.queryByText(
      'No tasks are available for annotation in this project.',
    ),
  ).not.toBeInTheDocument()
  expect(mockToast.addToast).not.toHaveBeenCalled()
  // Nothing of the project is asked for once its read was refused.
  expect(projectsAPI.getTasks).not.toHaveBeenCalled()
  expect(projectsAPI.getNextTask).not.toHaveBeenCalled()
})
