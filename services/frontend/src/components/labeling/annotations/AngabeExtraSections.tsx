'use client'

/**
 * Read-only case-side sections shown below the Sachverhalt inside the Angabe
 * surfaces (panel, fullscreen modal, korrektur renderer): Bearbeitervermerk
 * and Zusatzmaterial.
 *
 * Deliberately rendered OUTSIDE the highlightable text container — highlight
 * spans anchor to character offsets in the pure Sachverhalt string, so these
 * sections must never become part of that DOM subtree (or of the string).
 */

import ReactMarkdown from 'react-markdown'

export interface AngabeExtraSection {
  title: string
  text: string
}

/** Build the section list from the Angabe config's resolved extra props. */
export function angabeExtraSections(
  t: (key: string) => string,
  bearbeitervermerk: unknown,
  zusatzmaterial: unknown,
): AngabeExtraSection[] {
  const sections: AngabeExtraSection[] = []
  if (typeof bearbeitervermerk === 'string' && bearbeitervermerk.trim()) {
    sections.push({
      title: t('student.exam.create.bearbeitervermerk'),
      text: bearbeitervermerk,
    })
  }
  if (typeof zusatzmaterial === 'string' && zusatzmaterial.trim()) {
    sections.push({
      title: t('student.exam.create.zusatzmaterial'),
      text: zusatzmaterial,
    })
  }
  return sections
}

export function AngabeExtraSections({
  sections,
}: {
  sections: AngabeExtraSection[]
}) {
  if (sections.length === 0) return null
  return (
    <div data-testid="angabe-extra-sections">
      {sections.map((section) => (
        <div
          key={section.title}
          className="mt-4 border-t border-zinc-200 pt-3 dark:border-zinc-700"
        >
          <p className="mb-1 text-xs font-semibold tracking-wide text-zinc-500 uppercase dark:text-zinc-400">
            {section.title}
          </p>
          <div className="prose prose-sm max-w-none leading-relaxed dark:prose-invert">
            <ReactMarkdown>{section.text}</ReactMarkdown>
          </div>
        </div>
      ))}
    </div>
  )
}

export default AngabeExtraSections
