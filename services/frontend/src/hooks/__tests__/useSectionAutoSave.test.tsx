/**
 * @jest-environment jsdom
 *
 * useSectionAutoSave: a self-saving settings section on the platform's
 * shared auto-save. Only confirmed values are saved, a save shows the one
 * saved toast with an undo, the section shows the stored value after a
 * save, a commit saves at once, and `askOnce` asks only for the first risky
 * change while the section is open.
 */
import { registerSettingRisk } from '@/components/shared/settingRisk'
import '@testing-library/jest-dom'
import { fireEvent, screen } from '@testing-library/react'
import { useState } from 'react'

import { riskChange, useSectionAutoSave } from '@/hooks/useSectionAutoSave'
import {
  advance,
  cancelRisk,
  confirmRisk,
  renderWithRisks,
  savedToasts,
  undoLastSave,
} from '@/test-utils/settingsHarness'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))
const mockAddToast = jest.fn()
jest.mock('@/components/shared/Toast', () => ({
  useToast: () => ({ addToast: mockAddToast }),
}))

registerSettingRisk('test_level', {
  isRisky: (_from, to) => (to as number) > 5,
  label: () => 'Level',
  consequence: () => 'Everyone sees it',
})

function Section({
  save,
  askOnce,
  isValid,
}: {
  save: (value: number) => Promise<void>
  askOnce?: boolean
  isValid?: (value: number) => boolean
}) {
  const [stored, setStored] = useState(1)
  const section = useSectionAutoSave<number>({
    stored,
    askOnce,
    isValid,
    riskChanges: (from, to) => riskChange('test_level', from, to),
    save: async (value) => {
      await save(value)
      // The server normalizes: it stores the value rounded down to even.
      setStored(value - (value % 2))
    },
  })
  return (
    <div>
      <span data-testid="value">{String(section.value)}</span>
      {section.dirty && <span data-testid="dirty" />}
      {section.invalid && <span data-testid="invalid" />}
      {[3, 7, 8, 9].map((n) => (
        <button key={n} onClick={() => section.change(n)}>
          set {n}
        </button>
      ))}
      <button onClick={() => section.change(4, { commit: true })}>
        commit 4
      </button>
      <button
        onClick={() =>
          section.change(9, { onCancel: () => mockAddToast('cancelled') })
        }
      >
        risky with cancel
      </button>
      <button onClick={() => section.discard()}>discard</button>
    </div>
  )
}

const value = () => screen.getByTestId('value')
const click = (name: string) =>
  fireEvent.click(screen.getByRole('button', { name }))

beforeEach(() => {
  jest.useFakeTimers()
  mockAddToast.mockReset()
})
afterEach(() => {
  jest.useRealTimers()
})

describe('useSectionAutoSave', () => {
  it('saves a change a moment later and then shows the stored value', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('set 3')
    expect(value()).toHaveTextContent('3')
    expect(screen.getByTestId('dirty')).toBeInTheDocument()
    expect(save).not.toHaveBeenCalled()
    await advance()
    expect(save).toHaveBeenCalledWith(3)
    // Stored (normalized by the server): 2.
    expect(value()).toHaveTextContent('2')
    expect(screen.queryByTestId('dirty')).not.toBeInTheDocument()
    expect(savedToasts(mockAddToast)).toHaveLength(1)
    // Showing the normalized stored value is no new change: no second save
    // and no second toast (seen live with SEB hosts).
    await advance(5000)
    expect(save).toHaveBeenCalledTimes(1)
    expect(savedToasts(mockAddToast)).toHaveLength(1)
  })

  it('saves at once on commit', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('commit 4')
    await advance(0)
    expect(save).toHaveBeenCalledWith(4)
  })

  it('ignores a change to the value shown', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('set 3')
    click('set 3')
    await advance()
    expect(save).toHaveBeenCalledTimes(1)
  })

  it('asks before a risky change and applies nothing when cancelled', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('risky with cancel')
    expect(await screen.findByText(/Everyone sees it/)).toBeInTheDocument()
    await cancelRisk()
    expect(value()).toHaveTextContent('1')
    expect(mockAddToast).toHaveBeenCalledWith('cancelled')
    await advance()
    expect(save).not.toHaveBeenCalled()

    click('set 7')
    await confirmRisk()
    expect(value()).toHaveTextContent('7')
    await advance()
    expect(save).toHaveBeenCalledWith(7)
  })

  it('asks every time without askOnce', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('set 7')
    await confirmRisk()
    click('set 9')
    await confirmRisk()
    expect(value()).toHaveTextContent('9')
  })

  it('with askOnce asks only for the first confirmed risky change', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} askOnce />)
    // A change that needs no confirmation does not count as asked.
    click('set 3')
    click('set 7')
    await confirmRisk()
    expect(value()).toHaveTextContent('7')
    click('set 9')
    // Applied without a second dialog.
    expect(value()).toHaveTextContent('9')
  })

  it('undoes a saved change, confirming a risky undo first', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('set 3')
    await advance()
    click('set 8')
    await confirmRisk()
    await advance()
    expect(save).toHaveBeenLastCalledWith(8)
    expect(value()).toHaveTextContent('8')
    undoLastSave(mockAddToast)
    await advance(0)
    expect(save).toHaveBeenLastCalledWith(2)
    expect(value()).toHaveTextContent('2')

    // Undoing back to a risky value asks.
    undoLastSave(mockAddToast)
    await confirmRisk()
    await advance(0)
    expect(save).toHaveBeenLastCalledWith(8)
  })

  it('never saves an invalid value and keeps it shown', async () => {
    const save = jest.fn().mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} isValid={(v) => v !== 3} />)
    click('set 3')
    await advance()
    expect(save).not.toHaveBeenCalled()
    expect(value()).toHaveTextContent('3')
    expect(screen.getByTestId('invalid')).toBeInTheDocument()
    click('discard')
    expect(value()).toHaveTextContent('1')
  })

  it('keeps a change unsaved when the save fails', async () => {
    const save = jest.fn().mockRejectedValue(new Error('down'))
    renderWithRisks(<Section save={save} />)
    click('set 3')
    await advance()
    expect(value()).toHaveTextContent('3')
    expect(screen.getByTestId('dirty')).toBeInTheDocument()
    expect(savedToasts(mockAddToast)).toHaveLength(0)
  })

  it('keeps a change made while the previous one was saving', async () => {
    let finish: () => void = () => {}
    const save = jest
      .fn()
      .mockImplementationOnce(
        () => new Promise<void>((resolve) => (finish = resolve)),
      )
      .mockResolvedValue(undefined)
    renderWithRisks(<Section save={save} />)
    click('set 3')
    await advance()
    expect(save).toHaveBeenCalledWith(3)
    click('commit 4')
    finish()
    await advance(0)
    // The newer change is still shown, then saved itself.
    expect(value()).toHaveTextContent('4')
    await advance()
    expect(save).toHaveBeenLastCalledWith(4)
  })
})

describe('riskChange', () => {
  it('names a change only when the value differs', () => {
    expect(riskChange('k', 1, 1)).toEqual([])
    expect(riskChange('k', null, undefined)).toEqual([])
    expect(riskChange('k', { a: 1 }, { a: 2 })).toEqual([
      { key: 'k', from: { a: 1 }, to: { a: 2 } },
    ])
  })
})
