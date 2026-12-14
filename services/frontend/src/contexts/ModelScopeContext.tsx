'use client'

/**
 * ModelScopeContext: which keys the model pickers below it list.
 *
 * `useModels` reads `/users/api-keys/available-models`, which answers per
 * scope: the org a run on a PROJECT dispatches with (`projectId`), the
 * creation target of the project wizard (`organizationId`), or, without
 * either, the caller's personal keys. The project pages and the wizard
 * mount this provider so every picker inside them shows exactly the models
 * the worker can run there; a picker outside any provider lists the
 * personal keys. On a project, the payer picked in the "billed to" choice
 * (`useBillingOrganization`) narrows the list to that org's keys; with
 * `billingEnabled` false the provider does not ask for the payer options
 * (a participant viewer, whom the endpoint refuses).
 */

import { useBillingOrganization } from '@/hooks/useBillingOrganization'
import { createContext, useContext, useMemo, type ReactNode } from 'react'

export interface ModelScope {
  projectId?: string | null
  organizationId?: string | null
  billingOrganizationId?: string | null
}

const ModelScopeContext = createContext<ModelScope>({})

export function ModelScopeProvider({
  projectId,
  organizationId,
  billingEnabled = true,
  children,
}: Omit<ModelScope, 'billingOrganizationId'> & {
  billingEnabled?: boolean
  children: ReactNode
}) {
  const { billingOrganizationId } = useBillingOrganization(projectId, {
    enabled: billingEnabled,
  })
  const value = useMemo(
    () => ({
      projectId: projectId ?? null,
      organizationId: organizationId ?? null,
      billingOrganizationId,
    }),
    [projectId, organizationId, billingOrganizationId],
  )
  return (
    <ModelScopeContext.Provider value={value}>
      {children}
    </ModelScopeContext.Provider>
  )
}

export function useModelScope(): ModelScope {
  return useContext(ModelScopeContext)
}
