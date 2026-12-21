/**
 * @jest-environment jsdom
 *
 * Branch coverage supplement for NotizInput.tsx — the arms NotizInput.test
 * leaves cold (87.5% branch baseline, issue #33):
 *   - taskId resolves from the `taskId` PROP (taskIdProp) over taskData.id
 *   - config-supplied name / placeholder / label override the i18n defaults
 *   - the hadDraftOnMount guard: a localStorage draft + an EMPTY external value
 *     skips the overwrite (the early `return`) and keeps the draft visible
 *   - the context-sync CLOSE arm: another field's modal opens while this one is
 *     open -> setIsModalOpen(false)
 *
 * Mirrors NotizInput.test.tsx's harness (mocked icons / i18n / dataBinding /
 * LegalMarkdownModal / LegalMarkdownContext).
 */
import NotizInput from '@/components/labeling/annotations/NotizInput'
import '@testing-library/jest-dom'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

jest.mock('@/contexts/I18nContext', () => {
  const t = (k: string) => k
  return { useI18n: () => ({ t, locale: 'en' }) }
})

jest.mock('@heroicons/react/24/outline', () => ({
  DocumentTextIcon: (props: any) => <svg {...props} data-testid="doc-icon" />,
  PencilSquareIcon: (props: any) => (
    <svg {...props} data-testid="pencil-icon" />
  ),
}))

const mockBuildAnnotationResult = jest.fn((name, _label, value, toName) => ({
  from_name: name,
  to_name: toName,
  type: 'notizen',
  value,
}))
jest.mock('@/lib/labelConfig/dataBinding', () => ({
  buildAnnotationResult: (...args: any[]) => mockBuildAnnotationResult(...args),
}))

const mockModal = jest.fn()
jest.mock('../LegalMarkdownModal', () => ({
  LegalMarkdownModal: (props: any) => {
    mockModal(props)
    if (!props.isOpen) return null
    return (
      <div data-testid="legal-modal">
        <span data-testid="modal-title">{props.title}</span>
        <textarea
          data-testid="modal-textarea"
          value={props.value}
          placeholder={props.placeholder}
          onChange={(e) => props.onChange(e.target.value)}
        />
        <button data-testid="modal-close" onClick={props.onClose}>
          close
        </button>
      </div>
    )
  },
}))

let mockContext: any = null
jest.mock('../LegalMarkdownContext', () => ({
  useLegalMarkdownSafe: () => mockContext,
}))

function makeConfig(props: Record<string, any> = {}) {
  return {
    type: 'Notizen',
    name: 'notizen',
    props: { name: 'notizen', ...props },
    children: [],
  }
}

function makeContext(overrides: Record<string, any> = {}) {
  return {
    registerField: jest.fn(),
    unregisterField: jest.fn(),
    setActiveModal: jest.fn(),
    activeModal: null,
    ...overrides,
  }
}

describe('NotizInput — branch supplements', () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockContext = null
    localStorage.clear()
  })

  it('resolves the draft key from the taskId PROP over taskData.id', () => {
    // Draft keyed by the PROP taskId; taskData.id is different and unused.
    localStorage.setItem(
      'benger_legal_draft_v3_anon_prop-id_notizen',
      JSON.stringify({ value: 'aus Prop-Id', savedAt: Date.now() }),
    )
    render(
      <NotizInput
        config={makeConfig()}
        taskData={{ id: 'data-id' }}
        taskId={'prop-id'}
        value={undefined}
        onChange={jest.fn()}
        onAnnotation={jest.fn()}
      />,
    )
    // The prop-keyed draft seeds the edit state.
    expect(screen.getByText('annotation.notizen.edit')).toBeInTheDocument()
    fireEvent.click(screen.getByText('annotation.notizen.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue('aus Prop-Id')
  })

  it('uses config-supplied name, placeholder and label over the i18n defaults', () => {
    render(
      <NotizInput
        config={makeConfig({
          name: 'scratch',
          placeholder: 'eigener Platzhalter',
          label: 'Eigener Titel',
        })}
        taskData={{ id: 'task-1' }}
        value={undefined}
        onChange={jest.fn()}
        onAnnotation={jest.fn()}
      />,
    )
    fireEvent.click(screen.getByText('annotation.notizen.create'))
    expect(screen.getByTestId('modal-title')).toHaveTextContent('Eigener Titel')
    expect(screen.getByTestId('modal-textarea')).toHaveAttribute(
      'placeholder',
      'eigener Platzhalter',
    )
  })

  it('keeps a localStorage draft when the external value mounts empty (hadDraftOnMount guard)', () => {
    // Draft present AND an EMPTY external value on the FIRST render: the
    // hadDraftOnMount guard runs `return` before setValue(''), so the draft
    // survives rather than being clobbered to empty on mount.
    localStorage.setItem(
      'benger_legal_draft_v3_anon_task-1_notizen',
      JSON.stringify({ value: 'bewahrter Entwurf', savedAt: Date.now() }),
    )
    render(
      <NotizInput
        config={makeConfig()}
        taskData={{ id: 'task-1' }}
        taskId={'task-1'}
        value={''}
        onChange={jest.fn()}
        onAnnotation={jest.fn()}
      />,
    )
    // Despite the empty external value, the guard preserves the draft -> edit
    // state with the draft content visible in the editor.
    expect(screen.getByText('annotation.notizen.edit')).toBeInTheDocument()
    fireEvent.click(screen.getByText('annotation.notizen.edit'))
    expect(screen.getByTestId('modal-textarea')).toHaveValue(
      'bewahrter Entwurf',
    )
  })

  it('closes this modal when the context activeModal switches to another field', async () => {
    mockContext = makeContext()
    const props = {
      config: makeConfig(),
      taskData: { id: 'task-1' },
      taskId: 'task-1',
      value: undefined,
      onChange: jest.fn(),
      onAnnotation: jest.fn(),
    }
    const { rerender } = render(<NotizInput {...props} />)

    fireEvent.click(screen.getByText('annotation.notizen.create'))
    expect(screen.getByTestId('legal-modal')).toBeInTheDocument()

    mockContext = makeContext({ activeModal: 'anderesFeld' })
    rerender(<NotizInput {...props} />)

    await waitFor(() =>
      expect(screen.queryByTestId('legal-modal')).not.toBeInTheDocument(),
    )
  })
})
