/**
 * Fallback paths of the column helpers: a date that cannot be formatted shows
 * as plain text, an unknown value type is treated as text, and saving the
 * column configuration survives unavailable storage.
 */

import { formatCellValue } from '../dataColumnHelpers'
import {
  detectValueType,
  formatNestedCellValue,
  loadColumnConfig,
  saveColumnConfig,
} from '../nestedDataColumnHelpers'

describe('column helper fallbacks', () => {
  afterEach(() => {
    jest.restoreAllMocks()
    window.localStorage.clear()
  })

  describe('date values that cannot be formatted', () => {
    beforeEach(() => {
      jest
        .spyOn(Date.prototype, 'toLocaleDateString')
        .mockImplementation(() => {
          throw new RangeError('bad locale')
        })
    })

    it('formatCellValue falls back to the text rendering', () => {
      const result = formatCellValue('2026-01-02', 'date', 50)
      expect(result).toEqual({
        display: '2026-01-02',
        full: '2026-01-02',
        truncated: false,
      })
    })

    it('formatNestedCellValue falls back to the text rendering', () => {
      const result = formatNestedCellValue('2026-01-02', 'date', 50)
      expect(result).toEqual({
        display: '2026-01-02',
        full: '2026-01-02',
        truncated: false,
      })
    })
  })

  describe('detectValueType', () => {
    it('treats values that are not text, number, boolean, array or object as text', () => {
      expect(detectValueType(undefined)).toBe('text')
      expect(detectValueType(() => 1)).toBe('text')
    })
  })

  describe('saveColumnConfig', () => {
    it('logs and does not throw when storage rejects the write', () => {
      const errorSpy = jest.spyOn(console, 'error').mockImplementation()
      jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('quota exceeded')
      })

      expect(() => saveColumnConfig('p1', ['a', 'b'])).not.toThrow()
      expect(errorSpy).toHaveBeenCalledWith(
        'Failed to save column config:',
        expect.any(Error),
      )
    })

    it('keeps other projects when saving one', () => {
      saveColumnConfig('p1', ['a'])
      saveColumnConfig('p2', ['b', 'c'])
      expect(loadColumnConfig('p1')).toEqual(['a'])
      expect(loadColumnConfig('p2')).toEqual(['b', 'c'])
    })
  })
})
