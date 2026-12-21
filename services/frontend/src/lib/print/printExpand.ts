import { createContext, useContext } from 'react'

/**
 * True inside a print sheet (a PDF export of a submission or a grading
 * sheet): every collapsible of the renderers inside renders open and drops
 * its toggle chrome, because collapsed sections are not in the DOM and would
 * be missing on paper. Default false, so on-screen rendering is unchanged.
 */
export const PrintExpandContext = createContext(false)

export function usePrintExpand(): boolean {
  return useContext(PrintExpandContext)
}
