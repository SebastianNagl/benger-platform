/**
 * @jest-environment jsdom
 *
 * Exercises the LegalMarkdownProvider's public hook contract end-to-end
 * through a thin harness. The heading utilities (extractLegalHeadings,
 * diffHeadings, generateMarkdownFromHeadings, mergeHeadingsIntoMarkdown)
 * are the REAL platform/extended modules — the sync paths are asserted via
 * observable effects (callback fired, getFieldValue/getHeadings updated).
 */
import {
  LegalMarkdownProvider,
  useLegalMarkdown,
  useLegalMarkdownSafe,
} from '@/components/labeling/annotations/LegalMarkdownContext'
import '@testing-library/jest-dom'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'

const wrapper = ({ children }: { children: ReactNode }) => (
  <LegalMarkdownProvider>{children}</LegalMarkdownProvider>
)

describe('useLegalMarkdown / useLegalMarkdownSafe', () => {
  it('throws when useLegalMarkdown is used outside a provider', () => {
    const spy = jest.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => renderHook(() => useLegalMarkdown())).toThrow(
      /must be used within a LegalMarkdownProvider/,
    )
    spy.mockRestore()
  })

  it('returns null from useLegalMarkdownSafe outside a provider', () => {
    const { result } = renderHook(() => useLegalMarkdownSafe())
    expect(result.current).toBeNull()
  })

  it('returns the context value from useLegalMarkdownSafe inside a provider', () => {
    const { result } = renderHook(() => useLegalMarkdownSafe(), { wrapper })
    expect(result.current).not.toBeNull()
    expect(typeof result.current?.registerField).toBe('function')
  })
})

describe('LegalMarkdownProvider — field registration', () => {
  it('registers and unregisters fields, exposing them via getNavigableFields', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })

    act(() => {
      result.current.registerField({ name: 'angabe', type: 'angabe' })
      result.current.registerField({ name: 'notizen', type: 'notizen' })
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
    })

    // Navigation order is angabe > notizen > gliederung > loesung.
    expect(result.current.getNavigableFields()).toEqual([
      'angabe',
      'notizen',
      'gliederung',
      'loesung',
    ])

    act(() => {
      result.current.unregisterField('notizen')
    })
    expect(result.current.getNavigableFields()).toEqual([
      'angabe',
      'gliederung',
      'loesung',
    ])
  })

  it('resolves a linked field, returning undefined when no link is set', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
    })

    expect(result.current.getLinkedField('loesung')).toEqual({
      name: 'gliederung',
      type: 'gliederung',
    })
    // gliederung has no linkedTo → undefined
    expect(result.current.getLinkedField('gliederung')).toBeUndefined()
    // unknown name → undefined
    expect(result.current.getLinkedField('missing')).toBeUndefined()
  })
})

describe('LegalMarkdownProvider — field values & headings', () => {
  it('stores and reads field values, defaulting to empty string', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })

    expect(result.current.getFieldValue('gliederung')).toBe('')
    act(() => {
      result.current.setFieldValue('gliederung', '# A. Anspruch')
    })
    expect(result.current.getFieldValue('gliederung')).toBe('# A. Anspruch')
  })

  it('stores and reads headings, defaulting to an empty array', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })

    expect(result.current.getHeadings('gliederung')).toEqual([])
    const headings = [
      { prefix: 'A.', text: 'Anspruch', level: 1, line: 0, valid: true } as any,
    ]
    act(() => {
      result.current.setHeadings('gliederung', headings)
    })
    expect(result.current.getHeadings('gliederung')).toEqual(headings)
  })

  it('drops headings for a field when it is unregistered', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const headings = [
      { prefix: 'A.', text: 'X', level: 1, line: 0, valid: true } as any,
    ]
    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.setHeadings('gliederung', headings)
    })
    expect(result.current.getHeadings('gliederung')).toEqual(headings)

    act(() => {
      result.current.unregisterField('gliederung')
    })
    expect(result.current.getHeadings('gliederung')).toEqual([])
  })
})

describe('LegalMarkdownProvider — modal navigation state', () => {
  it('tracks activeModal via setActiveModal and navigateToField', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })

    expect(result.current.activeModal).toBeNull()
    act(() => {
      result.current.setActiveModal('gliederung')
    })
    expect(result.current.activeModal).toBe('gliederung')

    act(() => {
      result.current.navigateToField('loesung')
    })
    expect(result.current.activeModal).toBe('loesung')

    act(() => {
      result.current.setActiveModal(null)
    })
    expect(result.current.activeModal).toBeNull()
  })
})

describe('LegalMarkdownProvider — value-change callbacks', () => {
  it('registers and unregisters value-change callbacks', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()

    act(() => {
      result.current.registerValueChangeCallback(cb)
    })
    // Idempotent unregister of an unknown callback is a no-op (Set.delete).
    act(() => {
      result.current.unregisterValueChangeCallback(jest.fn())
    })
    act(() => {
      result.current.unregisterValueChangeCallback(cb)
    })
    // After unregistering, a sync must not call the removed callback.
    act(() => {
      result.current.syncHeadingsFromSource('gliederung')
    })
    expect(cb).not.toHaveBeenCalled()
  })
})

describe('LegalMarkdownProvider — syncHeadingsFromSource', () => {
  it('does nothing for an unregistered source field', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()
    act(() => {
      result.current.registerValueChangeCallback(cb)
      result.current.syncHeadingsFromSource('nope')
    })
    expect(cb).not.toHaveBeenCalled()
  })

  it('generates Loesung markdown from Gliederung headings and notifies listeners', () => {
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
      // Gliederung carries one valid heading; Loesung starts empty.
      result.current.setHeadings('gliederung', [
        {
          prefix: 'A.',
          text: 'Anspruch',
          level: 1,
          line: 0,
          valid: true,
        } as any,
      ])
    })

    act(() => {
      result.current.syncHeadingsFromSource('gliederung')
    })

    // The empty linked field is generated from scratch and contains the heading.
    expect(cb).toHaveBeenCalledWith(
      'loesung',
      expect.stringContaining('A. Anspruch'),
    )
    expect(result.current.getFieldValue('loesung')).toContain('A. Anspruch')
    // The sync timestamp advances so dependent effects can react.
    expect(result.current.lastSyncTimestamp).toBeGreaterThan(0)
  })

  it('does not regenerate a field that has held prose into headings-only when its cached value reads empty', () => {
    // Reproduces the Klausur data-loss bug: the Lösung held a full solution, but
    // the cached field value lagged to empty (during field navigation / remount).
    // A Gliederung heading change must NOT regenerate the Lösung from headings
    // alone and clobber the prose.
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()
    const headingA = {
      prefix: 'A.',
      text: 'Diebstahl',
      level: 1,
      line: 0,
      valid: true,
    } as any
    const headingB = {
      prefix: 'B.',
      text: 'Betrug',
      level: 1,
      line: 0,
      valid: true,
    } as any

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      // Lösung first holds real prose → marks the field as "has had body".
      result.current.setFieldValue(
        'loesung',
        '## A. Diebstahl\n\nA hat die fremde Sache weggenommen.',
      )
      result.current.setHeadings('loesung', [headingA])
      // Cache then lags to empty while the live editor still holds the prose.
      result.current.setFieldValue('loesung', '')
      result.current.registerValueChangeCallback(cb)
      // Gliederung gains a heading → would otherwise regenerate the Lösung.
      result.current.setHeadings('gliederung', [headingA, headingB])
    })

    act(() => {
      result.current.syncHeadingsFromSource('gliederung')
    })

    // The destructive headings-only regeneration is skipped entirely.
    expect(cb).not.toHaveBeenCalled()
    expect(result.current.getFieldValue('loesung')).toBe('')
  })

  it('applies the same guard on the reverse Lösung→Gliederung sync', () => {
    // Symmetric to the forward case: a Gliederung that has held body prose must
    // not be regenerated into a headings-only skeleton when its cache reads empty.
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()
    const headingA = {
      prefix: 'A.',
      text: 'Anspruch',
      level: 1,
      line: 0,
      valid: true,
    } as any
    const headingB = {
      prefix: 'B.',
      text: 'Gegenanspruch',
      level: 1,
      line: 0,
      valid: true,
    } as any

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      // Gliederung has held prose (notes under a heading) → "has had body".
      result.current.setFieldValue(
        'gliederung',
        '# A. Anspruch\n\nStichpunkte zur Prüfung.',
      )
      result.current.setHeadings('gliederung', [headingA])
      result.current.setFieldValue('gliederung', '') // cache lags to empty
      result.current.registerValueChangeCallback(cb)
      // Lösung (source) gains a heading → reverse sync would regenerate Gliederung.
      result.current.setHeadings('loesung', [headingA, headingB])
    })

    act(() => {
      result.current.syncHeadingsFromSource('loesung')
    })

    expect(cb).not.toHaveBeenCalled()
    expect(result.current.getFieldValue('gliederung')).toBe('')
  })

  it('merges heading changes into a field that has prose without dropping the body', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()
    const loesungHeading = {
      prefix: 'A.',
      text: 'Diebstahl',
      level: 1,
      line: 0,
      valid: true,
    } as any
    const gliederungHeading = {
      prefix: 'A.',
      text: 'Diebstahl und Betrug',
      level: 1,
      line: 0,
      valid: true,
    } as any

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      result.current.setFieldValue(
        'loesung',
        '# A. Diebstahl\n\nA hat die fremde Sache weggenommen.',
      )
      result.current.setHeadings('loesung', [loesungHeading])
      result.current.registerValueChangeCallback(cb)
      // Gliederung renames the heading (modified, same prefix).
      result.current.setHeadings('gliederung', [gliederungHeading])
    })

    act(() => {
      result.current.syncHeadingsFromSource('gliederung')
    })

    // Body prose is preserved; only the heading text is updated.
    expect(cb).toHaveBeenCalledWith(
      'loesung',
      expect.stringContaining('A hat die fremde Sache weggenommen.'),
    )
    expect(result.current.getFieldValue('loesung')).toContain(
      'A hat die fremde Sache weggenommen.',
    )
  })

  it('does not notify when the linked field already matches the source headings', () => {
    const { result } = renderHook(() => useLegalMarkdown(), { wrapper })
    const cb = jest.fn()
    const heading = {
      prefix: 'A.',
      text: 'Anspruch',
      level: 1,
      line: 0,
      valid: true,
    } as any

    act(() => {
      result.current.registerField({ name: 'gliederung', type: 'gliederung' })
      result.current.registerField({
        name: 'loesung',
        type: 'loesung',
        linkedTo: 'gliederung',
      })
      result.current.registerValueChangeCallback(cb)
      result.current.setHeadings('gliederung', [heading])
      // Target already has the same heading + value → diff is empty.
      result.current.setHeadings('loesung', [heading])
      result.current.setFieldValue('loesung', '# A. Anspruch')
    })

    act(() => {
      result.current.syncHeadingsFromSource('gliederung')
    })

    expect(cb).not.toHaveBeenCalled()
  })
})
