/**
 * Banner on every page of a soft-deleted project (migration 093).
 *
 * Only superadmins can open a deleted project at all (the API answers 404
 * to everyone else), and they open it to look inside, not to work in it:
 * the banner says so, links back to the deleted-projects list and offers the
 * restore. It reads the project from the shared store, which every project
 * page fills through fetchProject, so it needs no request of its own.
 */

'use client'

import { Alert } from '@/components/shared/Alert'
import { Button } from '@/components/shared/Button'
import { useToast } from '@/components/shared/Toast'
import { useAuth } from '@/contexts/AuthContext'
import { useI18n } from '@/contexts/I18nContext'
import { projectsAPI } from '@/lib/api/projects'
import { intlTag } from '@/lib/i18n/locales'
import { useProjectStore } from '@/stores/projectStore'
import { ArrowUturnLeftIcon } from '@heroicons/react/24/outline'
import Link from 'next/link'
import { useState } from 'react'

export function DeletedProjectBanner({
  projectId,
}: {
  projectId: string | null
}) {
  const { t, locale } = useI18n()
  const { user } = useAuth()
  const { addToast } = useToast()
  const currentProject = useProjectStore((s) => s.currentProject)
  const fetchProject = useProjectStore((s) => s.fetchProject)
  const [busy, setBusy] = useState(false)

  if (
    !projectId ||
    !user?.is_superadmin ||
    !currentProject ||
    currentProject.id !== projectId ||
    !currentProject.deleted_at
  ) {
    return null
  }

  const handleRestore = async () => {
    setBusy(true)
    try {
      await projectsAPI.restoreProject(projectId)
      addToast(t('projects.deleted.restored'), 'success')
      // The fresh project has no deleted_at: the banner goes away and the
      // project page becomes editable again.
      await fetchProject(projectId)
    } catch (err: any) {
      addToast(err?.message || t('common.error'), 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 pt-6 sm:px-6">
      <div role="status" data-testid="deleted-project-banner">
        <Alert variant="error">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <p className="text-sm font-semibold text-red-800 dark:text-red-200">
                {t('projects.deleted.bannerTitle', {
                  date: new Date(currentProject.deleted_at).toLocaleString(
                    intlTag(locale),
                  ),
                })}
              </p>
              <p className="mt-1 text-sm text-red-700 dark:text-red-300">
                {t('projects.deleted.bannerBody')}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-3">
              <Link
                href="/projects/deleted"
                className="text-sm font-medium text-red-700 hover:text-red-600 dark:text-red-300 dark:hover:text-red-200"
                data-testid="deleted-project-banner-list"
              >
                {t('projects.deleted.bannerBackToList')}
              </Link>
              <Button
                variant="outline"
                className="gap-1.5 bg-white dark:bg-transparent"
                disabled={busy}
                onClick={handleRestore}
                data-testid="deleted-project-banner-restore"
              >
                <ArrowUturnLeftIcon className="h-4 w-4" />
                {t('projects.deleted.restore')}
              </Button>
            </div>
          </div>
        </Alert>
      </div>
    </div>
  )
}
