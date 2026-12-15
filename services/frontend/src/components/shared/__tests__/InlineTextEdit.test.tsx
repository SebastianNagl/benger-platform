/**
 * InlineTextEdit: shows a short text in place and lets editors change it.
 */

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { InlineTextEdit } from '../InlineTextEdit'

const labels = {
  editLabel: 'Edit title',
  saveLabel: 'Save title',
  cancelLabel: 'Cancel',
}

function setup(
  props: Partial<React.ComponentProps<typeof InlineTextEdit>> = {},
) {
  const onSave = jest.fn().mockResolvedValue(undefined)
  const user = userEvent.setup()
  const utils = render(
    <InlineTextEdit
      value="Klausur 1"
      onSave={onSave}
      placeholder="Task 1"
      maxLength={200}
      {...labels}
      {...props}
    />,
  )
  return { ...utils, onSave, user }
}

describe('InlineTextEdit', () => {
  it('shows the value, or the muted placeholder when there is none', () => {
    const { rerender } = setup()
    expect(screen.getByText('Klausur 1')).toBeInTheDocument()

    rerender(
      <InlineTextEdit
        value={null}
        onSave={jest.fn()}
        placeholder="Task 1"
        {...labels}
      />,
    )
    const placeholder = screen.getByText('Task 1')
    expect(placeholder).toHaveClass('text-zinc-500')
  })

  it('is read-only without editable: no controls', () => {
    setup({ editable: false })
    expect(screen.getByText('Klausur 1')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('opens a pill input from the pencil and saves the trimmed text on Enter', async () => {
    const { onSave, user } = setup()
    await user.click(screen.getByRole('button', { name: 'Edit title' }))

    const input = screen.getByRole('textbox', { name: 'Edit title' })
    expect(input).toHaveClass('ui-input')
    expect(input).toHaveAttribute('maxLength', '200')
    await user.clear(input)
    await user.type(input, '  Klausur Sachenrecht  {Enter}')

    expect(onSave).toHaveBeenCalledWith('Klausur Sachenrecht')
    await waitFor(() =>
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
    )
  })

  it('opens from a click on the text too and saves with the save button', async () => {
    const { onSave, user } = setup()
    await user.click(screen.getByText('Klausur 1'))
    const input = screen.getByRole('textbox')
    await user.type(input, ' (neu)')
    await user.click(screen.getByRole('button', { name: 'Save title' }))
    expect(onSave).toHaveBeenCalledWith('Klausur 1 (neu)')
  })

  it('hands over null for a blank text', async () => {
    const { onSave, user } = setup()
    await user.click(screen.getByRole('button', { name: 'Edit title' }))
    await user.clear(screen.getByRole('textbox'))
    await user.keyboard('   {Enter}')
    expect(onSave).toHaveBeenCalledWith(null)
  })

  it('does not save an unchanged text', async () => {
    const { onSave, user } = setup()
    await user.click(screen.getByRole('button', { name: 'Edit title' }))
    await user.keyboard('{Enter}')
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  })

  it('cancels with Escape and the cancel button, keeping the old value', async () => {
    const { onSave, user } = setup()
    await user.click(screen.getByRole('button', { name: 'Edit title' }))
    await user.type(screen.getByRole('textbox'), ' changed{Escape}')
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.getByText('Klausur 1')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Edit title' }))
    expect(screen.getByRole('textbox')).toHaveValue('Klausur 1')
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('stays open with the typed text when saving fails', async () => {
    const onSave = jest.fn().mockRejectedValue(new Error('nope'))
    const { user } = setup({ onSave })
    await user.click(screen.getByRole('button', { name: 'Edit title' }))
    await user.clear(screen.getByRole('textbox'))
    await user.type(screen.getByRole('textbox'), 'Neu{Enter}')

    await waitFor(() => expect(onSave).toHaveBeenCalledWith('Neu'))
    await waitFor(() => expect(screen.getByRole('textbox')).not.toBeDisabled())
    expect(screen.getByRole('textbox')).toHaveValue('Neu')
  })

  it('disables the controls while saving', async () => {
    let finish: () => void = () => {}
    const onSave = jest.fn(
      () => new Promise<void>((resolve) => (finish = resolve)),
    )
    const { user } = setup({ onSave })
    await user.click(screen.getByRole('button', { name: 'Edit title' }))
    await user.type(screen.getByRole('textbox'), '!{Enter}')

    expect(screen.getByRole('textbox')).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Save title' })).toBeDisabled()
    finish()
    await waitFor(() =>
      expect(screen.queryByRole('textbox')).not.toBeInTheDocument(),
    )
  })

  it('renders only phrasing content, so it fits inside a heading', () => {
    const { container } = render(
      <h2>
        <InlineTextEdit value="Klausur" onSave={jest.fn()} {...labels} />
      </h2>,
    )
    expect(container.querySelector('h2 div')).toBeNull()
  })
})
