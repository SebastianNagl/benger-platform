/**
 * Test harness for the project page's self-saving sections: the platform's
 * shared auto-save (one "Gespeichert" toast with "Rückgängig") and risk
 * confirmation. A test registers the risky settings it needs itself.
 *
 * A test file mocks the toast hook with the recorder below (jest.mock must
 * live in the test file itself):
 *
 *   const mockAddToast = jest.fn()
 *   jest.mock('@/components/shared/Toast', () => ({
 *     useToast: () => ({ addToast: mockAddToast, showToast: mockAddToast }),
 *   }))
 */

import { SettingRiskProvider } from '@/components/shared/settingRisk'
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { ReactElement } from 'react'

/** The success toasts the auto-save showed (one per saved batch). */
export function savedToasts(addToast: jest.Mock) {
  return addToast.mock.calls.filter(([, type]) => type === 'success')
}

/** Click "Rückgängig" on the last saved toast. */
export function undoLastSave(addToast: jest.Mock) {
  const calls = savedToasts(addToast)
  const action = calls[calls.length - 1]?.[3]?.action
  if (!action) throw new Error('the last saved toast has no undo')
  act(() => action.onClick())
}

/** Render inside the project page's risk confirmation. */
export function renderWithRisks(
  ui: ReactElement,
  { runningExam = false }: { runningExam?: boolean } = {},
) {
  return render(
    <SettingRiskProvider
      context={{ project: null, runningExam, submittedCount: 0 }}
    >
      {ui}
    </SettingRiskProvider>,
  )
}

/** Answer the open risk confirmation (the answer settles a promise). */
async function answerRisk(testId: string) {
  fireEvent.click(await screen.findByTestId(testId))
  await act(async () => {})
}

export const confirmRisk = () => answerRisk('confirm-dialog-confirm-button')
export const cancelRisk = () => answerRisk('confirm-dialog-cancel-button')

/** Let the auto-save's delay pass (fake timers). */
export async function advance(ms = 2500) {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(ms)
  })
}
