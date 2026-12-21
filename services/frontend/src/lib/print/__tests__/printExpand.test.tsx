/**
 * @jest-environment jsdom
 *
 * The two render contexts the grading renderers read: a print sheet opens
 * every collapsible, the solver's own view drops the grader heading.
 */
import { renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'

import {
  OwnGradingViewContext,
  useOwnGradingView,
} from '@/lib/evaluation/ownGradingView'
import { PrintExpandContext, usePrintExpand } from '@/lib/print/printExpand'

it('both are off outside their provider and on inside it', () => {
  expect(renderHook(() => usePrintExpand()).result.current).toBe(false)
  expect(renderHook(() => useOwnGradingView()).result.current).toBe(false)
  const print = ({ children }: { children: ReactNode }) => (
    <PrintExpandContext.Provider value>{children}</PrintExpandContext.Provider>
  )
  const own = ({ children }: { children: ReactNode }) => (
    <OwnGradingViewContext.Provider value>
      {children}
    </OwnGradingViewContext.Provider>
  )
  expect(
    renderHook(() => usePrintExpand(), { wrapper: print }).result.current,
  ).toBe(true)
  expect(
    renderHook(() => useOwnGradingView(), { wrapper: own }).result.current,
  ).toBe(true)
})
