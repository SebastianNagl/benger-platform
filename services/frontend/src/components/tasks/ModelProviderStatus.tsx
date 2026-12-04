'use client'

import { Alert } from '@/components/shared/Alert'
import { useI18n } from '@/contexts/I18nContext'
import Link from 'next/link'

interface ModelProviderStatusProps {
  provider: string
  hasApiKey: boolean
  modelCount: number
  className?: string
}

export function ModelProviderStatus({
  provider,
  hasApiKey,
  modelCount,
  className = '',
}: ModelProviderStatusProps) {
  const { t } = useI18n()

  if (hasApiKey) {
    return (
      <Alert variant="success" className={className}>
        <div className="flex items-center space-x-2">
          <span className="text-sm font-medium text-emerald-700 dark:text-emerald-400">
            {provider}
          </span>
          <span className="text-xs text-emerald-600 dark:text-emerald-500">
            {modelCount === 1
              ? t('tasks.modelProvider.modelAvailableSingular', {
                  count: modelCount,
                })
              : t('tasks.modelProvider.modelAvailablePlural', {
                  count: modelCount,
                })}
          </span>
        </div>
      </Alert>
    )
  }

  return (
    <Alert variant="warning" className={className}>
      <div className="flex items-center justify-between">
        <span className="text-sm text-amber-700 dark:text-amber-400">
          {t('tasks.modelProvider.configureKey', { provider })}
        </span>
        <Link
          href="/profile"
          className="text-sm font-medium text-amber-600 transition-colors hover:text-amber-800 dark:text-amber-400 dark:hover:text-amber-300"
        >
          {t('tasks.modelProvider.configure')}
        </Link>
      </div>
    </Alert>
  )
}

export default ModelProviderStatus
