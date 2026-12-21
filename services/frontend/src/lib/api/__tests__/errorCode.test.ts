/**
 * The one reader of coded API errors (`lib/api/errorCode.ts`): the code of
 * a thrown client error or a plain body, the params as catalog variables,
 * and the reader's own text for a code whose text is registered.
 */
import {
  _resetApiErrorCodes,
  apiErrorCode,
  apiErrorText,
  apiErrorVars,
  isApiErrorCode,
  registerApiErrorCodes,
  registeredApiErrorCodes,
} from '@/lib/api/errorCode'

afterEach(() => _resetApiErrorCodes())

/** A translator over a small catalog, filling `{name}` variables. */
const catalog: Record<string, string> = {
  'apiErrors.passage_short':
    'Select a longer passage (at least {min} letters).',
  'fallback.key': 'Something went wrong.',
}
const t = (key: string, vars?: Record<string, string | number>) =>
  (catalog[key] ?? key).replace(/\{(\w+)\}/g, (_, name) =>
    String(vars?.[name] ?? `{${name}}`),
  )

const thrown = (detail: unknown, status = 422) => ({
  message: 'Request failed',
  response: { status, data: { detail } },
})

describe('apiErrorCode', () => {
  it('reads the code of a thrown client error and of a plain body', () => {
    expect(apiErrorCode(thrown({ code: 'request_failed' }))).toBe(
      'request_failed',
    )
    expect(apiErrorCode({ detail: { code: 'feature_disabled' } })).toBe(
      'feature_disabled',
    )
  })

  it('is null for anything without a code', () => {
    expect(apiErrorCode(thrown('Access denied'))).toBeNull()
    expect(apiErrorCode(thrown([{ loc: ['body'], msg: 'x' }]))).toBeNull()
    expect(apiErrorCode(thrown({ message: 'no code' }))).toBeNull()
    expect(apiErrorCode(thrown({ code: 3 }))).toBeNull()
    expect(apiErrorCode(thrown({ code: '' }))).toBeNull()
    expect(apiErrorCode(new Error('offline'))).toBeNull()
    expect(apiErrorCode(null)).toBeNull()
    expect(apiErrorCode(undefined)).toBeNull()
  })
})

describe('apiErrorVars', () => {
  it('passes the params on in the reader number format', () => {
    const error = thrown({
      code: 'points_off_step',
      message: 'x',
      criterion: 'fond',
      step: 0.25,
      criteria: ['s1', 's2', 4.5, { nested: true }],
      ignored: { nested: true },
    })
    expect(apiErrorVars(error, 'de')).toEqual({
      criterion: 'fond',
      step: '0,25',
      criteria: 's1, s2, 4,5',
    })
    expect(apiErrorVars(error, 'en').step).toBe('0.25')
  })

  it('is empty without a coded detail', () => {
    expect(apiErrorVars(thrown('plain'))).toEqual({})
    expect(apiErrorVars(thrown(['a']))).toEqual({})
    expect(apiErrorVars(new Error('x'))).toEqual({})
  })
})

describe('apiErrorText', () => {
  const error = thrown({
    code: 'passage_short',
    message: "note 'n1': select a longer passage",
    min: 1200,
  })

  it('shows the catalog text of a registered code, filled with its params', () => {
    registerApiErrorCodes(['passage_short'])
    expect(apiErrorText(t, error, 'fallback.key', 'en')).toBe(
      'Select a longer passage (at least 1,200 letters).',
    )
  })

  it('falls back to the caller key for an unregistered code or no code', () => {
    expect(apiErrorText(t, error, 'fallback.key')).toBe('Something went wrong.')
    registerApiErrorCodes(['passage_short'])
    expect(
      apiErrorText(t, thrown({ code: 'something_new' }), 'fallback.key'),
    ).toBe('Something went wrong.')
    expect(apiErrorText(t, new Error('offline'), 'fallback.key')).toBe(
      'Something went wrong.',
    )
  })
})

describe('registerApiErrorCodes', () => {
  it('knows the registered codes only, each once', () => {
    expect(isApiErrorCode('passage_short')).toBe(false)
    registerApiErrorCodes(['passage_short', 'b_code', '', 'passage_short'])
    registerApiErrorCodes(new Set(['a_code']))
    expect(isApiErrorCode('passage_short')).toBe(true)
    expect(isApiErrorCode('unknown')).toBe(false)
    expect(isApiErrorCode(null)).toBe(false)
    expect(registeredApiErrorCodes()).toEqual([
      'a_code',
      'b_code',
      'passage_short',
    ])
  })
})
