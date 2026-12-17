/**
 * @jest-environment jsdom
 */

import { render, screen, within } from '@testing-library/react'

import { DATA_PROTECTION } from '@/data/legal'
import DataProtectionPage from '../page'

const mockTexts: Record<string, string> = {}

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => mockTexts[key] ?? key,
  }),
}))

jest.mock('@/components/layout/LegalPageWrapper', () => ({
  LegalPageWrapper: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="legal-wrapper">{children}</div>
  ),
}))

describe('DataProtectionPage', () => {
  it('should render the page title', () => {
    render(<DataProtectionPage />)
    expect(screen.getByText('legal.dataProtection.title')).toBeInTheDocument()
  })

  it('should render all section headings', () => {
    render(<DataProtectionPage />)
    expect(
      screen.getByText('legal.dataProtection.overview'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.controller'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.dataProcessing'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.accountData'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.usageData'),
    ).toBeInTheDocument()
    expect(screen.getByText('legal.dataProtection.apiKeys')).toBeInTheDocument()
    expect(screen.getByText('legal.dataProtection.lmsData')).toBeInTheDocument()
    expect(screen.getByText('legal.dataProtection.cookies')).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.dataSharing'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.dataRetention'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.yourRights'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.security'),
    ).toBeInTheDocument()
    expect(screen.getByText('legal.dataProtection.contact')).toBeInTheDocument()
  })

  it('should render section text content', () => {
    render(<DataProtectionPage />)
    expect(
      screen.getByText('legal.dataProtection.overviewText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.accountDataText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.usageDataText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.apiKeysText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.lmsDataText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.cookiesText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.dataSharingText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.dataRetentionText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.rightsText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.securityText'),
    ).toBeInTheDocument()
    expect(
      screen.getByText('legal.dataProtection.contactText'),
    ).toBeInTheDocument()
  })

  it('should render lead paragraph', () => {
    render(<DataProtectionPage />)
    expect(screen.getByText('legal.dataProtection.lead')).toBeInTheDocument()
  })

  it('gives every heading the anchor the nav-bar search links to', () => {
    const { container } = render(<DataProtectionPage />)
    for (const section of DATA_PROTECTION.sections) {
      const heading = container.querySelector(`#${section.id}`)
      expect(heading?.tagName).toBe('H2')
      expect(heading).toHaveTextContent(section.titleKey)
      for (const block of section.blocks) {
        if (!block.id) continue
        const sub = container.querySelector(`#${block.id}`)
        expect(sub?.tagName).toBe('H3')
        expect(sub).toHaveTextContent(block.titleKey as string)
      }
    }
  })

  it('should wrap content in LegalPageWrapper', () => {
    render(<DataProtectionPage />)
    expect(screen.getByTestId('legal-wrapper')).toBeInTheDocument()
  })

  it('places the learning platform section between API keys and cookies', () => {
    render(<DataProtectionPage />)
    const headings = screen
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent)
    const lms = headings.indexOf('legal.dataProtection.lmsData')
    expect(lms).toBe(headings.indexOf('legal.dataProtection.apiKeys') + 1)
    expect(headings.indexOf('legal.dataProtection.cookies')).toBe(lms + 1)
  })

  it('covers the stored client addresses right after the usage data', () => {
    render(<DataProtectionPage />)
    const headings = screen
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent)
    expect(headings.indexOf('legal.dataProtection.securityLogs')).toBe(
      headings.indexOf('legal.dataProtection.usageData') + 1,
    )
    expect(
      screen.getByText('legal.dataProtection.securityLogsText'),
    ).toBeInTheDocument()
  })

  it.each([
    [
      'de',
      [
        'IP-Adresse',
        'Art. 6 Abs. 1 lit. f DSGVO',
        '400 Tage',
        'Einladungslink',
        'einer Stunde',
        'Freigabelink',
        'Importdateien',
        '24 Stunden',
      ],
    ],
    [
      'en',
      [
        'IP address',
        'Art. 6(1)(f) GDPR',
        '400 days',
        'invite link',
        'one hour',
        'share link',
        'import files',
        '24 hours',
      ],
    ],
  ])(
    'the %s text names purpose, legal basis and retention of client addresses',
    (locale, phrases) => {
      const catalog = require(`@/locales/${locale}/common.json`)
      const text: string = catalog.legal.dataProtection.securityLogsText
      for (const phrase of phrases) expect(text).toContain(phrase)
    },
  )

  it('should format controller info with line breaks', () => {
    render(<DataProtectionPage />)
    // The formatText function splits on newlines - since mock returns key as-is,
    // it should still render the text
    expect(
      screen.getByText('legal.dataProtection.controllerInfo'),
    ).toBeInTheDocument()
  })

  describe('contact address', () => {
    afterEach(() => {
      for (const key of Object.keys(mockTexts)) delete mockTexts[key]
    })

    it('keeps the line breaks of the data protection officer address', () => {
      mockTexts['legal.dataProtection.contact'] = 'Kontakt'
      mockTexts['legal.dataProtection.contactText'] =
        'Bitte wende dich an:\n\nTechnische Universität München\nArcisstraße 21\n80333 München'
      render(<DataProtectionPage />)

      const paragraph = screen.getByText('Kontakt')
        .nextElementSibling as HTMLElement
      const lines = paragraph.innerHTML
        .split('<br>')
        .map((part) => part.replace(/<[^>]+>/g, ''))
      expect(lines).toEqual([
        'Bitte wende dich an:',
        '',
        'Technische Universität München',
        'Arcisstraße 21',
        '80333 München',
      ])
    })
  })

  describe('markdown in list texts', () => {
    afterEach(() => {
      for (const key of Object.keys(mockTexts)) delete mockTexts[key]
    })

    it('renders "- " lines as list items and **text** as bold, without raw markers', () => {
      mockTexts['legal.dataProtection.rightsText'] =
        'Du hast folgende Rechte:\n- **Auskunftsrecht** (Art. 15 DSGVO): Auskunft verlangen\n- **Löschungsrecht** (Art. 17 DSGVO): Löschung verlangen'
      mockTexts['legal.dataProtection.dataSharingText'] =
        'Nur in folgenden Fällen:\n- Wenn gesetzlich erforderlich\n- Mit deiner Einwilligung'
      const { container } = render(<DataProtectionPage />)

      expect(screen.getByText('Du hast folgende Rechte:').tagName).toBe('P')
      const rights = screen
        .getByText('Auskunftsrecht')
        .closest('ul') as HTMLElement
      const rightItems = within(rights).getAllByRole('listitem')
      expect(rightItems.map((li) => li.textContent)).toEqual([
        'Auskunftsrecht (Art. 15 DSGVO): Auskunft verlangen',
        'Löschungsrecht (Art. 17 DSGVO): Löschung verlangen',
      ])
      expect(screen.getByText('Auskunftsrecht').tagName).toBe('STRONG')
      expect(screen.getByText('Löschungsrecht').tagName).toBe('STRONG')

      const sharing = screen
        .getByText('Wenn gesetzlich erforderlich')
        .closest('ul') as HTMLElement
      expect(
        within(sharing)
          .getAllByRole('listitem')
          .map((li) => li.textContent),
      ).toEqual(['Wenn gesetzlich erforderlich', 'Mit deiner Einwilligung'])

      expect(container.textContent).not.toContain('**')
      expect(container.textContent).not.toMatch(/(^|\s)- /)
      // A list may not sit inside a paragraph.
      expect(container.querySelector('p ul')).toBeNull()
    })
  })
})
