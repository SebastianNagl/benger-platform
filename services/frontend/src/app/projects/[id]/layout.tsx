'use client'

import { DeletedProjectBanner } from '@/components/projects/DeletedProjectBanner'
import { ModelScopeProvider } from '@/contexts/ModelScopeContext'
import { isParticipantTier } from '@/lib/permissions/projectAccessTier'
import { useProjectStore } from '@/stores/projectStore'
import { useParams } from 'next/navigation'
import type { ReactNode } from 'react'

/**
 * Every page under a project lists the models a run on THAT project can
 * use (the org whose keys the worker dispatches with), not the caller's
 * personal keys or a selected organization. A soft-deleted project (only
 * superadmins can open one) carries the deleted banner on every page.
 *
 * The "billed to" options behind that scope are staff data: they are only
 * asked for once the page has loaded the project and it grants full access.
 * A participant or attempted viewer (and a page that never loads the
 * project, none of which has a model picker) sends no request that would
 * only be refused.
 */
export default function ProjectScopedLayout({
  children,
}: {
  children: ReactNode
}) {
  const params = useParams<{ id: string }>()
  const projectId = typeof params?.id === 'string' ? params.id : null
  const currentProject = useProjectStore((s) => s.currentProject)
  const fullAccess =
    !!projectId &&
    String(currentProject?.id) === projectId &&
    !isParticipantTier(currentProject?.access_tier)
  return (
    <ModelScopeProvider projectId={projectId} billingEnabled={fullAccess}>
      <DeletedProjectBanner projectId={projectId} />
      {children}
    </ModelScopeProvider>
  )
}
