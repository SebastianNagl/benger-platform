/**
 * @jest-environment jsdom
 *
 * AngabeExtraSections — read-only case-side sections (Bearbeitervermerk /
 * Zusatzmaterial) rendered below the highlightable Sachverhalt. The helper
 * builds the section list from the Angabe config's resolved extra props;
 * blank/absent/non-string values yield no section.
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import {
  AngabeExtraSections,
  angabeExtraSections,
} from '@/components/labeling/annotations/AngabeExtraSections'

const t = (key: string) => key

describe('angabeExtraSections helper', () => {
  it('builds one section per non-blank string part, in exam order', () => {
    expect(angabeExtraSections(t, 'Nur Frage 1.', '§433 BGB')).toEqual([
      { title: 'student.exam.create.bearbeitervermerk', text: 'Nur Frage 1.' },
      { title: 'student.exam.create.zusatzmaterial', text: '§433 BGB' },
    ])
  })

  it('skips blank, absent, and non-string values', () => {
    expect(angabeExtraSections(t, '   ', undefined)).toEqual([])
    expect(angabeExtraSections(t, undefined, null)).toEqual([])
    expect(angabeExtraSections(t, 42 as any, { x: 1 } as any)).toEqual([])
    expect(angabeExtraSections(t, undefined, 'Material')).toEqual([
      { title: 'student.exam.create.zusatzmaterial', text: 'Material' },
    ])
  })
})

describe('AngabeExtraSections component', () => {
  it('renders nothing for an empty section list', () => {
    const { container } = render(<AngabeExtraSections sections={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders titled markdown sections', () => {
    render(
      <AngabeExtraSections
        sections={[
          { title: 'Bearbeitervermerk', text: 'Nur **Frage 1**.' },
          { title: 'Zusatzmaterial', text: '§433 BGB' },
        ]}
      />,
    )
    expect(screen.getByTestId('angabe-extra-sections')).toBeInTheDocument()
    expect(screen.getByText('Bearbeitervermerk')).toBeInTheDocument()
    expect(screen.getByText('Zusatzmaterial')).toBeInTheDocument()
    expect(screen.getByText(/Frage 1/)).toBeInTheDocument()
    expect(screen.getByText('§433 BGB')).toBeInTheDocument()
  })
})
