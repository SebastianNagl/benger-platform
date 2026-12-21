/**
 * @jest-environment jsdom
 *
 * StructuredExamForm: the pills of the required and added parts, the "+"
 * menu, a part's editor in place of the grid, and a host's extra part with
 * its own editor.
 */
import '@testing-library/jest-dom'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'

import { EMPTY_EXAM_FORM } from '@/lib/exam/examForm'
import type { ExamExtraPart, ExamFormState } from '@/lib/exam/examParts'

import { StructuredExamForm } from '../StructuredExamForm'

jest.mock('@/contexts/I18nContext', () =>
  require('@/test-utils/i18nMock').i18nMock('en'),
)
jest.mock('@/lib/api/files', () => ({
  ...jest.requireActual('@/lib/api/files'),
  filesAPI: { extractText: jest.fn() },
}))

type Sheet = { steps: number; checked?: boolean }

const sheetPart: ExamExtraPart<Sheet> = {
  def: {
    key: 'sheet',
    editor: 'custom',
    required: false,
    labelKey: 'Sheet',
    placeholderKey: 'p',
    descriptionKey: 'Steps to grade along',
    color: 'rose',
    order: 40,
  },
  hasContent: (v) => (v?.steps ?? 0) > 0,
  initialValue: () => ({ steps: 0 }),
  summary: (v) => (v ? `${v.steps} steps` : null),
  renderEditor: ({ value, onChange, alsoCommit, setApplyBlocked }) => (
    <div>
      <span data-testid="sheet-start">{value?.steps}</span>
      <button onClick={() => onChange({ steps: 3 })}>three steps</button>
      <button onClick={() => alsoCommit('key', 'pass at 40')}>adopt key</button>
      <button onClick={() => setApplyBlocked(true)}>block</button>
    </div>
  ),
}

const keyPart: ExamExtraPart<string> = {
  def: { ...sheetPart.def, key: 'key', labelKey: 'Grade key', order: 50 },
  hasContent: (v) => Boolean(v),
  renderEditor: () => null,
}

function Host({
  initial = EMPTY_EXAM_FORM,
  onForm,
  ...props
}: {
  initial?: ExamFormState
  onForm?: (f: ExamFormState) => void
  hiddenParts?: string[]
  taskTitle?: boolean
}) {
  const [form, setForm] = useState(initial)
  const [open, setOpen] = useState<string | null>(null)
  return (
    <StructuredExamForm
      form={form}
      onChange={(next) => {
        setForm(next)
        onForm?.(next)
      }}
      openPart={open}
      onOpenPartChange={setOpen}
      extraParts={[sheetPart, keyPart]}
      {...props}
    />
  )
}

const openMenu = () => fireEvent.click(screen.getByTestId('exam-part-add'))

beforeEach(() => {
  jest.spyOn(window, 'confirm').mockReturnValue(true)
})
afterEach(() => jest.restoreAllMocks())

describe('StructuredExamForm', () => {
  it('shows the required parts as empty pills and offers the optional ones', () => {
    render(<Host />)
    expect(screen.getByTestId('exam-part-pill-angabe')).toBeInTheDocument()
    expect(
      screen.getByTestId('exam-part-pill-musterloesung'),
    ).toBeInTheDocument()
    expect(screen.queryByTestId('exam-part-remove-angabe')).toBeNull()
    openMenu()
    const offered = screen
      .getAllByTestId(/^exam-part-add-/)
      .map((el) => el.getAttribute('data-testid'))
    expect(offered).toEqual([
      'exam-part-add-gliederung',
      'exam-part-add-sheet',
      'exam-part-add-key',
      'exam-part-add-bearbeitervermerk',
      'exam-part-add-zusatzmaterial',
      'exam-part-add-korrekturhinweise',
    ])
  })

  it('edits a text part in place and commits it on apply', () => {
    const onForm = jest.fn()
    render(<Host onForm={onForm} />)
    fireEvent.click(
      screen.getByTestId('exam-part-pill-angabe').querySelector('button')!,
    )
    const field = screen.getByRole('textbox')
    fireEvent.change(field, { target: { value: 'Der Fall' } })
    fireEvent.click(screen.getByTestId('exam-part-editor-apply'))
    expect(onForm).toHaveBeenLastCalledWith(
      expect.objectContaining({ texts: { angabe: 'Der Fall' } }),
    )
    expect(screen.getByTestId('exam-part-pill-angabe')).toHaveTextContent(
      '8 characters',
    )
  })

  it('asks before discarding a changed buffer', () => {
    render(<Host />)
    fireEvent.click(
      screen.getByTestId('exam-part-pill-angabe').querySelector('button')!,
    )
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'x' } })
    ;(window.confirm as jest.Mock).mockReturnValue(false)
    fireEvent.click(screen.getByText('Cancel'))
    expect(screen.getByTestId('exam-part-editor-angabe')).toBeInTheDocument()
    ;(window.confirm as jest.Mock).mockReturnValue(true)
    fireEvent.click(screen.getByText('Cancel'))
    expect(screen.queryByTestId('exam-part-editor-angabe')).toBeNull()
  })

  it('adds an extra part with its initial value and commits what its editor set, with a part along', () => {
    const onForm = jest.fn()
    render(<Host onForm={onForm} />)
    openMenu()
    fireEvent.click(screen.getByTestId('exam-part-add-sheet'))
    expect(screen.getByTestId('sheet-start')).toHaveTextContent('0')
    fireEvent.click(screen.getByText('three steps'))
    fireEvent.click(screen.getByText('adopt key'))
    fireEvent.click(screen.getByTestId('exam-part-editor-apply'))
    const last = onForm.mock.calls.at(-1)[0] as ExamFormState
    expect(last.parts).toEqual({ sheet: { steps: 3 }, key: 'pass at 40' })
    expect(last.enabledOptional).toEqual(['sheet', 'key'])
    expect(screen.getByTestId('exam-part-pill-sheet')).toHaveTextContent(
      '3 steps',
    )
    expect(screen.getByTestId('exam-part-pill-key')).toBeInTheDocument()
  })

  it('keeps apply disabled while the extra part blocks it', () => {
    render(<Host />)
    openMenu()
    fireEvent.click(screen.getByTestId('exam-part-add-sheet'))
    fireEvent.click(screen.getByText('block'))
    expect(screen.getByTestId('exam-part-editor-apply')).toBeDisabled()
  })

  it('removes an optional part after confirming, clearing its content', () => {
    const onForm = jest.fn()
    render(
      <Host
        onForm={onForm}
        initial={{
          ...EMPTY_EXAM_FORM,
          texts: { gliederung: 'A.' },
          parts: { sheet: { steps: 2 } },
          enabledOptional: ['gliederung', 'sheet'],
        }}
      />,
    )
    act(() => {
      fireEvent.click(screen.getByTestId('exam-part-remove-sheet'))
    })
    expect(window.confirm).toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('exam-part-remove-gliederung'))
    const last = onForm.mock.calls.at(-1)[0] as ExamFormState
    expect(last.parts).toEqual({})
    expect(last.texts.gliederung).toBe('')
    expect(last.enabledOptional).toEqual([])
  })

  it('leaves hidden parts out of the menu', () => {
    render(<Host hiddenParts={['sheet', 'key']} />)
    openMenu()
    expect(screen.queryByTestId('exam-part-add-sheet')).toBeNull()
    expect(screen.queryByTestId('exam-part-add-key')).toBeNull()
  })

  it('names the exam as a task of its project with the task title field', () => {
    const onForm = jest.fn()
    render(<Host taskTitle onForm={onForm} />)
    const title = screen.getByTestId('structured-exam-task-title')
    expect(title).toHaveAttribute('maxLength', '200')
    fireEvent.change(title, { target: { value: 'Schuldrecht' } })
    expect(onForm).toHaveBeenLastCalledWith(
      expect.objectContaining({ title: 'Schuldrecht' }),
    )
  })
})
