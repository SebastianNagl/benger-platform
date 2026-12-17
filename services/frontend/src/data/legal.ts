/**
 * Structure of the legal pages (/about/imprint, /about/data-protection): one
 * entry per heading, in page order. The copy lives in the locale catalogs
 * under `legal.<page>.*`; a section's `titleKey` is its heading and each
 * block's `textKey` its text (paragraphs, `- ` list items and **bold**).
 *
 * The pages render from this list and the nav-bar search indexes the same
 * list, so every heading is a deep link (/about/imprint#provider) and a new
 * section is searchable as soon as it is added here.
 */

export interface LegalBlock {
  /** Anchor of the block's own sub-heading; omitted for a bare paragraph. */
  id?: string
  /** Sub-heading (h3), when the block has one. */
  titleKey?: string
  textKey: string
}

export interface LegalSection {
  /** Anchor id, kebab-case; deep link is <page url>#<id>. */
  id: string
  /** Heading (h2). */
  titleKey: string
  blocks: LegalBlock[]
}

export interface LegalDocument {
  url: string
  titleKey: string
  leadKey: string
  sections: LegalSection[]
}

const imprint = (key: string) => `legal.imprint.${key}`
const privacy = (key: string) => `legal.dataProtection.${key}`

export const IMPRINT: LegalDocument = {
  url: '/about/imprint',
  titleKey: imprint('title'),
  leadKey: imprint('lead'),
  sections: [
    {
      id: 'provider',
      titleKey: imprint('provider'),
      blocks: [{ textKey: imprint('providerInfo') }],
    },
    {
      id: 'contact',
      titleKey: imprint('contact'),
      blocks: [{ textKey: imprint('contactInfo') }],
    },
    {
      id: 'represented-by',
      titleKey: imprint('representedBy'),
      blocks: [{ textKey: imprint('representedByInfo') }],
    },
    {
      id: 'registration',
      titleKey: imprint('registration'),
      blocks: [{ textKey: imprint('registrationInfo') }],
    },
    {
      id: 'responsible-for-content',
      titleKey: imprint('responsibleForContent'),
      blocks: [{ textKey: imprint('responsibleInfo') }],
    },
    {
      id: 'disclaimer',
      titleKey: imprint('disclaimer'),
      blocks: [
        {
          id: 'liability-for-content',
          titleKey: imprint('disclaimerContent'),
          textKey: imprint('disclaimerText'),
        },
        {
          id: 'liability-for-links',
          titleKey: imprint('linksTitle'),
          textKey: imprint('linksText'),
        },
        {
          id: 'copyright',
          titleKey: imprint('copyrightTitle'),
          textKey: imprint('copyrightText'),
        },
      ],
    },
    {
      id: 'data-protection',
      titleKey: imprint('dataProtection'),
      blocks: [{ textKey: imprint('dataProtectionText') }],
    },
  ],
}

export const DATA_PROTECTION: LegalDocument = {
  url: '/about/data-protection',
  titleKey: privacy('title'),
  leadKey: privacy('lead'),
  sections: [
    {
      id: 'overview',
      titleKey: privacy('overview'),
      blocks: [{ textKey: privacy('overviewText') }],
    },
    {
      id: 'controller',
      titleKey: privacy('controller'),
      blocks: [{ textKey: privacy('controllerInfo') }],
    },
    {
      id: 'data-processing',
      titleKey: privacy('dataProcessing'),
      blocks: [
        {
          id: 'account-data',
          titleKey: privacy('accountData'),
          textKey: privacy('accountDataText'),
        },
        {
          id: 'usage-data',
          titleKey: privacy('usageData'),
          textKey: privacy('usageDataText'),
        },
        {
          id: 'security-logs',
          titleKey: privacy('securityLogs'),
          textKey: privacy('securityLogsText'),
        },
        {
          id: 'api-keys',
          titleKey: privacy('apiKeys'),
          textKey: privacy('apiKeysText'),
        },
        {
          id: 'learning-platforms',
          titleKey: privacy('lmsData'),
          textKey: privacy('lmsDataText'),
        },
        {
          id: 'cookies',
          titleKey: privacy('cookies'),
          textKey: privacy('cookiesText'),
        },
      ],
    },
    {
      id: 'data-sharing',
      titleKey: privacy('dataSharing'),
      blocks: [{ textKey: privacy('dataSharingText') }],
    },
    {
      id: 'data-retention',
      titleKey: privacy('dataRetention'),
      blocks: [{ textKey: privacy('dataRetentionText') }],
    },
    {
      id: 'your-rights',
      titleKey: privacy('yourRights'),
      blocks: [{ textKey: privacy('rightsText') }],
    },
    {
      id: 'security',
      titleKey: privacy('security'),
      blocks: [{ textKey: privacy('securityText') }],
    },
    {
      id: 'contact',
      titleKey: privacy('contact'),
      blocks: [{ textKey: privacy('contactText') }],
    },
  ],
}

export const LEGAL_DOCUMENTS: LegalDocument[] = [IMPRINT, DATA_PROTECTION]
