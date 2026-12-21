/**
 * @jest-environment jsdom
 *
 * Branch coverage: LegalMarkdownContext.tsx — the sync paths the primary
 * LegalMarkdownContext.test leaves cold:
 *   - L240: Gliederung -> Loesung sync that MERGES into existing target content
 *     (non-empty target) rather than generating from scratch.
 *   - L254-277: the reverse Loesung -> Gliederung sync branch (source field is a
 *     `loesung` linked to a gliederung target), both the generate-from-empty
 *     and the merge-into-existing sub-branches.
 *
 * Uses the REAL heading utilities (extractLegalHeadings / diffHeadings /
 * mergeHeadingsIntoMarkdown / generateMarkdownFromHeadings) and asserts via the
 * observable value-change callback + getFieldValue, mirroring the primary test.
 */
import {
  LegalMarkdownProvider,
  useLegalMarkdown,
} from '@/components/labeling/annotations/LegalMarkdownContext'
import '@testing-library/jest-dom'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'

const wrapper = ({ children }: { children: ReactNode }) => (
  <LegalMarkdownProvider>{children}</LegalMarkdownProvider>
)

const heading = (prefix: string, text: string, level = 1) =>
  ({ prefix, text, level, line: 0, valid: true }) as any

describe('LegalMarkdownProvider — sync merge & reverse branches', () => {
  it('merges new Gliederung headings into a non-empty Loesung (L240 merge path)', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      result.current.registerValueChangeCallback(cb)
      // Loesung already has substantive content + heading A.
      result.current.setFieldValue(
        'loesung',
        '# A. Anspruch\n\nbereits geschrieben',
      )
      result.current.setHeadings('loesung', [heading('A.', 'Anspruch')])
      // Gliederung gains a SECOND heading B -> diff.added=[B] -> merge into
      // the existing Loesung content (not generate-from-scratch).
      result.current.setHeadings('gliederung', [
        heading('A.', 'Anspruch'),
        heading('B.', 'Zweiter Anspruch'),
      ])
    })

    act(() => {
      result.current.syncHeadingsFromSource('gliederung')
    })

    expect(cb).toHaveBeenCalledWith(
      'loesung',
      expect.stringContaining('B. Zweiter Anspruch'),
    )
    const merged = result.current.getFieldValue('loesung')
    expect(merged).toContain('# A. Anspruch')
    expect(merged).toContain('bereits geschrieben') // user content preserved
    expect(merged).toContain('# B. Zweiter Anspruch')
  })

  it('reverse-syncs Loesung headings into an empty Gliederung (L254-277 generate branch)', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      result.current.registerValueChangeCallback(cb)
      // Loesung (the SOURCE here) carries a heading; Gliederung is empty.
      result.current.setHeadings('loesung', [heading('A.', 'Anspruch')])
    })

    act(() => {
      // Sync FROM the loesung — exercises the reverse branch keyed on
      // sourceField.type === 'loesung' && sourceField.linkedTo === fieldName.
      result.current.syncHeadingsFromSource('loesung')
    })

    expect(cb).toHaveBeenCalledWith(
      'gliederung',
      expect.stringContaining('A. Anspruch'),
    )
    expect(result.current.getFieldValue('gliederung')).toContain('A. Anspruch')
  })

  it('reverse-syncs by MERGING into a non-empty Gliederung', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      result.current.registerValueChangeCallback(cb)
      // Gliederung already has A with content; Loesung adds B.
      result.current.setFieldValue(
        'gliederung',
        '# A. Anspruch\n\nGliederungstext',
      )
      result.current.setHeadings('gliederung', [heading('A.', 'Anspruch')])
      result.current.setHeadings('loesung', [
        heading('A.', 'Anspruch'),
        heading('B.', 'Zweiter'),
      ])
    })

    act(() => {
      result.current.syncHeadingsFromSource('loesung')
    })

    expect(cb).toHaveBeenCalledWith(
      'gliederung',
      expect.stringContaining('B. Zweiter'),
    )
    const merged = result.current.getFieldValue('gliederung')
    expect(merged).toContain('Gliederungstext') // preserved
    expect(merged).toContain('# B. Zweiter')
  })

  it('does not reverse-sync when the diff is empty', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()
    const a = heading('A.', 'Anspruch')

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      result.current.registerValueChangeCallback(cb)
      result.current.setHeadings('loesung', [a])
      // Gliederung already matches the source heading exactly -> empty diff.
      result.current.setHeadings('gliederung', [a])
      result.current.setFieldValue('gliederung', '# A. Anspruch')
    })

    act(() => {
      result.current.syncHeadingsFromSource('loesung')
    })

    expect(cb).not.toHaveBeenCalled()
  })
})
