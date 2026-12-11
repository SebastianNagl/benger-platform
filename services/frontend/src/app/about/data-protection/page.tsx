'use client'

import { LegalDocument } from '@/components/layout/LegalDocument'
import { DATA_PROTECTION } from '@/data/legal'

/** /about/data-protection, rendered from its structure in data/legal.ts. */
export default function DataProtectionPage() {
  return <LegalDocument document={DATA_PROTECTION} />
}
