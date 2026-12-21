/**
 * The wizard's template list: the platform's exam template, and registered
 * templates joining the built-in ones (an overlay's version of a built-in
 * template takes its place).
 */
import { setRegistrationOwner } from '@/lib/extensions/owner'
import {
  _resetWizardTemplatesForTests,
  registerWizardTemplate,
} from '@/lib/extensions/wizardTemplates'
import { parseLabelConfig } from '@/lib/labelConfig/parser'

import {
  EXAM_SOLVING_LABEL_CONFIG,
  EXAM_SOLVING_TEMPLATE_ID,
  withRegisteredTemplates,
  type WizardTemplate,
} from '../templates'

jest.mock('@/lib/extensions/active', () => ({
  isOwnerActive: () => true,
}))

const t = (key: string) => `t:${key}`

const builtIn = (id: string): WizardTemplate => ({
  id,
  name: id,
  description: '',
  icon: '',
  category: 'NLP',
  config: '<View/>',
})

afterEach(() => {
  _resetWizardTemplatesForTests()
  setRegistrationOwner(null)
})

function registerAs(owner: string, id: string) {
  setRegistrationOwner(owner)
  registerWizardTemplate({
    id,
    nameKey: `${id}.name`,
    descriptionKey: `${id}.description`,
    icon: '',
    category: 'NLP',
    config: `<View><Header value="${owner}"/></View>`,
  })
  setRegistrationOwner(null)
}

describe('withRegisteredTemplates', () => {
  it('keeps the built-ins without registrations', () => {
    const list = withRegisteredTemplates([builtIn('a'), builtIn('b')], t)
    expect(list.map((x) => x.id)).toEqual(['a', 'b'])
  })

  it('lets a registered template replace the built-in of its id in place', () => {
    registerAs('overlay', 'b')
    registerAs('overlay', 'c')
    const list = withRegisteredTemplates([builtIn('a'), builtIn('b')], t)
    expect(list.map((x) => x.id)).toEqual(['a', 'b', 'c'])
    expect(list[1].config).toContain('overlay')
    expect(list[1].name).toBe('t:b.name')
    expect(list[2].description).toBe('t:c.description')
  })
})

describe('the exam template', () => {
  it('collects the four exam answer fields with the solution required', () => {
    expect(EXAM_SOLVING_TEMPLATE_ID).toBe('exam-solving')
    const parsed = parseLabelConfig(EXAM_SOLVING_LABEL_CONFIG)
    const tags = JSON.stringify(parsed)
    for (const tag of ['Angabe', 'Notizen', 'Gliederung', 'Loesung']) {
      expect(tags).toContain(`"${tag}"`)
    }
    expect(EXAM_SOLVING_LABEL_CONFIG).toMatch(
      /<Loesung name="loesung"[^>]*required="true"/,
    )
  })
})
