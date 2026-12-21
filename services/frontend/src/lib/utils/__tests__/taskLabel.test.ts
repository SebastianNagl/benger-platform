import {
  cleanTaskTitle,
  numberWithTitle,
  shortTaskLabel,
  taskDisplayLabel,
} from '../taskLabel'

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

describe('numberWithTitle', () => {
  it('puts the title after the number', () => {
    expect(numberWithTitle(3, 'BGB AT')).toBe('3: BGB AT')
    expect(numberWithTitle('12', 'Klausur 2')).toBe('12: Klausur 2')
  })

  it('keeps the bare number for a task without a title', () => {
    expect(numberWithTitle(3, null)).toBe('3')
    expect(numberWithTitle(3, undefined)).toBe('3')
    expect(numberWithTitle(3, '   ')).toBe('3')
  })

  it('shows the title alone when the number is unknown', () => {
    expect(numberWithTitle(null, 'BGB AT')).toBe('BGB AT')
    expect(numberWithTitle(undefined, null)).toBe('')
  })
})

describe('cleanTaskTitle', () => {
  it('folds the title onto one trimmed line', () => {
    expect(cleanTaskTitle('  BGB\n  AT ')).toBe('BGB AT')
  })

  it('is null for a blank or missing title', () => {
    expect(cleanTaskTitle('')).toBeNull()
    expect(cleanTaskTitle(' \t ')).toBeNull()
    expect(cleanTaskTitle(null)).toBeNull()
    expect(cleanTaskTitle(undefined)).toBeNull()
  })
})
