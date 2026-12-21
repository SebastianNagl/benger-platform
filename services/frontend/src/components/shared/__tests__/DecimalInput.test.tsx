/**
 * @jest-environment jsdom
 *
 * DecimalInput: a number field that writes decimals as the page does
 * ("2,5" in German and French, "2.5" in English) and reads either.
 */
import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'

import {
  DecimalInput,
  formatDecimalInput,
  parseDecimalInput,
} from '@/components/shared/DecimalInput'

function Field({ locale, start }: { locale: string; start: number }) {
  const [value, setValue] = useState(start)
  return (
    <>
      <DecimalInput
        value={value}
        locale={locale}
        onValueChange={setValue}
        data-testid="field"
      />
      <span data-testid="number">{String(value)}</span>
      <button type="button" onClick={() => setValue(4)}>
        reset
      </button>
    </>
  )
}

/** A form that keeps no NaN: an empty or half-typed field counts as 0. */
function ZeroField() {
  const [value, setValue] = useState(3)
  return (
    <>
      <DecimalInput
        value={value}
        locale="de"
        onValueChange={(next) => setValue(Number.isFinite(next) ? next : 0)}
        data-testid="field"
      />
      <span data-testid="number">{String(value)}</span>
    </>
  )
}

/** A form that clamps a score to at most 10, as a dimension maximum does. */
function ClampField() {
  const [value, setValue] = useState(3)
  return (
    <>
      <DecimalInput
        value={value}
        locale="de"
        onValueChange={(next) => setValue(Math.min(10, next))}
        data-testid="field"
      />
      <span data-testid="number">{String(value)}</span>
    </>
  )
}

describe('parseDecimalInput and formatDecimalInput', () => {
  it.each([
    ['2,5', 2.5],
    ['2.5', 2.5],
    [' 3,25 ', 3.25],
    ['17', 17],
    [',5', 0.5],
    ['2,', 2],
  ])('reads %p as %p', (text, number) => {
    expect(parseDecimalInput(text)).toBe(number)
  })

  it.each(['', 'abc', '2,5,1', '1e3', '2,5 pts'])(
    'reads %p as no number',
    (text) => {
      expect(parseDecimalInput(text)).toBeNaN()
    },
  )

  it('writes the separator of the page language', () => {
    expect(formatDecimalInput(2.5, 'de')).toBe('2,5')
    expect(formatDecimalInput(2.5, 'fr')).toBe('2,5')
    expect(formatDecimalInput(2.5, 'en')).toBe('2.5')
    expect(formatDecimalInput(Number.NaN, 'de')).toBe('')
  })
})

describe('DecimalInput', () => {
  it('shows a German value with a comma and keeps what is typed', () => {
    render(<Field locale="de" start={3.25} />)
    const field = screen.getByTestId('field')
    expect(field).toHaveValue('3,25')
    fireEvent.change(field, { target: { value: '2,' } })
    expect(field).toHaveValue('2,')
    expect(screen.getByTestId('number')).toHaveTextContent('2')
    fireEvent.change(field, { target: { value: '2,75' } })
    expect(screen.getByTestId('number')).toHaveTextContent('2.75')
    fireEvent.blur(field)
    expect(field).toHaveValue('2,75')
  })

  it('accepts a dot in German too and writes it back with a comma', () => {
    render(<Field locale="de" start={0} />)
    const field = screen.getByTestId('field')
    fireEvent.change(field, { target: { value: '1.5' } })
    expect(screen.getByTestId('number')).toHaveTextContent('1.5')
    fireEvent.blur(field)
    expect(field).toHaveValue('1,5')
  })

  it('shows English with a dot', () => {
    render(<Field locale="en" start={2.5} />)
    expect(screen.getByTestId('field')).toHaveValue('2.5')
  })

  it('reports an empty field as no number and takes a new value from outside', () => {
    render(<Field locale="fr" start={2.5} />)
    const field = screen.getByTestId('field')
    fireEvent.change(field, { target: { value: '' } })
    expect(screen.getByTestId('number')).toHaveTextContent('NaN')
    fireEvent.click(screen.getByText('reset'))
    expect(field).toHaveValue('4')
  })

  it('keeps an empty field while focused when the form counts it as 0, and shows 0 on blur', () => {
    render(<ZeroField />)
    const field = screen.getByTestId('field')
    fireEvent.focus(field)
    fireEvent.change(field, { target: { value: '' } })
    expect(field).toHaveValue('')
    expect(screen.getByTestId('number')).toHaveTextContent('0')
    fireEvent.change(field, { target: { value: '2,5' } })
    expect(field).toHaveValue('2,5')
    expect(screen.getByTestId('number')).toHaveTextContent('2.5')
    fireEvent.change(field, { target: { value: '' } })
    expect(field).toHaveValue('')
    fireEvent.blur(field)
    // The form counts the empty field as 0, and the field says so.
    expect(field).toHaveValue('0')
    expect(screen.getByTestId('number')).toHaveTextContent('0')
  })

  it('shows the clamped number at once while focused', () => {
    render(<ClampField />)
    const field = screen.getByTestId('field')
    fireEvent.focus(field)
    fireEvent.change(field, { target: { value: '25' } })
    expect(screen.getByTestId('number')).toHaveTextContent('10')
    expect(field).toHaveValue('10')
    fireEvent.change(field, { target: { value: '7,5' } })
    expect(field).toHaveValue('7,5')
  })
})
