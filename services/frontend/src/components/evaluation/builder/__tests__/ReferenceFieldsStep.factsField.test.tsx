/**
 * The reference step picks the task field with the case facts an LLM judge
 * sees (`metric_parameters.facts_field`); "Automatic" stores no field.
 *
 * @jest-environment jsdom
 */

import { fireEvent, render, screen } from '@testing-library/react'
import { AUTO_FACTS_FIELD, ReferenceFieldsStep } from '../ReferenceFieldsStep'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}))

const referenceOptions = [
  { value: 'Musterlösung', label: 'Musterlösung' },
  { value: 'Aufgabe', label: 'Aufgabe' },
]

function renderStep(value: string | undefined, onChange = jest.fn()) {
  render(
    <ReferenceFieldsStep
      referenceOptions={referenceOptions}
      selectedFields={['Musterlösung']}
      onFieldToggle={jest.fn()}
      factsField={{ value, onChange }}
    />,
  )
  return { onChange, select: screen.getByTestId('evaluation-facts-field') }
}

describe('ReferenceFieldsStep facts field', () => {
  it('lists Automatic first, then the task fields', () => {
    const { select } = renderStep(undefined)

    expect(select).toHaveValue(AUTO_FACTS_FIELD)
    expect(
      Array.from((select as HTMLSelectElement).options, (o) => o.value),
    ).toEqual([AUTO_FACTS_FIELD, 'Aufgabe', 'Musterlösung'])
    expect(
      screen.getByText(
        'evaluationBuilder.steps.referenceFields.factsField.label',
      ),
    ).toBeInTheDocument()
  })

  it('reports a chosen field, and no field for Automatic', () => {
    const { onChange, select } = renderStep('Aufgabe')

    expect(select).toHaveValue('Aufgabe')
    fireEvent.change(select, { target: { value: AUTO_FACTS_FIELD } })
    expect(onChange).toHaveBeenLastCalledWith(undefined)
    fireEvent.change(select, { target: { value: 'Musterlösung' } })
    expect(onChange).toHaveBeenLastCalledWith('Musterlösung')
  })

  it('keeps a stored field the task sample no longer shows', () => {
    const { select } = renderStep('Langtext')

    expect(select).toHaveValue('Langtext')
  })

  it('is hidden without the facts-field prop', () => {
    render(
      <ReferenceFieldsStep
        referenceOptions={referenceOptions}
        selectedFields={[]}
        onFieldToggle={jest.fn()}
      />,
    )
    expect(
      screen.queryByTestId('evaluation-facts-field'),
    ).not.toBeInTheDocument()
  })
})
