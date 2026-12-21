import { createContext, useContext } from 'react'

/**
 * True inside the solver's own view of their gradings: the card title
 * already names the grader in the solver's words (an AI grading along a
 * grading sheet, say), so the renderers of a grading deep in a card drop
 * their own grader heading.
 */
export const OwnGradingViewContext = createContext(false)

export function useOwnGradingView(): boolean {
  return useContext(OwnGradingViewContext)
}
