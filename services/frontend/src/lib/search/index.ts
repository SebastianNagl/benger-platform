/**
 * Nav-bar search index: every static page a user can reach, the sections of
 * the content pages, the how-to categories and every how-to guide, in the
 * user's language, plus the ranking that turns a free-text query into
 * results.
 *
 * Kept outside the Search component so the index can be unit-tested without
 * the autocomplete plumbing. The pages are listed in ./staticPages.ts (a test
 * fails for an app route in neither of its lists), their sections come from
 * the data the pages render (./sections.ts), and all copy comes from the
 * locale catalogs, so every language is covered by the same entries.
 */

import {
  HOWTO_CATEGORIES,
  categoryText,
  filterAvailableGuides,
  getHowToGuides,
  guideSearchText,
  guideText,
  normalizeForSearch,
  stripInlineMarkup,
  type HowToGuide,
} from '@/lib/howto'
import { lookup } from '@/lib/i18n/catalog'
import { LOCALES, toLocale, type Locale } from '@/lib/i18n/locales'
import type { Result } from '@/types/search'

import {
  catalogText,
  contentSections,
  sectionBody,
  sectionSummary,
  type ContentSection,
} from './sections'
import { STATIC_PAGES, type StaticPage } from './staticPages'

// Side-effect import: registers the platform guides so the index is complete
// even before /how-to was ever visited.
import '@/data/howto/guides'

export { STATIC_PAGES, UNINDEXED_ROUTES } from './staticPages'
export type { PageAccess, PageCategory, StaticPage } from './staticPages'

export interface SearchIndexContext {
  locale: string
  user: { is_superadmin?: boolean } | null | undefined
  organizations: Array<{ role?: string }> | null | undefined
  /**
   * Public API (access keys + /api/v1) switched on for this user (feature
   * flag `public_api`). Off or unknown hides its page and guides.
   */
  publicApi?: boolean
  /**
   * The leaderboards (feature flag `leaderboards`, on by default). Only
   * `false` hides their page and guide.
   */
  leaderboards?: boolean
  /**
   * Problem reports (feature flag `bug_reports`). Off or unknown hides the
   * superadmin list of reports.
   */
  bugReports?: boolean
  /**
   * Analyses of variant experiments (feature flag `variant_experiments`).
   * Off or unknown hides their guide.
   */
  variantExperiments?: boolean
  /** Injected for tests; defaults to the registry. */
  guides?: HowToGuide[]
}

export interface SearchEntry extends Result {
  /** Extra match terms, normalized. Not displayed. */
  keywords?: string
}

/** Copy of a list in a locale (missing → empty). */
function catalogList(locale: Locale, key: string): string[] {
  const value = lookup(locale, key)
  return Array.isArray(value) ? value.map(String) : []
}

/** Catalog text as one plain line: no markup, no list markers or breaks. */
function plainText(text: string): string {
  return stripInlineMarkup(text)
    .replace(/^- /gm, '')
    .replace(/\s*\n\s*/g, ' ')
    .trim()
}

function others(locale: Locale): Locale[] {
  return LOCALES.filter((l) => l !== locale)
}

/** Whether the user may open the page and its feature is on. */
export function isPageVisible(
  page: StaticPage,
  ctx: SearchIndexContext,
): boolean {
  const isSuperadmin = Boolean(ctx.user?.is_superadmin)
  const isOrgAdmin =
    isSuperadmin ||
    Boolean(ctx.organizations?.some((org) => org.role === 'ORG_ADMIN'))
  const allowed = {
    everyone: true,
    signedIn: Boolean(ctx.user),
    orgAdmin: isOrgAdmin,
    superadmin: isSuperadmin,
  }[page.access]
  if (!allowed) return false
  switch (page.requires) {
    case 'publicApi':
      return ctx.publicApi === true
    case 'leaderboards':
      return ctx.leaderboards !== false
    case 'bugReports':
      return ctx.bugReports === true
    default:
      return true
  }
}

/** A page's title in a locale: its own heading, else its search title. */
export function pageTitle(page: StaticPage, locale: Locale): string {
  return catalogText(locale, page.titleKey ?? `search.pages.${page.key}.title`)
}

/** A page's one-line description in a locale. */
export function pageDescription(page: StaticPage, locale: Locale): string {
  return catalogText(
    locale,
    page.descriptionKey ?? `search.pages.${page.key}.description`,
  )
}

function pageEntry(page: StaticPage, locale: Locale): SearchEntry {
  // Keywords of every language count, and so do the other languages'
  // titles: users mix languages.
  const terms = LOCALES.flatMap((l) =>
    catalogList(l, `search.pages.${page.key}.keywords`),
  )
  for (const other of others(locale)) terms.push(pageTitle(page, other))
  return {
    url: page.url,
    title: pageTitle(page, locale),
    description: pageDescription(page, locale),
    category: catalogText(locale, `search.categories.${page.category}`),
    keywords: normalizeForSearch(terms.join(' ')),
  }
}

/** Static pages the current user may open, honoring roles and features. */
export function buildPageIndex(ctx: SearchIndexContext): SearchEntry[] {
  const locale = toLocale(ctx.locale)
  return STATIC_PAGES.filter((page) => isPageVisible(page, ctx)).map((page) =>
    pageEntry(page, locale),
  )
}

function sectionEntry(
  section: ContentSection,
  page: StaticPage,
  locale: Locale,
): SearchEntry {
  const terms = [
    ...sectionBody(section, locale),
    ...others(locale).map((l) => catalogText(l, section.titleKey)),
  ]
  return {
    url: section.url,
    title: catalogText(locale, section.titleKey),
    description: plainText(sectionSummary(section, locale)),
    category: catalogText(locale, `search.categories.${page.category}`),
    pageTitle: pageTitle(page, locale),
    keywords: normalizeForSearch(plainText(terms.join('\n'))),
  }
}

/**
 * The sections of the content pages (architecture, publications, legal
 * pages) and the how-to categories, each deep-linked to its anchor.
 */
export function buildSectionIndex(ctx: SearchIndexContext): SearchEntry[] {
  const locale = toLocale(ctx.locale)
  const visible = new Map(
    STATIC_PAGES.filter((page) => isPageVisible(page, ctx)).map((page) => [
      page.key,
      page,
    ]),
  )
  const sections = contentSections().flatMap((section) => {
    const page = visible.get(section.page)
    return page ? [sectionEntry(section, page, locale)] : []
  })

  const howTo = visible.get('howTo')
  if (!howTo) return sections
  const shown = new Set(availableGuides(ctx).map((g) => g.category))
  const categories = HOWTO_CATEGORIES.filter((c) => shown.has(c.id)).map(
    ({ id }) => {
      const copy = categoryText(id, locale)
      const terms = others(locale).map((l) => categoryText(id, l).title)
      return {
        url: `/how-to#howto-${id}`,
        title: copy.title,
        description: copy.blurb,
        category: catalogText(locale, 'search.categories.howto'),
        pageTitle: pageTitle(howTo, locale),
        keywords: normalizeForSearch(terms.join(' ')),
      }
    },
  )
  return [...sections, ...categories]
}

function availableGuides(ctx: SearchIndexContext): HowToGuide[] {
  return filterAvailableGuides(ctx.guides ?? getHowToGuides(), {
    publicApi: ctx.publicApi === true,
    leaderboards: ctx.leaderboards !== false,
    bugReports: ctx.bugReports === true,
    variantExperiments: ctx.variantExperiments === true,
  })
}

/** Every registered how-to guide as a deep-linked result. */
export function buildGuideIndex(ctx: SearchIndexContext): SearchEntry[] {
  const locale = toLocale(ctx.locale)
  const category = catalogText(locale, 'search.categories.howto')
  return availableGuides(ctx).map((g) => {
    const copy = guideText(g, locale)
    return {
      url: `/how-to#${g.id}`,
      title: copy.title,
      description: stripInlineMarkup(copy.summary),
      category,
      keywords: guideSearchText(g, locale),
    }
  })
}

export function buildSearchIndex(ctx: SearchIndexContext): SearchEntry[] {
  return [
    ...buildPageIndex(ctx),
    ...buildSectionIndex(ctx),
    ...buildGuideIndex(ctx),
  ]
}

// ---------------------------------------------------------------------------
// Ranking
// ---------------------------------------------------------------------------

/** Cross-language synonyms so a German query finds an English title and vice versa. */
export const CROSS_LANGUAGE_MAPPINGS: Record<string, string[]> = {
  about: ['über', 'ueber'],
  projects: ['projekte', 'projekt'],
  project: ['projekt'],
  tasks: ['aufgaben'],
  data: ['daten'],
  upload: ['hochladen', 'import'],
  import: ['importieren', 'hochladen'],
  export: ['exportieren'],
  management: ['verwaltung'],
  evaluation: ['evaluierung', 'bewertung', 'auswertung'],
  grading: ['korrektur', 'bewertung'],
  architecture: ['architektur'],
  profile: ['profil'],
  user: ['benutzer'],
  users: ['benutzer'],
  dashboard: ['übersicht'],
  landing: ['startseite', 'home'],
  reports: ['berichte', 'bericht'],
  report: ['bericht'],
  generations: ['generierungen', 'generierung'],
  generation: ['generierung'],
  'how-to': ['anleitung', 'anleitungen', 'hilfe'],
  howto: ['anleitung', 'anleitungen', 'hilfe'],
  help: ['hilfe', 'anleitung'],
  guide: ['anleitung', 'leitfaden'],
  guides: ['anleitungen'],
  organizations: ['organisationen', 'organisation'],
  organization: ['organisation'],
  group: ['gruppe'],
  groups: ['gruppen'],
  invite: ['einladen', 'einladung'],
  invitation: ['einladung'],
  key: ['schlüssel'],
  keys: ['schlüssel'],
  models: ['modelle', 'llm', 'sprachmodelle'],
  model: ['modell'],
  llm: ['modelle', 'sprachmodelle'],
  exam: ['klausur'],
  exams: ['klausuren'],
  flashcards: ['karteikarten'],
  leaderboard: ['bestenliste', 'rangliste'],
  leaderboards: ['bestenliste', 'rangliste'],
  settings: ['einstellungen'],
  notifications: ['benachrichtigungen'],
  annotation: ['annotation', 'annotieren'],
  interface: ['oberfläche'],
  template: ['vorlage'],
  runs: ['läufe'],
  statistics: ['statistik'],

  über: ['about'],
  projekte: ['projects'],
  projekt: ['project'],
  aufgaben: ['tasks'],
  daten: ['data'],
  hochladen: ['upload', 'import'],
  importieren: ['import'],
  exportieren: ['export'],
  verwaltung: ['management', 'administration'],
  evaluierung: ['evaluation'],
  bewertung: ['evaluation', 'grading'],
  auswertung: ['evaluation'],
  korrektur: ['grading', 'correction'],
  architektur: ['architecture'],
  profil: ['profile'],
  benutzer: ['user', 'users'],
  übersicht: ['dashboard', 'overview'],
  startseite: ['landing', 'home'],
  berichte: ['reports'],
  bericht: ['report'],
  generierungen: ['generations'],
  generierung: ['generation'],
  anleitung: ['how-to', 'guide', 'help'],
  anleitungen: ['how-to', 'guides'],
  hilfe: ['help', 'how-to'],
  tutorial: ['how-to', 'guide'],
  organisationen: ['organizations'],
  organisation: ['organization'],
  gruppe: ['group'],
  gruppen: ['groups'],
  einladen: ['invite'],
  einladung: ['invitation', 'invite'],
  schlüssel: ['key', 'keys'],
  modelle: ['models', 'llm'],
  modell: ['model'],
  sprachmodelle: ['llm', 'models'],
  klausur: ['exam'],
  klausuren: ['exams'],
  karteikarten: ['flashcards'],
  bestenliste: ['leaderboard'],
  rangliste: ['leaderboard'],
  einstellungen: ['settings'],
  benachrichtigungen: ['notifications'],
  oberfläche: ['interface'],
  vorlage: ['template'],
  läufe: ['runs'],
  statistik: ['statistics'],
}

/** Fuzzy match for small typos (one substitution within the common prefix). */
export function isCloseMatch(word1: string, word2: string): boolean {
  if (Math.abs(word1.length - word2.length) > 2) return false
  let distance = 0
  const minLength = Math.min(word1.length, word2.length)
  for (let i = 0; i < minLength; i++) {
    if (word1[i] !== word2[i]) distance++
    if (distance > 2) return false
  }
  return distance <= 1
}

/** The query plus its cross-language variants (whole query and per word). */
export function expandQuery(query: string): string[] {
  const queryLower = query.toLowerCase()
  const expanded = [queryLower]
  Object.entries(CROSS_LANGUAGE_MAPPINGS).forEach(([term, translations]) => {
    if (queryLower.includes(term)) {
      translations.forEach((tr) => expanded.push(queryLower.replace(term, tr)))
    }
  })
  queryLower.split(/\s+/).forEach((word) => {
    if (CROSS_LANGUAGE_MAPPINGS[word])
      expanded.push(...CROSS_LANGUAGE_MAPPINGS[word])
  })
  return [...new Set(expanded)]
}

export function scoreEntry(
  entry: SearchEntry,
  expandedQueries: string[],
): number {
  let score = 0
  const title = entry.title.toLowerCase()
  const description = (entry.description ?? '').toLowerCase()
  const category = (entry.category ?? '').toLowerCase()
  const url = entry.url.toLowerCase()
  const titleWords = title.split(/\s+/)
  const descWords = description.split(/\s+/)
  const keywords = entry.keywords ?? ''

  expandedQueries.forEach((queryTerm) => {
    const q = queryTerm.toLowerCase()
    if (title === q) score += 100
    else if (title.includes(q)) score += 50
    if (description.includes(q)) score += 25
    if (category.includes(q)) score += 10
    if (url.includes(q)) score += 15
    const qNorm = normalizeForSearch(q)
    if (keywords && qNorm && keywords.includes(qNorm)) score += 20

    q.split(/\s+/).forEach((qWord) => {
      if (!qWord) return
      if (titleWords.some((w) => w.startsWith(qWord))) score += 15
      if (descWords.some((w) => w.startsWith(qWord))) score += 5
      if (titleWords.some((w) => isCloseMatch(w, qWord))) score += 8
      const wNorm = normalizeForSearch(qWord)
      if (keywords && wNorm.length > 2 && keywords.includes(wNorm)) score += 6
    })
  })
  return score
}

/** Rank entries for a query; entries without a positive score are dropped. */
export function rankSearchResults(
  entries: SearchEntry[],
  query: string,
  limit = 8,
): Result[] {
  const trimmed = query.trim()
  if (!trimmed) return []
  const expanded = expandQuery(trimmed)
  return entries
    .filter((e) => e.title && e.url && e.category)
    .map((e) => ({ entry: e, score: scoreEntry(e, expanded) }))
    .filter(({ score }) => score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, limit)
    .map(({ entry }) => {
      const { keywords: _keywords, ...result } = entry
      return result
    })
}
