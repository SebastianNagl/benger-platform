'use client'

import { LegalDocument } from '@/components/layout/LegalDocument'
import { IMPRINT } from '@/data/legal'

/** /about/imprint, rendered from its structure in data/legal.ts. */
export default function ImprintPage() {
  return <LegalDocument document={IMPRINT} />
}
