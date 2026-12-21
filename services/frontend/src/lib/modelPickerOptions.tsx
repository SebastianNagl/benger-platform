'use client'

/**
 * The options of a model picker, the way the judge picker shows them: the
 * catalog models under their providers in the order the API lists them (one
 * block per provider, newest first; `@/lib/modelOrder`), then the custom
 * models (BYOM) under one heading of their own, so a custom model never
 * lands in a catalog provider's block.
 *
 * Only the structure is decided here; which models a picker offers and its
 * default stay with the picker. A searchable Select that renders these
 * options sets `keepOrder`, or it would sort each block by name.
 */

import { renderProviderGroupedOptions } from '@/components/shared/ProviderGroupedOptions'
import { SelectGroupLabel } from '@/components/shared/Select'
import { groupModelsByProvider } from '@/lib/modelOrder'
import type { ReactNode } from 'react'

interface PickerModel {
  id: string
  provider: string
  /** Missing counts as official (models the catalog lists). */
  is_official?: boolean
}

const isCustom = (model: PickerModel) => model.is_official === false

export interface ModelPickerSection<M> {
  /** The provider of a catalog block; null for the custom models. */
  provider: string | null
  models: M[]
}

/**
 * The models in picker sections, keeping their order: the catalog models
 * grouped by provider, then the custom models (if any) as one section.
 * For pickers that are not a Select (a checkbox grid).
 */
export function modelPickerSections<M extends PickerModel>(
  models: readonly M[],
): ModelPickerSection<M>[] {
  const customs = models.filter(isCustom)
  const sections: ModelPickerSection<M>[] = groupModelsByProvider(
    models.filter((m) => !isCustom(m)),
  )
  if (customs.length > 0) sections.push({ provider: null, models: customs })
  return sections
}

/**
 * The SelectContent children of a model picker: a heading per catalog
 * provider over its models (renderProviderGroupedOptions), then the custom
 * models under `customHeading`. A function, not a component, because the
 * Select reads its options from the elements inside SelectContent.
 */
export function renderModelPickerOptions<M extends PickerModel>(
  models: readonly M[],
  renderOption: (model: M) => ReactNode,
  customHeading: string,
): ReactNode {
  const customs = models.filter(isCustom)
  return (
    <>
      {renderProviderGroupedOptions(
        models.filter((m) => !isCustom(m)),
        renderOption,
      )}
      {customs.length > 0 && (
        <SelectGroupLabel>{customHeading}</SelectGroupLabel>
      )}
      {customs.map(renderOption)}
    </>
  )
}
