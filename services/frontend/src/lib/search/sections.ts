/**
 * The sections of the content pages as search entries, built from the same
 * structure the pages render (data/architecture.ts, data/publicationsNetwork.ts,
 * data/legal.ts), so a section added to a page is searchable at once and
 * links to its anchor. The how-to categories are added in ./index.ts, since
 * which of them show depends on the guides the user may see.
 */

import { ARCHITECTURE_SECTIONS } from '@/data/architecture'
import { LEGAL_DOCUMENTS } from '@/data/legal'
import {
  OUR_GROUP,
  PUBLICATIONS_SECTION_IDS,
  RELATED_GROUPS,
  RELATED_PUBLICATIONS,
  SIMILAR_PROJECTS,
  type NetworkLink,
  type PublicationsSectionId,
} from '@/data/publicationsNetwork'
import { lookup } from '@/lib/i18n/catalog'
import type { Locale } from '@/lib/i18n/locales'

export interface ContentSection {
  /** Deep link: the page route plus the section's anchor. */
  url: string
  /** `search.pages.<key>` of the page the section belongs to. */
  page: string
  /** Catalog key of the section heading. */
  titleKey: string
  /** Catalog keys of the section's text; the first one is its summary. */
  textKeys: string[]
  /** Further text in a locale (list entries, names), matched but not shown. */
  extraText?: (locale: Locale) => string[]
}

/** A catalog string, or '' when the key has none. */
export function catalogText(locale: Locale, key: string): string {
  const value = lookup(locale, key)
  return typeof value === 'string' ? value : ''
}

/** A catalog value as text: strings as is, lists joined. */
function catalogBody(locale: Locale, key: string): string {
  const value = lookup(locale, key)
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(String).join(' ')
  return ''
}

function architectureSections(): ContentSection[] {
  return ARCHITECTURE_SECTIONS.map(({ id }) => ({
    url: `/architecture#${id}`,
    page: 'architecture',
    titleKey: `architecture.sections.${id}.title`,
    textKeys: [
      `architecture.sections.${id}.intro`,
      `architecture.sections.${id}.bullets`,
    ],
  }))
}

const networkEntryText = (locale: Locale, entry: NetworkLink): string[] => [
  entry.name,
  entry.institution ?? '',
  catalogText(locale, `publicationsNetwork.entries.${entry.id}`),
]

/** What each /publications section lists, in a locale. */
const PUBLICATION_ENTRIES: Record<
  PublicationsSectionId,
  (locale: Locale) => string[]
> = {
  // Our publications are the publication entries of the landing page's
  // news list, as on the page itself.
  ours: (locale) => {
    const items = lookup(locale, 'landing.news.items')
    if (!Array.isArray(items)) return []
    return items
      .filter((item) => item?.type === 'publication')
      .flatMap((item) => [
        String(item.title ?? ''),
        String(item.description ?? ''),
      ])
  },
  related: (locale) =>
    RELATED_PUBLICATIONS.flatMap((pub) => [
      pub.title,
      pub.authors,
      pub.venue,
      catalogText(locale, `publicationsNetwork.entries.${pub.id}`),
      catalogText(
        locale,
        `publicationsNetwork.jurisdictions.${pub.jurisdiction}`,
      ),
    ]),
  projects: (locale) =>
    SIMILAR_PROJECTS.flatMap((entry) => networkEntryText(locale, entry)),
  groups: (locale) =>
    [OUR_GROUP, ...RELATED_GROUPS].flatMap((entry) =>
      networkEntryText(locale, entry),
    ),
}

function publicationSections(): ContentSection[] {
  return PUBLICATIONS_SECTION_IDS.map((id) => ({
    url: `/publications#${id}`,
    page: 'publications',
    titleKey: `publicationsNetwork.sections.${id}.title`,
    textKeys: [`publicationsNetwork.sections.${id}.intro`],
    extraText: PUBLICATION_ENTRIES[id],
  }))
}

function legalSections(): ContentSection[] {
  const pageKey: Record<string, string> = {
    '/about/imprint': 'imprint',
    '/about/data-protection': 'dataProtection',
  }
  return LEGAL_DOCUMENTS.flatMap((doc) =>
    doc.sections.flatMap((section) => [
      // The heading with everything below it...
      {
        url: `${doc.url}#${section.id}`,
        page: pageKey[doc.url],
        titleKey: section.titleKey,
        textKeys: section.blocks.flatMap((block) => [
          block.textKey,
          ...(block.titleKey ? [block.titleKey] : []),
        ]),
      },
      // ...and each sub-heading on its own.
      ...section.blocks.flatMap((block) =>
        block.id && block.titleKey
          ? [
              {
                url: `${doc.url}#${block.id}`,
                page: pageKey[doc.url],
                titleKey: block.titleKey,
                textKeys: [block.textKey],
              },
            ]
          : [],
      ),
    ]),
  )
}

/** Every section of the content pages, in page order. */
export function contentSections(): ContentSection[] {
  return [
    ...architectureSections(),
    ...publicationSections(),
    ...legalSections(),
  ]
}

/** The section's summary in a locale: the text of its first key. */
export function sectionSummary(
  section: ContentSection,
  locale: Locale,
): string {
  const [first] = section.textKeys
  return first ? catalogBody(locale, first) : ''
}

/** The section's text in a locale: its catalog text and its entries. */
export function sectionBody(section: ContentSection, locale: Locale): string[] {
  return [
    ...section.textKeys.map((key) => catalogBody(locale, key)),
    ...(section.extraText?.(locale) ?? []),
  ].filter(Boolean)
}
