/**
 * The shared Select mock (a native <select>), with each group heading kept
 * as a disabled, marked <option>, so a test reads the provider headings and
 * the model options in the order the picker shows them. The plain mock
 * drops headings, which keeps option queries stable elsewhere.
 *
 * A test file opts in (jest.mock must live in the test file itself):
 *
 *   jest.mock('@/components/shared/Select', () =>
 *     require('@/test-utils/selectWithHeadings').selectWithHeadings(),
 *   )
 *
 * and reads a picker with `shownOptions(select)`.
 */

import type { ReactNode } from 'react'

export function selectWithHeadings() {
  const actual = jest.requireActual('@/components/shared/Select')
  return {
    ...actual,
    // Not the mock's own SelectGroupLabel, so the mock keeps this element
    // in place as a non-option and renders it inside the native <select>.
    SelectGroupLabel: ({ children }: { children: ReactNode }) => (
      <option disabled value="" data-heading="">
        {children}
      </option>
    ),
  }
}

/** A picker's entries in order: `# <heading>` for a heading, else the value. */
export function shownOptions(select: HTMLSelectElement): string[] {
  return Array.from(select.options)
    .map((o) =>
      o.dataset.heading !== undefined ? `# ${o.textContent}` : o.value,
    )
    .filter(Boolean)
}
