/**
 * @jest-environment jsdom
 *
 * The editor publishes its text debounced while typing, and before anything
 * can read it: a save or submit, a print preview from the toolbar, closing the
 * editor or hiding the page. Each case reads the value the way a host does (React state
 * read by its own handler) and compares it with the text typed.
 */
import { Selection } from '@milkdown/prose/state'
import type { EditorView } from '@milkdown/prose/view'
import { act, fireEvent, render } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useEffect, useState } from 'react'

import { MARKDOWN_PUBLISH_DELAY_MS } from '@/components/labeling/annotations/markdownChangePlugin'
import { PlainTextEditor, typeText } from '@/test-utils/markdownEditorHarness'

const ANSWER = 'Anspruch aus § 433 II BGB.'

/** Prints the text it opens with, as the sheets' A4 preview does on mount. */
function PrintPreview({
  value,
  onPrint,
}: {
  value: string
  onPrint: (value: string) => void
}) {
  useEffect(() => {
    onPrint(value)
  }, []) // eslint-disable-line react-hooks/exhaustive-deps
  return null
}

/** A host that keeps the editor's value in state and saves, submits or prints it. */
function Host({
  open = true,
  onSave,
  onDraft,
  onPrint = () => {},
  onView,
}: {
  open?: boolean
  onSave: (value: string) => void
  onDraft?: (value: string) => void
  onPrint?: (value: string) => void
  onView: (view: EditorView) => void
}) {
  const [value, setValue] = useState('')
  const [printing, setPrinting] = useState(false)
  return (
    <div
      onKeyDown={(e) => {
        if (e.ctrlKey && e.key === 's') onSave(value)
      }}
    >
      {open && (
        <PlainTextEditor
          onChange={(markdown) => {
            setValue(markdown)
            onDraft?.(markdown)
          }}
          onView={onView}
        />
      )}
      <button type="button" onClick={() => onSave(value)}>
        Abschicken
      </button>
      {/* Toolbar buttons keep the focus in the editor. */}
      <button
        type="button"
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => setPrinting(true)}
      >
        PDF
      </button>
      {printing && <PrintPreview value={value} onPrint={onPrint} />}
    </div>
  )
}

function renderHost(props: Partial<Parameters<typeof Host>[0]> = {}) {
  let view!: EditorView
  const onSave = jest.fn()
  const onDraft = jest.fn()
  const utils = render(
    <Host
      onSave={onSave}
      onDraft={onDraft}
      onView={(v) => (view = v)}
      {...props}
    />,
  )
  return { ...utils, view, onSave, onDraft }
}

beforeEach(() => jest.useFakeTimers())
afterEach(() => jest.useRealTimers())

test('typing a long answer serializes once per pause, not per keystroke', () => {
  const serialize = jest.fn(
    (doc: import('@milkdown/prose/model').Node) => doc.textContent,
  )
  const onChange = jest.fn()
  const longAnswer = 'Der Kaufvertrag ist wirksam geschlossen. '.repeat(1000)
  let view!: EditorView
  render(
    <PlainTextEditor
      initialText={longAnswer}
      serialize={serialize}
      onChange={onChange}
      onView={(v) => (view = v)}
    />,
  )
  for (const ch of 'Ergebnis.') typeText(view, ch)
  act(() => {
    jest.advanceTimersByTime(MARKDOWN_PUBLISH_DELAY_MS - 1)
  })
  expect(serialize).not.toHaveBeenCalled()

  act(() => {
    jest.advanceTimersByTime(1)
  })
  expect(serialize).toHaveBeenCalledTimes(1)
  expect(onChange).toHaveBeenCalledTimes(1)
  expect(onChange).toHaveBeenLastCalledWith(longAnswer + 'Ergebnis.')
})

test('Ctrl+S right after typing saves the typed text', () => {
  const { view, onSave } = renderHost()
  typeText(view, ANSWER)
  fireEvent.keyDown(view.dom, { key: 's', ctrlKey: true })
  expect(onSave).toHaveBeenCalledWith(ANSWER)
})

test('an ordinary keystroke does not publish early', () => {
  const { view, onDraft } = renderHost()
  typeText(view, 'Anspruch')
  fireEvent.keyDown(view.dom, { key: 'a' })
  expect(onDraft).not.toHaveBeenCalled()
})

test('clicking submit right after typing submits the typed text', async () => {
  const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime })
  const { view, onSave, getByRole } = renderHost()
  act(() => view.dom.focus())
  expect(view.dom).toHaveFocus()
  typeText(view, ANSWER)
  await user.click(getByRole('button', { name: 'Abschicken' }))
  expect(onSave).toHaveBeenCalledWith(ANSWER)
})

test('printing from the toolbar right after typing prints the typed text', async () => {
  const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime })
  const onPrint = jest.fn()
  const { view, getByRole } = renderHost({ onPrint })
  act(() => view.dom.focus())
  typeText(view, ANSWER)
  await user.click(getByRole('button', { name: 'PDF' }))
  expect(view.dom).toHaveFocus()
  expect(onPrint).toHaveBeenCalledWith(ANSWER)
})

test('closing the editor right after typing keeps the typed text', () => {
  const { view, onDraft, rerender, onSave } = renderHost()
  typeText(view, ANSWER)
  rerender(
    <Host open={false} onSave={onSave} onDraft={onDraft} onView={() => {}} />,
  )
  expect(onDraft).toHaveBeenLastCalledWith(ANSWER)
})

test('hiding the page publishes the typed text', () => {
  const { view, onDraft } = renderHost()
  typeText(view, 'Anspruch')
  act(() => {
    window.dispatchEvent(new Event('pagehide'))
  })
  expect(onDraft).toHaveBeenLastCalledWith('Anspruch')

  typeText(view, ' besteht')
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
  })
  expect(onDraft).toHaveBeenCalledTimes(1)
  const visibility = jest
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('hidden')
  try {
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
  } finally {
    visibility.mockRestore()
  }
  expect(onDraft).toHaveBeenLastCalledWith('Anspruch besteht')
})

test('deleting everything publishes the empty text; moving the cursor publishes nothing', () => {
  const { view, onDraft } = renderHost()
  typeText(view, ANSWER)
  act(() => {
    jest.advanceTimersByTime(MARKDOWN_PUBLISH_DELAY_MS)
  })
  act(() => {
    view.dispatch(view.state.tr.setSelection(Selection.atStart(view.state.doc)))
    jest.advanceTimersByTime(MARKDOWN_PUBLISH_DELAY_MS)
  })
  expect(onDraft).toHaveBeenCalledTimes(1)
  act(() => {
    view.dispatch(view.state.tr.delete(1, view.state.doc.content.size - 1))
    jest.advanceTimersByTime(MARKDOWN_PUBLISH_DELAY_MS)
  })
  expect(onDraft).toHaveBeenLastCalledWith('')
  expect(onDraft).toHaveBeenCalledTimes(2)
})
