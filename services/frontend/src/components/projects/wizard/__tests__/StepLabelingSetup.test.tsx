/**
 * The annotation setup step: template cards are real buttons (pickable with
 * the keyboard, saying which one is chosen) and every caption is either
 * bound to its field or names a group.
 *
 * @jest-environment jsdom
 */

import '@testing-library/jest-dom'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StepLabelingSetup } from '../StepLabelingSetup'
import { LabelingTemplate } from '../types'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    locale: 'en',
  }),
}))

const qa: LabelingTemplate = {
  id: 'question-answering',
  name: 'Question answering',
  description: 'Answer from the context',
  icon: '❓',
  category: 'NLP',
  config: '<View><Text name="q" value="$q"/></View>',
}
const span: LabelingTemplate = {
  id: 'span-annotation',
  name: 'Span annotation',
  description: 'Mark text spans',
  icon: '🏷️',
  category: 'NLP',
  config: '<View><Labels name="l" toName="t"/></View>',
}

function renderStep(labelingConfig: LabelingTemplate | null = null) {
  const onChange = jest.fn()
  const utils = render(
    <StepLabelingSetup
      labelingConfig={labelingConfig}
      onChange={onChange}
      nlpTemplates={[qa, span]}
    />,
  )
  return { onChange, ...utils }
}

describe('StepLabelingSetup', () => {
  it('offers the templates as buttons in a captioned group', () => {
    renderStep(qa)
    const group = screen.getByRole('group', {
      name: 'projects.creation.wizard.step3.templates.label',
    })
    expect(group).toHaveAccessibleDescription(
      'projects.creation.wizard.step3.templates.description',
    )
    const chosen = screen.getByRole('button', { name: /Question answering/ })
    expect(chosen).toHaveAttribute('aria-pressed', 'true')
    expect(group).toContainElement(chosen)
    expect(
      screen.getByRole('button', { name: /Span annotation/ }),
    ).toHaveAttribute('aria-pressed', 'false')
  })

  it('picks a template with the keyboard', async () => {
    const user = userEvent.setup()
    const { onChange } = renderStep()
    screen.getByTestId('project-create-template-span-annotation').focus()
    await user.keyboard('{Enter}')
    expect(onChange).toHaveBeenCalledWith(span)
  })

  it('picks a template on click', () => {
    const { onChange } = renderStep()
    fireEvent.click(
      screen.getByTestId('project-create-template-question-answering'),
    )
    expect(onChange).toHaveBeenCalledWith(qa)
  })

  it('labels the custom configuration field and binds every label', async () => {
    const user = userEvent.setup()
    const { container } = renderStep(qa)
    await user.click(screen.getByTestId('project-create-custom-tab'))
    const field = await screen.findByLabelText(
      'projects.creation.wizard.step3.custom.label',
    )
    expect(field).toBe(
      screen.getByTestId('project-create-custom-config-textarea'),
    )
    expect(field).toHaveAccessibleDescription(
      'projects.creation.wizard.step3.custom.description',
    )
    for (const label of container.querySelectorAll('label')) {
      expect((label as HTMLLabelElement).control).toBeInstanceOf(HTMLElement)
    }
  })
})
