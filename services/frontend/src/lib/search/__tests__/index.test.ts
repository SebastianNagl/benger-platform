import type { HowToGuide } from '@/lib/howto'
import { registerTranslations } from '@/lib/i18n/catalog'

import {
  buildGuideIndex,
  buildPageIndex,
  buildSearchIndex,
  buildSectionIndex,
  expandQuery,
  rankSearchResults,
} from '../index'

// The guide's copy comes from the catalog, registered here under a test id.
const guide: HowToGuide = { id: 'search-test-api-keys', category: 'generation' }

registerTranslations('search-index-test', {
  de: {
    howToGuides: {
      'search-test-api-keys': {
        title: 'Wie hinterlege ich einen API-Schlüssel?',
        summary: 'Unter **Einstellungen** → `Modelle`.',
        keywords: ['OpenAI', 'Quokkamodell'],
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
      locale: 'de',
      user: {},
      organizations: [{ role: 'ORG_ADMIN' }],
    }).map((p) => p.url)
    expect(orgAdmin).toContain('/organizations')
    expect(orgAdmin).not.toContain('/users-organizations?tab=users')
    const superadmin = buildPageIndex({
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
    // The flag console is platform code (superadmins only).
    expect(superadmin).toContain('/admin/feature-flags')
    expect(orgAdmin).not.toContain('/admin/feature-flags')
  })

  it('lists the problem reports only when their flag is on', () => {
    const urls = (bugReports?: boolean) =>
      buildPageIndex({
        locale: 'de',
        user: { is_superadmin: true },
        organizations: [],
        bugReports,
      }).map((p) => p.url)
    expect(urls(true)).toContain('/admin/bug-reports')
    expect(urls(false)).not.toContain('/admin/bug-reports')
    expect(urls(undefined)).not.toContain('/admin/bug-reports')
  })

  it('lists the legal pages for everyone', () => {
    const urls = buildPageIndex({
      locale: 'fr',
      user: {},
      organizations: [],
    }).map((p) => p.url)
    expect(urls).toEqual(
      expect.arrayContaining(['/about/imprint', '/about/data-protection']),
    )
  })

  it('takes a page title from the page heading when it has one', () => {
    const changelog = (locale: string) =>
      buildPageIndex({ locale, user: {}, organizations: [] }).find(
        (p) => p.url === '/changelog',
      )?.title
    // The same words as the page itself shows in its heading.
    expect(changelog('fr')).toBe('Journal des modifications')
    expect(changelog('en')).toBe('Changelog')
  })

  it('lists the access-key overview only when the public API is on', () => {
    const urls = (publicApi?: boolean) =>
      buildPageIndex({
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
      locale: 'de',
      user: null,
      organizations: null,
    }).map((p) => p.url)
    expect(urls).not.toContain('/runs')
    expect(urls).toContain('/dashboard')
    // The landing page sends signed-in users to the dashboard: not listed.
    expect(urls).not.toContain('/')
  })
})

describe('buildGuideIndex / buildSearchIndex', () => {
  it('turns guides into deep links with the localized title and summary', () => {
    const [entry] = buildGuideIndex({
      locale: 'en',
      user: {},
      organizations: [],
      guides: [guide],
    })
    expect(entry.url).toBe('/how-to#search-test-api-keys')
    expect(entry.title).toBe('How do I add an API key?')
    expect(entry.description).toBe('Under Settings → Models.')
    expect(entry.category).toBe('Guide')
  })

  it('hides guides that require the public API unless it is on', () => {
    const gated: HowToGuide = {
      ...guide,
      id: 'search-test-gated',
      requires: 'publicApi',
    }
    const urls = (publicApi?: boolean) =>
      buildGuideIndex({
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
        locale: 'de',
        user: {},
        organizations: [],
        publicApi,
      }).map((e) => e.url)
    expect(urls(false)).not.toContain('/how-to#api-zugaenge')
    expect(urls(true)).toContain('/how-to#api-zugaenge')
  })

  it('hides the problem-report and analyses guides until their flags are on', () => {
    const urls = (on?: boolean) =>
      buildGuideIndex({
        locale: 'fr',
        user: {},
        organizations: [],
        bugReports: on,
        variantExperiments: on,
      }).map((e) => e.url)
    for (const gated of ['/how-to#report-a-problem', '/how-to#analyses']) {
      expect(urls(undefined)).not.toContain(gated)
      expect(urls(false)).not.toContain(gated)
      expect(urls(true)).toContain(gated)
    }
    // Ungated new guides are always there.
    expect(urls(undefined)).toEqual(
      expect.arrayContaining([
        '/how-to#grading-release',
        '/how-to#questionnaires',
        '/how-to#notification-settings',
      ]),
    )
  })

  it('hides the leaderboards guide only when their flag is off', () => {
    const urls = (leaderboards?: boolean) =>
      buildGuideIndex({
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
      locale: 'de',
      user: {},
      organizations: [],
      guides: [guide],
    })
    expect(all.some((e) => e.url === '/how-to#search-test-api-keys')).toBe(true)
    expect(all.some((e) => e.url === '/dashboard')).toBe(true)
  })
})

describe('buildSectionIndex', () => {
  const sections = (locale: string) =>
    buildSectionIndex({ locale, user: {}, organizations: [] })

  it('deep-links the sections of the content pages in the user language', () => {
    const fr = new Map(sections('fr').map((e) => [e.url, e]))
    expect(fr.get('/architecture#storage')?.title).toBe('Stockage des données')
    expect(fr.get('/architecture#storage')?.pageTitle).toBe('Architecture')
    expect(fr.get('/publications#related')).toBeDefined()
    expect(fr.get('/about/data-protection#cookies')?.title).toBe(
      'Cookies et technologies similaires',
    )
    expect(fr.get('/about/imprint#provider')?.title).toBe('Éditeur')
    expect(fr.get('/how-to#howto-integrations')?.pageTitle).toBe(
      'Guides pratiques',
    )
  })

  it('shows a plain one-line summary without markup', () => {
    for (const entry of sections('de')) {
      expect(entry.description).not.toMatch(/\*\*|`|\n/)
    }
  })

  it('finds a section by a term from its text or its entries', () => {
    const index = buildSearchIndex({
      locale: 'en',
      user: {},
      organizations: [],
    })
    const top = (query: string) =>
      rankSearchResults(index, query, 3).map((r) => r.url)
    expect(top('celery')).toContain('/architecture#workers')
    expect(top('lexam')).toContain('/publications#related')
    expect(top('dsgvo')).toEqual(
      expect.arrayContaining([
        expect.stringMatching(/^\/about\/data-protection/),
      ]),
    )
  })

  it('finds a section by its title in another language', () => {
    const index = buildSearchIndex({
      locale: 'en',
      user: {},
      organizations: [],
    })
    expect(
      rankSearchResults(index, 'Datenhaltung', 3).map((r) => r.url),
    ).toContain('/architecture#storage')
  })
})

describe('ranking', () => {
  const entries = buildSearchIndex({
    locale: 'de',
    user: {},
    organizations: [],
    guides: [guide],
  })

  it('finds a guide via a keyword that is not in its title', () => {
    const results = rankSearchResults(entries, 'quokkamodell')
    expect(results[0]?.url).toBe('/how-to#search-test-api-keys')
  })

  it('finds pages through their keywords in any language', () => {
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
