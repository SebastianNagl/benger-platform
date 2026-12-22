'use client'

import { useEffect, useSyncExternalStore } from 'react'

const subscribeNoop = () => () => {}

import { VertretbarMarkIcon } from '@/components/brand/VertretbarMark'
import { ReportProblemButton } from '@/components/bugReport/ReportProblemEntries'
import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { useI18n } from '@/contexts/I18nContext'
import { recordError } from '@/lib/bugReport/recorder'
import { useChunkLoadRecovery } from '@/lib/deploy/chunkLoadRecovery'
import { logger } from '@/lib/utils/logger'
import { isStudentLockedHost } from '@/lib/utils/subdomain'

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string }
  reset: () => void
}) {
  // When the crash originates inside the provider tree this segment renders
  // WITHOUT I18nProvider; useI18n then still resolves the keys from the
  // catalog (default locale), so no raw `errors.global.*` keys show.
  const { t } = useI18n()
  // Host resolved on the client only: the server snapshot stays neutral so
  // the first paint never hydration-mismatches (no state, no effect needed).
  const isVtr = useSyncExternalStore(
    subscribeNoop,
    isStudentLockedHost,
    () => false,
  )
  // A chunk of an older build that no longer loads (after a deploy): the
  // page saves pending drafts and reloads once instead of showing the card.
  const reloading = useChunkLoadRecovery(error)
  // A problem report sent from this page carries the crash.
  useEffect(() => {
    if (error && !reloading) recordError(error, 'error-boundary')
  }, [error, reloading])
  // Safely log error to prevent any undefined access
  if (error) {
    try {
      console.error('Global error:', error)
    } catch (e) {
      // Fallback if console.error fails
      logger.debug('Error occurred but could not be logged properly')
    }
  }

  if (reloading) {
    return (
      <div
        className="flex min-h-screen items-center justify-center bg-zinc-50 p-4 dark:bg-zinc-900"
        data-testid="chunk-reload-notice"
      >
        <p className="text-zinc-600 dark:text-zinc-300" role="status">
          {t('errors.global.updating')}
        </p>
      </div>
    )
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-zinc-50 p-4 dark:bg-zinc-900">
      <Card className="w-full max-w-2xl p-6">
        {isVtr && (
          <div
            className="mb-4 flex items-center gap-2"
            data-testid="error-brand-vertretbar"
          >
            <VertretbarMarkIcon className="h-6 w-6 text-emerald-500" />
            <span className="text-lg font-semibold text-zinc-900 dark:text-white">
              Vertretbar
            </span>
          </div>
        )}
        <div className="mb-4 flex items-center">
          <div className="mr-4 flex h-12 w-12 items-center justify-center rounded-full bg-red-100 dark:bg-red-900/20">
            <svg
              className="h-6 w-6 text-red-600 dark:text-red-400"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-2.5L13.732 4c-.77-.833-1.962-.833-2.732 0L3.732 16.5c-.77.833-.208 2.5 1.732 2.5z"
              />
            </svg>
          </div>
          <h2 className="text-lg font-semibold text-zinc-900 dark:text-white">
            {t('errors.global.title')}
          </h2>
        </div>

        <p className="mb-4 text-zinc-600 dark:text-zinc-300">
          {t('errors.global.description')}
        </p>

        <div className="flex gap-3">
          <Button variant="primary" onClick={reset}>
            {t('errors.global.tryAgain')}
          </Button>
          <Button variant="secondary" onClick={() => window.location.reload()}>
            {t('errors.global.reloadPage')}
          </Button>
          <ReportProblemButton source="error-page" />
        </div>

        {/* Technical details in development */}
        {process.env.NODE_ENV === 'development' && (
          <details className="mt-4">
            <summary className="cursor-pointer text-sm text-zinc-500 hover:text-zinc-700 dark:hover:text-zinc-300">
              {t('errors.global.technicalDetails')}
            </summary>
            <pre className="mt-2 max-h-96 overflow-auto rounded bg-zinc-100 p-3 text-xs text-zinc-600 dark:bg-zinc-900 dark:text-zinc-400">
              {error?.message || 'Unknown error'}
              {error?.stack && (
                <>
                  {'\n\nStack trace:\n'}
                  {error.stack}
                </>
              )}
            </pre>
          </details>
        )}
      </Card>
    </div>
  )
}
