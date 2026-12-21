/**
 * @jest-environment node
 *
 * SSR guards: every legalDraft entry point must be a no-op without `window`
 * (the labeling editors are client components, but the module is imported
 * during server rendering of the page shell).
 */

import { loadLegalDraft, saveLegalDraft } from '@/lib/labeling/legalDraft'

describe('legalDraft without window (SSR)', () => {
  it('load returns null and save does not throw', () => {
    expect(typeof window).toBe('undefined')
    expect(loadLegalDraft('task-uuid', 'loesung')).toBeNull()
    expect(() => saveLegalDraft('task-uuid', 'loesung', 'inhalt')).not.toThrow()
  })
})
