'use client'

import { LegalPageWrapper } from '@/components/layout/LegalPageWrapper'
import { useI18n } from '@/contexts/I18nContext'
import { Fragment, type ReactNode } from 'react'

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

// Renders a legal text made of paragraphs and `- ` list items, so the
// markdown in the locale files shows as lists and bold instead of raw markers.
function LegalText({ text }: { text: string }) {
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

export default function DataProtectionPage() {
  const { t } = useI18n()

  const formatText = (text: string) => {
    return text.split('\n').map((line, index) => (
      <span key={index}>
        {line}
        {index < text.split('\n').length - 1 && <br />}
      </span>
    ))
  }

  return (
    <LegalPageWrapper
      titleKey="legal.dataProtection.title"
      breadcrumbLabel={t('legal.dataProtection.title')}
      href="/about/data-protection"
    >
      <h1>{t('legal.dataProtection.title')}</h1>

      <p className="lead text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.lead')}
      </p>

      <h2>{t('legal.dataProtection.overview')}</h2>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.overviewText')}
      </p>

      <h2>{t('legal.dataProtection.controller')}</h2>
      <p className="text-zinc-700 dark:text-zinc-200">
        {formatText(t('legal.dataProtection.controllerInfo'))}
      </p>

      <h2>{t('legal.dataProtection.dataProcessing')}</h2>

      <h3>{t('legal.dataProtection.accountData')}</h3>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.accountDataText')}
      </p>

      <h3>{t('legal.dataProtection.usageData')}</h3>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.usageDataText')}
      </p>

      <h3>{t('legal.dataProtection.apiKeys')}</h3>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.apiKeysText')}
      </p>

      <h3>{t('legal.dataProtection.lmsData')}</h3>
      <p className="text-zinc-700 dark:text-zinc-200">
        {formatText(t('legal.dataProtection.lmsDataText'))}
      </p>

      <h3>{t('legal.dataProtection.cookies')}</h3>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.cookiesText')}
      </p>

      <h2>{t('legal.dataProtection.dataSharing')}</h2>
      <LegalText text={t('legal.dataProtection.dataSharingText')} />

      <h2>{t('legal.dataProtection.dataRetention')}</h2>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.dataRetentionText')}
      </p>

      <h2>{t('legal.dataProtection.yourRights')}</h2>
      <LegalText text={t('legal.dataProtection.rightsText')} />

      <h2>{t('legal.dataProtection.security')}</h2>
      <p className="text-zinc-700 dark:text-zinc-200">
        {t('legal.dataProtection.securityText')}
      </p>

      <h2>{t('legal.dataProtection.contact')}</h2>
      <p className="text-zinc-700 dark:text-zinc-200">
        {formatText(t('legal.dataProtection.contactText'))}
      </p>
    </LegalPageWrapper>
  )
}
