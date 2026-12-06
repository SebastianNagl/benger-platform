import { draftSnapshot } from '../draftSnapshot'
import { ParsedComponent, parseLabelConfig } from '../parser'

function config(xml: string): ParsedComponent {
  const parsed = parseLabelConfig(xml)
  if ('message' in parsed) throw new Error(parsed.message)
  return parsed
}

// Expected shapes are the persisted annotation contract, including the
// { markdown } envelope used by all three markdown editor fields.
it.each(['Loesung', 'Gliederung', 'Notizen'])(
  'serializes a first or cleared %s draft without waiting for a blur annotation',
  (type) => {
    const tree = config(
      `<View><Text name="case" value="$text"/><${type} name="answer" toName="case"/></View>`,
    )
    for (const raw of ['new answer', '']) {
      expect(
        draftSnapshot(tree, new Map(), new Map([['answer', raw]])),
      ).toEqual([
        {
          from_name: 'answer',
          to_name: 'case',
          type: type.toLowerCase(),
          value: { markdown: raw },
        },
      ])
    }
  },
)

it('keeps annotation-only fields and snapshots all live values in their configured shapes', () => {
  const tree = config(
    '<View><TextArea name="answer" toName="case"/><Choices name="choice" toName="case"/><Number name="score" toName="case"/><Angabe name="spans" toName="case"/></View>',
  )
  const unchanged = {
    from_name: 'annotation-only',
    to_name: 'case',
    type: 'labels',
    value: { labels: ['keep'] },
  }
  const values = new Map<string, unknown>([
    ['answer', 'latest'],
    ['choice', ['yes']],
    ['score', 3],
    ['spans', { spans: [], comments: [] }],
  ])
  expect(
    draftSnapshot(tree, new Map([[unchanged.from_name, unchanged]]), values),
  ).toEqual([
    unchanged,
    {
      from_name: 'answer',
      to_name: 'case',
      type: 'textarea',
      value: { text: ['latest'] },
    },
    {
      from_name: 'choice',
      to_name: 'case',
      type: 'choices',
      value: { choices: ['yes'] },
    },
    {
      from_name: 'score',
      to_name: 'case',
      type: 'number',
      value: { number: 3 },
    },
    {
      from_name: 'spans',
      to_name: 'case',
      type: 'angabe',
      value: { spans: [], comments: [] },
    },
  ])
})

it('keeps restored fields already in their persisted envelopes when saving another field', () => {
  const tree = config(
    '<View><Choices name="choice" toName="case"/><Rating name="rating" toName="case"/><TextArea name="answer" toName="case"/></View>',
  )
  const values = new Map<string, unknown>([
    ['choice', { choices: ['yes'] }],
    ['rating', { rating: 4 }],
    ['answer', { text: ['restored'] }],
  ])
  expect(draftSnapshot(tree, new Map(), values)).toEqual([
    {
      from_name: 'choice',
      to_name: 'case',
      type: 'choices',
      value: { choices: ['yes'] },
    },
    {
      from_name: 'rating',
      to_name: 'case',
      type: 'rating',
      value: { rating: 4 },
    },
    {
      from_name: 'answer',
      to_name: 'case',
      type: 'textarea',
      value: { text: ['restored'] },
    },
  ])
})
