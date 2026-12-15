'use client'

import { ShowAllToggle } from '@/components/shared/ShowAllToggle'
import { useI18n } from '@/contexts/I18nContext'
import { useState } from 'react'

import { NewsCard, useNewsItems } from './NewsCard'

// The three newest entries show by default; the rest open with "show all".
const COLLAPSED_COUNT = 3

export function NewsSection() {
  const { t } = useI18n()
  const [showAll, setShowAll] = useState(false)

  // Newest first, whatever the order in the catalog: the dates are ISO
  // (YYYY-MM-DD), so they sort as strings, and entries of the same day keep
  // their catalog order.
  const newsItems = [...useNewsItems()].sort((a, b) =>
    b.date.localeCompare(a.date),
  )
  const visibleItems = showAll ? newsItems : newsItems.slice(0, COLLAPSED_COUNT)

  return (
    <section
      id="news"
      className="flex min-h-screen scroll-mt-14 items-center bg-zinc-50 py-16 sm:py-24 dark:bg-zinc-800/50"
    >
      <div className="mx-auto w-full max-w-7xl px-4 sm:px-6 lg:px-8">
        <div className="text-center">
          <h2 className="text-3xl font-bold tracking-tight text-zinc-900 sm:text-4xl dark:text-white">
            {t('landing.news.title')}
          </h2>
          <p className="mx-auto mt-4 max-w-2xl text-lg text-zinc-600 dark:text-zinc-400">
            {t('landing.news.subtitle')}
          </p>
        </div>

        <div
          id="news-list"
          className="mt-12 grid gap-8 md:grid-cols-2 lg:grid-cols-3"
        >
          {visibleItems.map((item, i) => (
            <NewsCard key={i} item={item} />
          ))}
        </div>
        {newsItems.length > COLLAPSED_COUNT && (
          <ShowAllToggle
            expanded={showAll}
            onToggle={() => setShowAll((v) => !v)}
            total={newsItems.length}
            controls="news-list"
            showAllLabel={t('landing.news.showAll')}
            showLessLabel={t('landing.news.showLess')}
          />
        )}
      </div>
    </section>
  )
}
