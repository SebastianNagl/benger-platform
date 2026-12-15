import { shortTaskLabel, taskDisplayLabel } from '../taskLabel'

const words: Record<string, string> = { en: 'Task', de: 'Aufgabe' }

function translator(language: string) {
  return (key: string, vars?: Record<string, any>) => {
    expect(key).toBe('tasks.detail.taskLabel')
    return `${words[language]} ${vars?.id}`
  }
}

describe('shortTaskLabel', () => {
  it('uses the number, else the start of the id', () => {
    expect(shortTaskLabel({ id: 'abcdef12-3456', inner_id: 4 })).toBe('4')
    expect(shortTaskLabel({ id: 'abcdef12-3456', inner_id: null })).toBe(
      'abcdef12',
    )
  })
})

describe('taskDisplayLabel', () => {
  it('shows the title when there is one', () => {
    expect(
      taskDisplayLabel(
        { id: 'x', inner_id: 2, title: '  Klausur Sachenrecht ' },
        translator('de'),
      ),
    ).toBe('Klausur Sachenrecht')
  })

  it.each([
    ['de', null, 'Aufgabe 2'],
    ['en', undefined, 'Task 2'],
    ['en', '   ', 'Task 2'],
  ])(
    'falls back to the numbered label (%s, title %p)',
    (lang, title, label) => {
      expect(
        taskDisplayLabel({ id: 'x', inner_id: 2, title }, translator(lang)),
      ).toBe(label)
    },
  )
})
