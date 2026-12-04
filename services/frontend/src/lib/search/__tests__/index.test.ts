import type { HowToGuide } from '@/lib/howto'
import { registerTranslations } from '@/lib/i18n/catalog'

import {
  buildGuideIndex,
  buildPageIndex,
  buildSearchIndex,
  expandQuery,
  rankSearchResults,
} from '../index'

const t = (key: string, _vars?: Record<string, unknown>) => key

// The guide's copy comes from the catalog, registered here under a test id.
const guide: HowToGuide = { id: 'search-test-api-keys', category: 'generation' }

registerTranslations('search-index-test', {
  de: {
    howToGuides: {
      'search-test-api-keys': {
        title: 'Wie hinterlege ich einen API-Schlüssel?',
        summary: 'Unter **Einstellungen** → `Modelle`.',
        keywords: ['OpenAI', 'Mistral'],
      },
    },
  },
  en: {
    howToGuides: {
      'search-test-api-keys': {
        title: 'How do I add an API key?',
        summary: 'Under **Settings** → `Models`.',
        keywords: ['provider'],
      },
    },
  },
  fr: {},
})

describe('buildPageIndex', () => {
  it('shows core pages and hides role-gated pages for a plain user', () => {
    const urls = buildPageIndex({
      t,
      locale: 'de',
      user: {},
      organizations: [],
    }).map((p) => p.url)
    expect(urls).toContain('/dashboard')
    expect(urls).toContain('/runs')
    expect(urls).toContain('/settings/models')
    // Core pages are not feature flags: always listed.
    for (const core of [
      '/reports',
      '/leaderboards',
      '/data',
      '/generations',
      '/evaluations',
      '/how-to',
    ]) {
      expect(urls).toContain(core)
    }
    expect(urls).not.toContain('/organizations')
    expect(urls).not.toContain('/users-organizations?tab=users')
  })

  it('shows /organizations to org admins and admin pages to superadmins', () => {
    const orgAdmin = buildPageIndex({
      t,
      locale: 'de',
      user: {},
      organizations: [{ role: 'ORG_ADMIN' }],
    }).map((p) => p.url)
    expect(orgAdmin).toContain('/organizations')
    expect(orgAdmin).not.toContain('/users-organizations?tab=users')
    const superadmin = buildPageIndex({
      t,
      locale: 'de',
      user: { is_superadmin: true },
      organizations: [],
    }).map((p) => p.url)
    expect(superadmin).toEqual(
      expect.arrayContaining([
        '/organizations',
        // The user list itself, not its legacy address (two redirects).
        '/users-organizations?tab=users',
        '/admin/lti',
        '/projects/deleted',
        '/reports',
      ]),
    )
    expect(superadmin).not.toContain('/admin/users')
    // The flags admin lives in the extended edition and is not searchable.
    expect(superadmin).not.toContain('/admin/feature-flags')
  })

  it('lists the access-key overview only when the public API is on', () => {
    const urls = (publicApi?: boolean) =>
      buildPageIndex({
        t,
        locale: 'de',
        user: { is_superadmin: true },
        organizations: [],
        publicApi,
      }).map((p) => p.url)
    expect(urls(true)).toContain('/admin/access-keys')
    expect(urls(false)).not.toContain('/admin/access-keys')
    expect(urls(undefined)).not.toContain('/admin/access-keys')
    // Still superadmin-only.
    expect(
      buildPageIndex({
        t,
        locale: 'de',
        user: {},
        organizations: [{ role: 'ORG_ADMIN' }],
        publicApi: true,
      }).map((p) => p.url),
    ).not.toContain('/admin/access-keys')
  })

  it('lists the leaderboards unless their flag is off', () => {
    const urls = (leaderboards?: boolean) =>
      buildPageIndex({
        t,
        locale: 'de',
        user: {},
        organizations: [],
        leaderboards,
      }).map((p) => p.url)
    expect(urls(undefined)).toContain('/leaderboards')
    expect(urls(true)).toContain('/leaderboards')
    expect(urls(false)).not.toContain('/leaderboards')
  })

  it('omits signed-in-only pages for anonymous visitors', () => {
    const urls = buildPageIndex({
      t,
      locale: 'de',
      user: null,
      organizations: null,
    }).map((p) => p.url)
    expect(urls).not.toContain('/runs')
    expect(urls).toContain('/')
  })
})

describe('buildGuideIndex / buildSearchIndex', () => {
  it('turns guides into deep links with the localized title and summary', () => {
    const [entry] = buildGuideIndex({
      t,
      locale: 'en',
      user: {},
      organizations: [],
      guides: [guide],
    })
    expect(entry.url).toBe('/how-to#search-test-api-keys')
    expect(entry.title).toBe('How do I add an API key?')
    expect(entry.description).toBe('Under Settings → Models.')
    expect(entry.category).toBe('search.categories.howto')
  })

  it('hides guides that require the public API unless it is on', () => {
    const gated: HowToGuide = {
      ...guide,
      id: 'search-test-gated',
      requires: 'publicApi',
    }
    const urls = (publicApi?: boolean) =>
      buildGuideIndex({
        t,
        locale: 'en',
        user: {},
        organizations: [],
        guides: [guide, gated],
        publicApi,
      }).map((e) => e.url)
    expect(urls(false)).toEqual(['/how-to#search-test-api-keys'])
    expect(urls(undefined)).toEqual(['/how-to#search-test-api-keys'])
    expect(urls(true)).toEqual([
      '/how-to#search-test-api-keys',
      '/how-to#search-test-gated',
    ])
  })

  it('hides the registered api-zugaenge guide while the public API is off', () => {
    const urls = (publicApi: boolean) =>
      buildGuideIndex({
        t,
        locale: 'de',
        user: {},
        organizations: [],
        publicApi,
      }).map((e) => e.url)
    expect(urls(false)).not.toContain('/how-to#api-zugaenge')
    expect(urls(true)).toContain('/how-to#api-zugaenge')
  })

  it('hides the leaderboards guide only when their flag is off', () => {
    const urls = (leaderboards?: boolean) =>
      buildGuideIndex({
        t,
        locale: 'de',
        user: {},
        organizations: [],
        leaderboards,
      }).map((e) => e.url)
    expect(urls(undefined)).toContain('/how-to#leaderboards')
    expect(urls(true)).toContain('/how-to#leaderboards')
    expect(urls(false)).not.toContain('/how-to#leaderboards')
    expect(urls(false)).toContain('/how-to#reports-learning-stats')
  })

  it('keeps the reports guide free of leaderboard search terms', () => {
    const entries = buildGuideIndex({
      t,
      locale: 'de',
      user: {},
      organizations: [],
      leaderboards: false,
    })
    const reports = (query: string) =>
      rankSearchResults(entries, query, 50).map((r) => r.url)
    expect(reports('berichte')).toContain('/how-to#reports-learning-stats')
    expect(reports('bestenliste')).not.toContain(
      '/how-to#reports-learning-stats',
    )
    expect(reports('bestenliste')).not.toContain('/how-to#leaderboards')
  })

  it('combines pages and guides', () => {
    const all = buildSearchIndex({
      t,
      locale: 'de',
      user: {},
      organizations: [],
      guides: [guide],
    })
    expect(all.some((e) => e.url === '/how-to#search-test-api-keys')).toBe(true)
    expect(all.some((e) => e.url === '/dashboard')).toBe(true)
  })
})

describe('ranking', () => {
  const entries = buildSearchIndex({
    t,
    locale: 'de',
    user: {},
    organizations: [],
    guides: [guide],
  })

  it('finds a guide via a keyword that is not in its title', () => {
    const results = rankSearchResults(entries, 'mistral')
    expect(results[0]?.url).toBe('/how-to#search-test-api-keys')
  })

  it('finds pages through the static keyword list (German synonym for an English title key)', () => {
    // Titles are raw keys in this test; the keyword list still matches.
    const results = rankSearchResults(entries, 'bestenliste')
    expect(results.map((r) => r.url)).toContain('/leaderboards')
    expect(
      rankSearchResults(entries, 'lernstatistik').map((r) => r.url),
    ).toContain('/learning-stats')
  })

  it('expands queries across languages', () => {
    expect(expandQuery('gruppen')).toEqual(
      expect.arrayContaining(['gruppen', 'groups']),
    )
    expect(expandQuery('api key')).toEqual(
      expect.arrayContaining(['api schlüssel']),
    )
  })

  it('caps the result list and strips internal fields', () => {
    const results = rankSearchResults(entries, 'e', 3)
    expect(results.length).toBeLessThanOrEqual(3)
    results.forEach((r) => expect(r).not.toHaveProperty('keywords'))
  })

  it('returns nothing for an empty query', () => {
    expect(rankSearchResults(entries, '   ')).toEqual([])
  })
})
