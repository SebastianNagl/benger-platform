import { fireEvent, render, screen } from '@testing-library/react'
import { NewsSection } from '../NewsSection'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) => {
      const translations: Record<
        string,
        any
      > = require('../../../locales/en/common.json')
      const parts = key.split('.')
      let value: any = translations
      for (const part of parts) {
        if (value && typeof value === 'object' && part in value) {
          value = value[part]
        } else {
          return key
        }
      }
      if (Array.isArray(value)) return value
      if (typeof value !== 'string') return key
      if (vars && typeof vars === 'object') {
        for (const [k, v] of Object.entries(vars)) {
          value = value.replace(new RegExp(`\\{${k}\\}`, 'g'), String(v))
        }
      }
      return value
    },
    locale: 'en',
  }),
}))

jest.mock('@/components/shared/Card', () => ({
  Card: ({ children, className }: any) => (
    <div data-testid="card" className={className}>
      {children}
    </div>
  ),
}))

jest.mock('@/components/shared/Badge', () => ({
  Badge: ({ children, variant }: any) => (
    <span data-testid="badge" data-variant={variant}>
      {children}
    </span>
  ),
}))

describe('NewsSection', () => {
  beforeEach(() => {})

  afterEach(() => {
    jest.clearAllMocks()
  })

  describe('rendering', () => {
    it('renders section with id="news"', () => {
      const { container } = render(<NewsSection />)
      const section = container.querySelector('#news')
      expect(section).toBeInTheDocument()
    })

    it('renders section title and subtitle', () => {
      render(<NewsSection />)
      expect(screen.getByText('Latest News & Publications')).toBeInTheDocument()
      expect(
        screen.getByText(/Stay up to date with our latest research/),
      ).toBeInTheDocument()
    })

    it('fits its content instead of filling the viewport', () => {
      const { container } = render(<NewsSection />)
      const section = container.querySelector('#news')
      // A full-viewport minimum stretched the three collapsed entries into
      // empty space above and below; the padding matches the other sections.
      expect(section).not.toHaveClass('min-h-screen')
      expect(section).toHaveClass('py-16', 'sm:py-24')
    })

    it('renders alternate background for visual separation', () => {
      const { container } = render(<NewsSection />)
      const section = container.querySelector('#news')
      expect(section).toHaveClass('bg-zinc-50', 'dark:bg-zinc-800/50')
    })
  })

  describe('cards', () => {
    const catalog: { date: string; title: string }[] =
      require('../../../locales/en/common.json').landing.news.items
    const newestFirst = [...catalog].sort((x, y) =>
      y.date.localeCompare(x.date),
    )

    it('shows only the three newest entries at first', () => {
      render(<NewsSection />)
      const cards = screen.getAllByTestId('card')
      expect(cards).toHaveLength(3)
      newestFirst.slice(0, 3).forEach((item, i) => {
        expect(cards[i]).toHaveTextContent(item.title)
      })
      newestFirst.slice(3).forEach((item) => {
        expect(screen.queryByText(item.title)).not.toBeInTheDocument()
      })
    })

    it('shows every entry, newest first, after "Show all"', () => {
      render(<NewsSection />)
      const toggle = screen.getByRole('button', {
        name: `Show all (${catalog.length})`,
      })
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(toggle).toHaveAttribute('aria-controls', 'news-list')

      fireEvent.click(toggle)
      const cards = screen.getAllByTestId('card')
      expect(cards).toHaveLength(catalog.length)
      newestFirst.forEach((item, i) => {
        expect(cards[i]).toHaveTextContent(item.title)
      })
      expect(screen.getByText('BenGER Benchathon 2026')).toBeInTheDocument()
      expect(screen.getByText('2026-01-25')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
      expect(screen.getAllByTestId('card')).toHaveLength(3)
    })

    it('renders read more text on cards', () => {
      render(<NewsSection />)
      const readMoreTexts = screen.getAllByText(/Read more/)
      expect(readMoreTexts.length).toBeGreaterThan(0)
    })
  })

  describe('order and toggle from the catalog', () => {
    const withItems = (items: object[]) => {
      const i18nModule = require('@/contexts/I18nContext')
      const original = i18nModule.useI18n
      const base = original()
      i18nModule.useI18n = () => ({
        ...base,
        t: (key: string) =>
          key === 'landing.news.items' ? items : base.t(key),
      })
      return () => {
        i18nModule.useI18n = original
      }
    }
    const item = (title: string, date: string) => ({
      title,
      description: 'desc',
      date,
      type: 'news',
      url: 'https://example.org',
    })

    it('picks the newest entries by date, not by catalog order', () => {
      const restore = withItems([
        item('Oldest', '2025-01-01'),
        item('Newest', '2026-12-01'),
        item('Middle', '2026-03-01'),
        item('Second', '2026-06-01'),
      ])
      try {
        render(<NewsSection />)
        const titles = screen
          .getAllByRole('heading', { level: 3 })
          .map((h) => h.textContent)
        expect(titles).toEqual(['Newest', 'Second', 'Middle'])
      } finally {
        restore()
      }
    })

    it('has no toggle when there are three entries or fewer', () => {
      const restore = withItems([
        item('A', '2026-01-01'),
        item('B', '2026-02-01'),
        item('C', '2026-03-01'),
      ])
      try {
        render(<NewsSection />)
        expect(screen.getAllByTestId('card')).toHaveLength(3)
        expect(screen.queryByRole('button')).not.toBeInTheDocument()
      } finally {
        restore()
      }
    })
  })

  describe('badges', () => {
    // The number of cards / news items / publications is data-driven from
    // the locale file and changes whenever a release or publication is
    // added. These tests assert that *some* of each variant exists rather
    // than pinning specific counts.
    it('renders one badge per card', () => {
      render(<NewsSection />)
      const cards = screen.getAllByTestId('card')
      const badges = screen.getAllByTestId('badge')
      expect(badges).toHaveLength(cards.length)
    })

    it('uses secondary variant for news items', () => {
      render(<NewsSection />)
      fireEvent.click(screen.getByRole('button', { name: /Show all/ }))
      const newsBadges = screen
        .getAllByTestId('badge')
        .filter((b) => b.getAttribute('data-variant') === 'secondary')
      expect(newsBadges.length).toBeGreaterThan(0)
    })

    it('uses default variant for publication items', () => {
      render(<NewsSection />)
      const pubBadges = screen
        .getAllByTestId('badge')
        .filter((b) => b.getAttribute('data-variant') === 'default')
      expect(pubBadges.length).toBeGreaterThan(0)
    })
  })

  describe('accessibility', () => {
    it('uses proper heading hierarchy', () => {
      render(<NewsSection />)
      const heading = screen.getByRole('heading', { level: 2 })
      expect(heading).toHaveTextContent('Latest News & Publications')
    })
  })

  describe('internationalization', () => {
    it('renders translated section text', () => {
      render(<NewsSection />)
      expect(screen.getByText('Latest News & Publications')).toBeInTheDocument()
      expect(
        screen.getByText(/Stay up to date with our latest research/),
      ).toBeInTheDocument()
    })
  })

  describe('items from locale', () => {
    it('renders items from the locale file', () => {
      render(<NewsSection />)
      const cards = screen.getAllByTestId('card')
      expect(cards.length).toBeGreaterThan(0)
    })
  })

  describe('link behavior', () => {
    it('wraps items with url in an anchor tag', () => {
      render(<NewsSection />)
      // All items from locale have URLs, so they should be wrapped in <a> tags
      const links = screen.getAllByRole('link')
      expect(links.length).toBeGreaterThan(0)
      links.forEach((link) => {
        expect(link).toHaveAttribute('target', '_blank')
        expect(link).toHaveAttribute('rel', 'noopener noreferrer')
      })
    })

    it('adds hover shadow class to cards with url', () => {
      render(<NewsSection />)
      const cards = screen.getAllByTestId('card')
      // Cards with url get the hover:shadow-lg class
      cards.forEach((card) => {
        expect(card.className).toContain('transition-shadow')
        expect(card.className).toContain('hover:shadow-lg')
      })
    })
  })

  describe('items without url', () => {
    it('renders item without url as plain card (no link wrapper)', () => {
      // Override the useI18n mock for this test only
      const i18nModule = require('@/contexts/I18nContext')
      const originalUseI18n = i18nModule.useI18n
      i18nModule.useI18n = () => ({
        t: (key: string) => {
          if (key === 'landing.news.items') {
            return [
              {
                title: 'No Link Item',
                description: 'desc',
                date: '2026-01-01',
                type: 'news',
              },
            ]
          }
          const translations: Record<
            string,
            any
          > = require('../../../locales/en/common.json')
          const parts = key.split('.')
          let value: any = translations
          for (const part of parts) {
            if (value && typeof value === 'object' && part in value) {
              value = value[part]
            } else {
              return key
            }
          }
          return typeof value === 'string' ? value : key
        },
        locale: 'en',
      })

      render(<NewsSection />)
      expect(screen.getByText('No Link Item')).toBeInTheDocument()
      // Should not be wrapped in a link
      expect(screen.queryAllByRole('link')).toHaveLength(0)
      // Card should NOT have hover:shadow-lg since no URL
      const card = screen.getByTestId('card')
      expect(card.className).not.toContain('hover:shadow-lg')

      // Restore
      i18nModule.useI18n = originalUseI18n
    })
  })
})
