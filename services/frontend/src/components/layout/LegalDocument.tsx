'use client'

import { Fragment, type ReactNode } from 'react'

import { LegalPageWrapper } from '@/components/layout/LegalPageWrapper'
import { useI18n } from '@/contexts/I18nContext'
import type { LegalDocument as LegalDocumentData } from '@/data/legal'
import { useScrollToHash } from '@/hooks/useScrollToHash'

// Renders the `**bold**` spans the legal texts use.
function renderInline(text: string): ReactNode[] {
  return text
    .split(/(\*\*[^*]+\*\*)/)
    .map((part, index) =>
      part.startsWith('**') && part.endsWith('**') && part.length > 4 ? (
        <strong key={index}>{part.slice(2, -2)}</strong>
      ) : (
        <Fragment key={index}>{part}</Fragment>
      ),
    )
}

/**
 * A legal text made of paragraphs (line breaks kept) and `- ` list items, so
 * the markdown in the locale files shows as lists and bold instead of raw
 * markers.
 */
export function LegalText({ text }: { text: string }) {
  const blocks: { list: boolean; lines: string[] }[] = []
  for (const line of text.split('\n')) {
    const list = line.startsWith('- ')
    const last = blocks[blocks.length - 1]
    if (last && last.list === list) last.lines.push(list ? line.slice(2) : line)
    else blocks.push({ list, lines: [list ? line.slice(2) : line] })
  }
  return (
    <>
      {blocks.map((block, index) =>
        block.list ? (
          <ul key={index} className="text-zinc-700 dark:text-zinc-200">
            {block.lines.map((line, i) => (
              <li key={i}>{renderInline(line)}</li>
            ))}
          </ul>
        ) : (
          <p key={index} className="text-zinc-700 dark:text-zinc-200">
            {block.lines.map((line, i) => (
              <Fragment key={i}>
                {i > 0 && <br />}
                {renderInline(line)}
              </Fragment>
            ))}
          </p>
        ),
      )}
    </>
  )
}

/**
 * A legal page (imprint, privacy policy) rendered from its structure in
 * data/legal.ts. Every heading carries its anchor id, which the nav-bar
 * search links to.
 */
export function LegalDocument({ document }: { document: LegalDocumentData }) {
  const { t } = useI18n()
  useScrollToHash()

  return (
    <LegalPageWrapper
      titleKey={document.titleKey}
      breadcrumbLabel={t(document.titleKey)}
      href={document.url}
    >
      <h1>{t(document.titleKey)}</h1>

      <p className="lead text-zinc-700 dark:text-zinc-200">
        {t(document.leadKey)}
      </p>

      {document.sections.map((section) => (
        <Fragment key={section.id}>
          <h2 id={section.id} className="scroll-mt-24">
            {t(section.titleKey)}
          </h2>
          {section.blocks.map((block) => (
            <Fragment key={block.textKey}>
              {block.titleKey && (
                <h3 id={block.id} className="scroll-mt-24">
                  {t(block.titleKey)}
                </h3>
              )}
              <LegalText text={t(block.textKey)} />
            </Fragment>
          ))}
        </Fragment>
      ))}
    </LegalPageWrapper>
  )
}
