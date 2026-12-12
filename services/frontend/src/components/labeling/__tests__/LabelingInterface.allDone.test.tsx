/**
 * @jest-environment jsdom
 *
 * A student who handed in every task and opens /projects/<id>/label again
 * (back button, bookmark, the project page's start button) sees that they
 * are done, not an "Initialization error: no tasks available" screen. Runs
 * the real project store against a mocked API. A project without any task
 * keeps the error.
 */

import { projectsAPI } from '@/lib/api/projects'
import { useProjectStore } from '@/stores/projectStore'
import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'
import { useRouter, useSearchParams } from 'next/navigation'
import { LabelingInterface } from '../LabelingInterface'

const mockPush = jest.fn()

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
  require('@/test-utils/i18nMock').i18nMock(() => 'en'),
)

const PROJECT = {
  id: 'exam-1',
  title: 'Klausur Zivilrecht',
  label_config: '<View><Text name="text" value="$text"/></View>',
  assignment_mode: 'open',
}

const initialStore = useProjectStore.getState()

describe('LabelingInterface: nothing left for this user', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    useProjectStore.setState(initialStore, true)
    window.localStorage.clear()
    ;(useRouter as jest.Mock).mockReturnValue({ push: mockPush })
    ;(useSearchParams as jest.Mock).mockReturnValue({ get: () => null })
    // Every task handed in: the list without own annotations is empty and
    // /next has nothing left.
    ;(projectsAPI.getTasks as jest.Mock).mockResolvedValue([])
    ;(projectsAPI.getNextTask as jest.Mock).mockResolvedValue({
      detail: 'No more tasks to label',
      task: null,
      remaining: 0,
      user_completed_tasks: 1,
    })
  })

  it('shows the "all tasks completed" view, with the way back', async () => {
    ;(projectsAPI.get as jest.Mock).mockResolvedValue({
      ...PROJECT,
      task_count: 1,
    })

    render(<LabelingInterface projectId="exam-1" />)

    expect(await screen.findByText('All tasks completed!')).toBeInTheDocument()
    expect(screen.queryByText('Initialization Error')).not.toBeInTheDocument()
    expect(
      screen.queryByText(
        'No tasks are available for annotation in this project.',
      ),
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('Back to Project'))
    expect(mockPush).toHaveBeenCalledWith('/projects/exam-1')
  })

  it('says no task is available, not "completed", to a user who annotated nothing', async () => {
    // Manual mode without an assignment, or auto mode with every open task
    // reserved by others.
    ;(projectsAPI.get as jest.Mock).mockResolvedValue({
      ...PROJECT,
      task_count: 1,
    })
    ;(projectsAPI.getNextTask as jest.Mock).mockResolvedValue({
      detail: 'No more assigned tasks',
      task: null,
      remaining: 0,
      user_completed_tasks: 0,
    })

    render(<LabelingInterface projectId="exam-1" />)

    expect(
      await screen.findByText('No tasks are currently available for you'),
    ).toBeInTheDocument()
    expect(screen.queryByText('All tasks completed!')).not.toBeInTheDocument()
    expect(screen.queryByText('Initialization Error')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('Back to Project'))
    expect(mockPush).toHaveBeenCalledWith('/projects/exam-1')
  })

  it('keeps the initialization error for a project without tasks', async () => {
    ;(projectsAPI.get as jest.Mock).mockResolvedValue({
      ...PROJECT,
      task_count: 0,
    })

    render(<LabelingInterface projectId="exam-1" />)

    expect(
      await screen.findByText(
        'No tasks are available for annotation in this project.',
      ),
    ).toBeInTheDocument()
    expect(screen.getByText('Initialization Error')).toBeInTheDocument()
  })

  it('keeps the initialization error with "Try again" when /next fails', async () => {
    ;(projectsAPI.get as jest.Mock).mockResolvedValue({
      ...PROJECT,
      task_count: 1,
    })
    ;(projectsAPI.getNextTask as jest.Mock).mockRejectedValue(
      new Error('HTTP error! status: 500'),
    )

    render(<LabelingInterface projectId="exam-1" />)

    expect(await screen.findByText('Initialization Error')).toBeInTheDocument()
    expect(screen.getByText('Try Again')).toBeInTheDocument()
    expect(screen.queryByText('All tasks completed!')).not.toBeInTheDocument()
  })
})
