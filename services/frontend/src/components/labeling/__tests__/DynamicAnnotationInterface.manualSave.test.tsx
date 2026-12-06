import { useServerDraftSync } from '@/hooks/useServerDraftSync'
import { projectsAPI } from '@/lib/api/projects'
import type { AnnotationResult } from '@/lib/labelConfig/dataBinding'
import { registerComponent } from '@/lib/labelConfig/registry'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { DynamicAnnotationInterface } from '../DynamicAnnotationInterface'

jest.mock('@/lib/api/projects', () => ({
  projectsAPI: { getTask: jest.fn(), saveDraft: jest.fn() },
}))
jest.mock('@/hooks/useModernExamLayout', () => ({
  useModernExamLayout: () => ({ active: false }),
}))

let savePromise: Promise<void> | undefined
const latest = 'A hat einen Anspruch aus § 433 Abs. 2 BGB. Letztes Wort.'

// A control exercising the public callback with a value that has not landed
// in React state yet. The host must persist that exact value, not an old blur.
function SaveControl({ config, onSaveToDb, onChange }: any) {
  return (
    <button
      onClick={() => {
        onChange(latest)
        savePromise = onSaveToDb(config.props.name, latest)
        // Handle rejection here, as the real modal does, so Jest can inspect it.
        void savePromise?.catch(() => {})
      }}
    >
      Save {config.props.name}
    </button>
  )
}
const config =
  '<View><Text name="text" value="$text"/><Loesung name="answer" toName="text"/><Notizen name="notes" toName="text"/></View>'
const initialValues = [
  {
    from_name: 'answer',
    to_name: 'text',
    type: 'loesung',
    value: { markdown: 'old answer' },
  },
  {
    from_name: 'notes',
    to_name: 'text',
    type: 'notizen',
    value: { markdown: 'keep notes' },
  },
]

function mount(overrides = {}) {
  return render(
    <DynamicAnnotationInterface
      labelConfig={config}
      taskData={{ text: 'Case' }}
      taskId="task-1"
      initialValues={initialValues}
      onSubmit={jest.fn()}
      {...overrides}
    />,
  )
}

beforeEach(() => {
  localStorage.clear()
  savePromise = undefined
  jest.clearAllMocks()
  registerComponent('Loesung', { component: SaveControl, category: 'control' })
  registerComponent('Notizen', { component: SaveControl, category: 'control' })
  jest
    .mocked(projectsAPI.getTask)
    .mockResolvedValue({ project_id: 'project-1' } as any)
  jest.mocked(projectsAPI.saveDraft).mockResolvedValue(undefined)
})

it('writes the exact direct value and all other fields, and waits for server confirmation', async () => {
  let confirm!: () => void
  jest.mocked(projectsAPI.saveDraft).mockReturnValue(
    new Promise((resolve) => {
      confirm = resolve
    }),
  )
  mount()
  fireEvent.click(await screen.findByText('Save answer'))
  await waitFor(() =>
    expect(projectsAPI.saveDraft).toHaveBeenCalledWith('project-1', 'task-1', [
      { ...initialValues[0], value: { markdown: latest } },
      initialValues[1],
    ]),
  )
  let finished = false
  void savePromise!.then(() => {
    finished = true
  })
  await act(async () => {})
  expect(finished).toBe(false)
  await act(async () => {
    confirm()
    await savePromise
  })
  expect(finished).toBe(true)
  const draft = JSON.parse(localStorage.getItem('benger_draft_anon_task-1')!)
  expect(draft.componentValues.answer).toBe(latest)
  expect(draft.annotations[0].value.markdown).toBe(latest)
})

it('rejects a failed server save and retains the complete local draft', async () => {
  jest.mocked(projectsAPI.saveDraft).mockRejectedValue(new Error('offline'))
  mount()
  fireEvent.click(await screen.findByText('Save answer'))
  await expect(savePromise).rejects.toThrow('offline')
  const draft = JSON.parse(localStorage.getItem('benger_draft_anon_task-1')!)
  expect(draft.componentValues.answer).toBe(latest)
  expect(draft.annotations).toEqual([
    { ...initialValues[0], value: { markdown: latest } },
    initialValues[1],
  ])
})

it('retains the local copy if resolving the task fails', async () => {
  jest.mocked(projectsAPI.getTask).mockRejectedValue(new Error('no access'))
  mount()
  fireEvent.click(await screen.findByText('Save answer'))
  await expect(savePromise).rejects.toThrow('no access')
  expect(projectsAPI.saveDraft).not.toHaveBeenCalled()
  expect(
    JSON.parse(localStorage.getItem('benger_draft_anon_task-1')!)
      .componentValues.answer,
  ).toBe(latest)
})

describe('with a project supplied by the host', () => {
  it('saves to that project without loading the task', async () => {
    mount({ projectId: 'project-direct' })
    fireEvent.click(await screen.findByText('Save answer'))
    await expect(savePromise).resolves.toBeUndefined()
    expect(projectsAPI.getTask).not.toHaveBeenCalled()
    expect(projectsAPI.saveDraft).toHaveBeenCalledWith(
      'project-direct',
      'task-1',
      [{ ...initialValues[0], value: { markdown: latest } }, initialValues[1]],
    )
  })

  it('still saves when loading the task would fail', async () => {
    jest.mocked(projectsAPI.getTask).mockRejectedValue(new Error('no access'))
    mount({ projectId: 'project-direct' })
    fireEvent.click(await screen.findByText('Save answer'))
    await expect(savePromise).resolves.toBeUndefined()
    expect(projectsAPI.saveDraft).toHaveBeenCalledTimes(1)
  })

  it('rejects a failed server save and retains the local draft', async () => {
    jest.mocked(projectsAPI.saveDraft).mockRejectedValue(new Error('offline'))
    mount({ projectId: 'project-direct' })
    fireEvent.click(await screen.findByText('Save answer'))
    await expect(savePromise).rejects.toThrow('offline')
    expect(
      JSON.parse(localStorage.getItem('benger_draft_anon_task-1')!)
        .componentValues.answer,
    ).toBe(latest)
  })
})

// The classic labeling host's wiring: its periodic sync reads the annotations
// the interface reports through onChange.
function SyncedHost() {
  const [annotations, setAnnotations] =
    useState<AnnotationResult[]>(initialValues)
  const sync = useServerDraftSync('project-1', 'task-1', annotations)
  return (
    <DynamicAnnotationInterface
      labelConfig={config}
      taskData={{ text: 'Case' }}
      taskId="task-1"
      projectId="project-1"
      initialValues={initialValues}
      onSubmit={jest.fn()}
      onChange={(results) => {
        sync.track(results)
        setAnnotations(results)
      }}
    />
  )
}

it('a background sync firing right after Save is queued does not send the older text last', async () => {
  jest.spyOn(Math, 'random').mockReturnValue(0.99)
  let tickFired = false
  jest.mocked(projectsAPI.saveDraft).mockImplementation(async () => {
    // The tab is hidden right after the manual write is queued, before React
    // commits the save: the hook's immediate flush reads its snapshot now.
    if (!tickFired) {
      tickFired = true
      document.dispatchEvent(new Event('visibilitychange'))
    }
  })
  render(<SyncedHost />)
  fireEvent.click(await screen.findByText('Save answer'))
  await expect(savePromise).resolves.toBeUndefined()
  expect(tickFired).toBe(true)
  const calls = jest.mocked(projectsAPI.saveDraft).mock.calls
  expect(calls.length).toBeGreaterThanOrEqual(1)
  for (const [, , result] of calls) {
    expect(result.find((r: any) => r.from_name === 'answer').value).toEqual({
      markdown: latest,
    })
  }
  jest.mocked(Math.random).mockRestore()
})
