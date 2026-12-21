/**
 * What a project page shows instead of the project when the API refused it
 * because nothing of it has opened to the viewer yet: when it opens, in the
 * viewer's language and time zone, and the way back to the project list.
 */

'use client'

import { Button } from '@/components/shared/Button'
import { Card } from '@/components/shared/Card'
import { useI18n } from '@/contexts/I18nContext'
import { formatOpeningTime } from '@/utils/projectWindow'
import { ClockIcon } from '@heroicons/react/24/outline'
import { useRouter } from 'next/navigation'

interface ProjectLockedCardProps {
  /** When the project opens (ISO 8601); null when not known. */
  opensAt: string | null
}

export function ProjectLockedCard({ opensAt }: ProjectLockedCardProps) {
  const { t, locale } = useI18n()
  const router = useRouter()
  return (
    <div className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
      <Card className="mx-auto max-w-2xl" data-testid="project-locked">
        <div className="p-12 text-center">
          <ClockIcon
            className="mx-auto mb-4 h-10 w-10 text-zinc-400 dark:text-zinc-500"
            aria-hidden="true"
          />
          <h2 className="mb-2 text-2xl font-bold text-zinc-900 dark:text-white">
            {t('project.locked.title')}
          </h2>
          <p className="mb-6 text-zinc-600 dark:text-zinc-400">
            {opensAt
              ? t('project.locked.opensAt', {
                  date: formatOpeningTime(opensAt, locale),
                })
              : t('project.locked.notOpenYet')}
          </p>
          <Button onClick={() => router.push('/projects')}>
            {t('project.backToProjects')}
          </Button>
        </div>
      </Card>
    </div>
  )
}
