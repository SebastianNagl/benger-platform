/**
 * The institutions carousel reads its list from the locale files; every
 * locale must list the same institutions, and every logo must exist in
 * public/. Besides the universities it shows the Daimler und Benz Stiftung,
 * which supports the project.
 */
import fs from 'fs'
import path from 'path'

type Institution = { name: string; logo?: string }

const locales = ['de', 'en', 'fr'] as const

function institutions(locale: string): Institution[] {
  const file = path.join(__dirname, `../../../locales/${locale}/common.json`)
  return JSON.parse(fs.readFileSync(file, 'utf8')).landing.people.institutions
}

describe('landing institutions data', () => {
  it.each(locales)('%s lists institutions with a name each', (locale) => {
    const list = institutions(locale)
    expect(list.length).toBeGreaterThan(0)
    list.forEach((item) => expect(item.name).toBeTruthy())
  })

  it('every locale has the same institutions in the same order and logos', () => {
    const logos = (locale: string) =>
      institutions(locale).map((item) => item.logo ?? null)
    expect(logos('en')).toEqual(logos('de'))
    expect(logos('fr')).toEqual(logos('de'))
  })

  it.each(locales)(
    '%s shows the Daimler und Benz Stiftung with its logo',
    (locale) => {
      expect(
        institutions(locale).filter(
          (item) => item.logo === '/institutions/daimler-benz-stiftung.svg',
        ),
      ).toHaveLength(1)
    },
  )

  it.each(locales)('%s logo files exist in public/', (locale) => {
    institutions(locale)
      .filter((item) => item.logo)
      .forEach((item) => {
        const file = path.join(__dirname, '../../../../public', item.logo!)
        expect(fs.existsSync(file)).toBe(true)
      })
  })
})
