import { sheetName, sheetNames, type SheetRef } from '../gradingSheets'

const t = (key: string, params?: Record<string, string | number>) =>
  params ? `${key}:${JSON.stringify(params)}` : key

const ref = (over: Partial<SheetRef>): SheetRef => ({
  key: 'custom-luna',
  generator_model_id: 'custom-luna',
  label: 'GPT-6 Luna',
  n: 3,
  ...over,
})

describe('sheetName', () => {
  it('names a sheet by its generator', () => {
    expect(sheetName(ref({}), t)).toBe('GPT-6 Luna')
  })

  it('falls back to the generator id when it has no catalog name', () => {
    expect(sheetName(ref({ label: null }), t)).toBe('custom-luna')
  })

  it('names a sheet a person wrote by its source', () => {
    expect(
      sheetName(
        ref({
          key: 'source:human',
          generator_model_id: null,
          label: null,
          source: 'human',
        }),
        t,
      ),
    ).toBe('gradingSheet.sourceHuman')
    expect(
      sheetName(
        ref({
          key: 'source:other',
          generator_model_id: null,
          label: null,
          source: 'other',
        }),
        t,
      ),
    ).toBe('gradingSheet.sourceUnknown')
  })

  it('never shows the id of a private generator, only a short tag', () => {
    expect(
      sheetName(
        ref({
          key: 'private:ab12cd34',
          generator_model_id: null,
          label: null,
        }),
        t,
      ),
    ).toBe('gradingSheet.private (ab12)')
  })
})

describe('sheetNames', () => {
  it('joins the sheets of a group', () => {
    expect(
      sheetNames([ref({}), ref({ key: 'custom-qwen', label: 'Qwen 4' })], t),
    ).toBe('GPT-6 Luna, Qwen 4')
  })

  it('is empty without sheets', () => {
    expect(sheetNames(undefined, t)).toBe('')
    expect(sheetNames([], t)).toBe('')
  })
})
