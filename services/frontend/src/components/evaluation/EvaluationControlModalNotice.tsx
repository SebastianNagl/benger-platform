/**
 * Extension slot for a notice in the evaluation control modal, above its
 * start button. An edition registers a component under
 * `EvaluationControlModalNotice` and decides itself whether the project
 * needs one (e.g. on exam projects: a batch run never changes the students'
 * grades). Without a registration nothing renders.
 *
 * Contract: slot name `EvaluationControlModalNotice`, props
 * `{ projectId: string }`.
 */

'use client'

import { useSlot } from '@/lib/extensions/slots'

export const EVALUATION_CONTROL_MODAL_NOTICE_SLOT =
  'EvaluationControlModalNotice'

export function EvaluationControlModalNotice({
  projectId,
}: {
  projectId: string
}) {
  const Notice = useSlot(EVALUATION_CONTROL_MODAL_NOTICE_SLOT)
  if (!Notice) return null
  // The slot registry returns a module-level component, not one made here.
  // eslint-disable-next-line react-hooks/static-components
  return <Notice projectId={projectId} />
}
