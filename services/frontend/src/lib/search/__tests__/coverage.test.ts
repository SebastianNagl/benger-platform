/**
 * The nav-bar search covers all static content in every language: every
 * static app route is either searchable or listed with the reason it is
 * not, every section of the content pages and every how-to guide and
 * category has an entry with real copy in de, en and fr, and each entry is
 * found by its own title. A page, section or guide added without its search
 * entry or its copy in one language fails here.
 */

import fs from 'fs'
import path from 'path'

import { ARCHITECTURE_SECTIONS } from '@/data/architecture'
import { LEGAL_DOCUMENTS } from '@/data/legal'
import { PUBLICATIONS_SECTION_IDS } from '@/data/publicationsNetwork'
import { HOWTO_CATEGORIES, getHowToGuides, guideText } from '@/lib/howto'
import { lookup } from '@/lib/i18n/catalog'
import { LOCALES } from '@/lib/i18n/locales'

import {
  STATIC_PAGES,
  UNINDEXED_ROUTES,
  buildSearchIndex,
  rankSearchResults,
  type SearchIndexContext,
} from '../index'

const APP_DIR = path.join(__dirname, '..', '..', '..', 'app')

/** Routes of src/app without a dynamic segment ([id], [token], ...). */
function staticAppRoutes(dir = APP_DIR, route = ''): string[] {
  const routes: string[] = []
  const entries = fs.readdirSync(dir, { withFileTypes: true })
  if (entries.some((e) => e.isFile() && e.name === 'page.tsx')) {
    routes.push(route || '/')
  }
  for (const entry of entries) {
    if (!entry.isDirectory()) continue
    const name = entry.name
    if (name === '__tests__' || name === 'api') continue
    if (name.startsWith('[')) continue // dynamic: user data or one-time links
    if (name.startsWith('_') || name.startsWith('@')) continue // private, slots
    const segment = name.startsWith('(') ? '' : `/${name}` // route groups
    routes.push(...staticAppRoutes(path.join(dir, name), route + segment))
  }
  return routes
}

const routeOf = (url: string) => url.split(/[?#]/)[0]

/** A superadmin with every feature on sees every entry there is. */
const EVERYTHING: Omit<SearchIndexContext, 'locale'> = {
  user: { is_superadmin: true },
  organizations: [],
  publicApi: true,
  leaderboards: true,
  bugReports: true,
  variantExperiments: true,
}

describe('every static route is searchable or excluded on purpose', () => {
  const routes = staticAppRoutes()
  const indexed = new Set(STATIC_PAGES.map((p) => routeOf(p.url)))

  it('finds the app routes', () => {
    expect(routes).toEqual(expect.arrayContaining(['/', '/how-to']))
    expect(routes.length).toBeGreaterThan(40)
  })

  it('lists each static route in STATIC_PAGES or UNINDEXED_ROUTES', () => {
    const missing = routes.filter(
      (r) => !indexed.has(r) && !(r in UNINDEXED_ROUTES),
    )
    expect(missing).toEqual([])
  })

  it('does not list a route in both', () => {
    expect([...indexed].filter((r) => r in UNINDEXED_ROUTES)).toEqual([])
  })

  it('gives every excluded route a reason', () => {
    for (const [route, reason] of Object.entries(UNINDEXED_ROUTES)) {
      expect({ route, reason: reason.length > 10 }).toEqual({
        route,
        reason: true,
      })
    }
  })

  it('points every entry at a real route (no dead links)', () => {
    const known = new Set(routes)
    const dead = [
      ...STATIC_PAGES.map((p) => routeOf(p.url)),
      ...Object.keys(UNINDEXED_ROUTES),
    ].filter((r) => !known.has(r))
    expect(dead).toEqual([])
  })

  it('lists every page once', () => {
    const urls = STATIC_PAGES.map((p) => p.url)
    expect(new Set(urls).size).toBe(urls.length)
    const keys = STATIC_PAGES.map((p) => p.key)
    expect(new Set(keys).size).toBe(keys.length)
  })
})

describe.each(LOCALES)('search entries in %s', (locale) => {
  const index = buildSearchIndex({ locale, ...EVERYTHING })
  const byUrl = new Map(index.map((entry) => [entry.url, entry]))

  /** The entry for a URL, with its title and description resolved. */
  const entryFor = (url: string) => {
    const entry = byUrl.get(url)
    return {
      url,
      exists: Boolean(entry),
      title: Boolean(entry?.title),
      description: Boolean(entry?.description),
    }
  }
  const complete = (url: string) => ({
    url,
    exists: true,
    title: true,
    description: true,
  })

  it('has every static page with title, description and keywords', () => {
    for (const page of STATIC_PAGES) {
      expect(entryFor(page.url)).toEqual(complete(page.url))
      const keywords = lookup(locale, `search.pages.${page.key}.keywords`)
      expect({ page: page.key, keywords: Array.isArray(keywords) }).toEqual({
        page: page.key,
        keywords: true,
      })
    }
  })

  it('has every architecture, publications and legal section', () => {
    const urls = [
      ...ARCHITECTURE_SECTIONS.map((s) => `/architecture#${s.id}`),
      ...PUBLICATIONS_SECTION_IDS.map((id) => `/publications#${id}`),
      ...LEGAL_DOCUMENTS.flatMap((doc) =>
        doc.sections.flatMap((section) => [
          `${doc.url}#${section.id}`,
          ...section.blocks.flatMap((b) =>
            b.id ? [`${doc.url}#${b.id}`] : [],
          ),
        ]),
      ),
    ]
    expect(urls.length).toBeGreaterThan(30)
    for (const url of urls) expect(entryFor(url)).toEqual(complete(url))
  })

  it('has every how-to guide and category in this language', () => {
    const guides = getHowToGuides()
    expect(guides.length).toBeGreaterThan(40)
    for (const guide of guides) {
      const url = `/how-to#${guide.id}`
      expect(entryFor(url)).toEqual(complete(url))
      // The guide's own copy in this language, not a fallback or a raw key.
      const own = lookup(locale, `howToGuides.${guide.id}.title`)
      expect({ url, own: typeof own === 'string' && own !== '' }).toEqual({
        url,
        own: true,
      })
      expect(byUrl.get(url)?.title).toBe(guideText(guide, locale).title)
    }
    for (const { id } of HOWTO_CATEGORIES) {
      if (!guides.some((g) => g.category === id)) continue
      const url = `/how-to#howto-${id}`
      expect(entryFor(url)).toEqual(complete(url))
    }
  })

  it('finds every entry by its own title', () => {
    const missed = index
      .filter(
        (entry) =>
          !rankSearchResults(index, entry.title, 8).some(
            (r) => r.url === entry.url,
          ),
      )
      .map((entry) => `${entry.url} (${entry.title})`)
    expect(missed).toEqual([])
  })
})
