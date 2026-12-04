'use client'

import { Badge } from '@/components/shared/Badge'
import { Card } from '@/components/shared/Card'
import { useI18n } from '@/contexts/I18nContext'
import { isDemoHost } from '@/lib/utils/subdomain'
import { XMarkIcon } from '@heroicons/react/24/outline'
import { useEffect, useState } from 'react'

/**
 * Small fixed badge shown on the demo environment hosts
 * (demo.what-a-benger.net / demo.vertretbar.net): tells visitors that the data
 * is showcase content and that self-serve accounts are wiped by the nightly
 * reset. Resolved from the hostname (never a build-time env var — one frontend
 * image serves prod, staging and demo), and only after mount so SSR output is
 * identical across environments.
 */
export function DemoEnvBadge() {
  const { t } = useI18n()
  const [visible, setVisible] = useState(false)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- host is only known on the client
    setVisible(isDemoHost())
  }, [])

  if (!visible) return null

  const label = t('demo.envBadge.label')
  const body = t('demo.envBadge.body')

  return (
    <>
      <div className="fixed right-4 bottom-4 z-50">
        <Badge
          variant="secondary"
          onClick={() => setOpen((o) => !o)}
          className="gap-2"
          title={body}
          aria-expanded={open}
        >
          <span className="h-2 w-2 rounded-full bg-zinc-500 dark:bg-zinc-400" />
          {label}
        </Badge>
      </div>
      {open && (
        <div className="fixed right-4 bottom-16 z-50">
          <Card className="max-w-sm p-4 shadow-lg">
            <div className="mb-2 flex items-start justify-between gap-4">
              <h3 className="text-sm font-medium text-zinc-900 dark:text-zinc-100">
                {label}
              </h3>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="text-zinc-400 hover:text-zinc-500 dark:text-zinc-500 dark:hover:text-zinc-400"
                aria-label={t('common.close')}
              >
                <XMarkIcon className="h-4 w-4" />
              </button>
            </div>
            <p className="text-xs text-zinc-600 dark:text-zinc-400">{body}</p>
          </Card>
        </div>
      )}
    </>
  )
}
