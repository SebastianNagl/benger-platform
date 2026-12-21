/**
 * The structured exam form's state, its parts and the task data mapping,
 * with a host's extra parts taking part.
 */
import {
  EMPTY_EXAM_FORM,
  examFormToTaskData,
  isExamFormValid,
  mergeExamFormIntoTaskData,
  partHasContent,
  taskDataToExamForm,
} from '../examForm'
import {
  EXAM_TEXT_PARTS,
  examPartDefs,
  findPartDef,
  isTextPartKey,
  type ExamExtraPart,
} from '../examParts'

/** A host part stored in the task data (like exam facts). */
const level: ExamExtraPart<string> = {
  def: {
    key: 'level',
    editor: 'custom',
    required: false,
    labelKey: 'l',
    placeholderKey: 'p',
    descriptionKey: 'd',
    color: 'zinc',
    order: 90,
  },
  hasContent: (v) => Boolean(v?.trim()),
  renderEditor: () => null,
  toTaskData: (v) => (v?.trim() ? { exam_level: v.trim() } : {}),
  fromTaskData: (data) =>
    typeof data.exam_level === 'string' ? data.exam_level : undefined,
  taskDataKeys: ['exam_level'],
}

/** A host part kept outside the task data (like a grading sheet). */
const sheet: ExamExtraPart<{ steps: number }> = {
  def: { ...level.def, key: 'sheet', order: 40 },
  hasContent: (v) => (v?.steps ?? 0) > 0,
  renderEditor: () => null,
}

const form = (over: Partial<typeof EMPTY_EXAM_FORM> = {}) => ({
  ...EMPTY_EXAM_FORM,
  ...over,
})

describe('exam parts', () => {
  it('orders the text parts and the extra ones in one sequence', () => {
    expect(examPartDefs([level, sheet]).map((d) => d.key)).toEqual([
      'angabe',
      'musterloesung',
      'gliederung',
      'sheet',
      'bearbeitervermerk',
      'zusatzmaterial',
      'korrekturhinweise',
      'level',
    ])
    expect(findPartDef('sheet', [sheet])?.order).toBe(40)
    expect(findPartDef('unknown')).toBeUndefined()
    expect(isTextPartKey('angabe')).toBe(true)
    expect(isTextPartKey('sheet')).toBe(false)
  })

  it('requires the case text and the reference solution only', () => {
    expect(EXAM_TEXT_PARTS.filter((p) => p.required).map((p) => p.key)).toEqual(
      ['angabe', 'musterloesung'],
    )
  })
})

describe('isExamFormValid', () => {
  const texts = { angabe: 'Fall', musterloesung: 'Lösung' }
  it('needs a title and both required texts', () => {
    expect(isExamFormValid(form({ title: 'K', texts }))).toBe(true)
    expect(isExamFormValid(form({ texts }))).toBe(false)
    expect(isExamFormValid(form({ texts }), { requireTitle: false })).toBe(true)
    expect(
      isExamFormValid(form({ title: 'K', texts: { angabe: 'Fall' } })),
    ).toBe(false)
    expect(
      isExamFormValid(
        form({ title: 'K', texts: { ...texts, musterloesung: '  ' } }),
      ),
    ).toBe(false)
  })
})

describe('partHasContent', () => {
  it('reads text parts and asks extra parts', () => {
    const state = form({
      texts: { gliederung: ' A. ' },
      parts: { sheet: { steps: 2 }, level: ' ' },
    })
    expect(partHasContent(state, 'gliederung')).toBe(true)
    expect(partHasContent(state, 'bearbeitervermerk')).toBe(false)
    expect(partHasContent(state, 'sheet', [sheet])).toBe(true)
    expect(partHasContent(state, 'level', [level])).toBe(false)
    expect(partHasContent(state, 'sheet')).toBe(false)
  })
})

describe('task data', () => {
  const state = form({
    texts: { angabe: 'Fall', musterloesung: '', gliederung: ' ' },
    parts: { level: 'Examen', sheet: { steps: 3 } },
  })

  it('writes required parts always, blank optional ones never, extra parts their keys', () => {
    expect(examFormToTaskData(state, [level, sheet])).toEqual({
      sachverhalt: 'Fall',
      musterloesung: '',
      exam_level: 'Examen',
    })
  })

  it('merging keeps other keys and drops cleared exam keys', () => {
    const merged = mergeExamFormIntoTaskData(
      {
        id: 7,
        muster_gliederung: 'old',
        exam_level: 'old',
        korrekturhinweise: 'old',
      },
      form({ texts: { angabe: 'Fall', musterloesung: 'L' } }),
      [level],
    )
    expect(merged).toEqual({ id: 7, sachverhalt: 'Fall', musterloesung: 'L' })
  })

  it('reads a task back, enabling the optional parts that hold content', () => {
    const back = taskDataToExamForm(
      {
        sachverhalt: 'Fall',
        musterloesung: 'L',
        zusatzmaterial: 'Anlage',
        exam_level: 'Examen',
        other: 1,
      },
      { title: 'K', parts: { sheet: { steps: 1 } } },
      [level, sheet],
    )
    expect(back).toEqual({
      title: 'K',
      texts: { angabe: 'Fall', musterloesung: 'L', zusatzmaterial: 'Anlage' },
      parts: { sheet: { steps: 1 }, level: 'Examen' },
      enabledOptional: ['zusatzmaterial', 'level', 'sheet'],
    })
    expect(taskDataToExamForm(null)).toEqual(EMPTY_EXAM_FORM)
  })
})
