import { SCORE_BAND_TEXT, scoreBand } from '../scoreBand'

describe('scoreBand', () => {
  it.each([
    [1, 'good'],
    [0.7, 'good'],
    [0.69, 'fair'],
    [0.5, 'fair'],
    [0.49, 'poor'],
    [0, 'poor'],
  ])('puts %p in the %s band', (score, band) => {
    expect(scoreBand(score)).toBe(band)
  })

  it('inverts the score for lower-is-better metrics', () => {
    expect(scoreBand(0.1, false)).toBe('good')
    expect(scoreBand(0.5, false)).toBe('fair')
    expect(scoreBand(0.9, false)).toBe('poor')
  })

  it('never colours the poor band as a success', () => {
    expect(SCORE_BAND_TEXT.poor).not.toMatch(/emerald/)
    expect(SCORE_BAND_TEXT.good).toMatch(/emerald/)
  })
})
