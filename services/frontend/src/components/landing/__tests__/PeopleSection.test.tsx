import { fireEvent, render, screen } from '@testing-library/react'
import { PeopleSection } from '../PeopleSection'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: jest.fn(),
}))

jest.mock('next/image', () => {
  function MockImage({ alt, ...props }: any) {
    return <img alt={alt} {...props} />
  }
  return MockImage
})

jest.mock('@/components/shared/Card', () => ({
  Card: ({ children, className }: any) => (
    <div data-testid="card" className={className}>
      {children}
    </div>
  ),
}))

const mockUseI18n = require('@/contexts/I18nContext').useI18n

describe('PeopleSection', () => {
  const mockMembers = [
    {
      name: 'Sebastian Nagl',
      role: 'Project Lead',
      institution: 'TUM',
      url: 'https://legalplusplus.net',
    },
    {
      name: 'Matthias Grabmair',
      role: 'Project Supervisor',
      institution: 'TUM',
      url: '',
    },
    {
      name: 'Team Member',
      role: 'Research Associate',
      institution: 'TUM',
      url: '',
    },
    {
      name: 'Senior Author',
      role: 'Criminal Law',
      institution: 'University',
      url: '',
    },
    {
      name: 'Acknowledged Person',
      role: 'Coordination',
      institution: 'TUM',
      url: '',
    },
  ]

  const mockInstitutions = [
    { name: 'University of Hamburg', logo: '/institutions/hamburg.svg' },
    { name: 'Text Only University' },
  ]

  const mockT = jest.fn((key: string) => {
    const translations: Record<string, any> = {
      'landing.people.institutionsTitle': 'Institutions and supporters',
      'landing.people.institutionsNote':
        'Chairs, institutes and teaching staff at these universities work with BenGER, and the Daimler and Benz Foundation supports the project.',
      'landing.people.institutions': mockInstitutions,
      'landing.people.title': 'Group & Network',
      'landing.people.subtitle': 'Meet the team behind BenGER.',
      'landing.people.members': mockMembers,
    }
    return translations[key] || key
  })

  beforeEach(() => {
    mockUseI18n.mockReturnValue({ t: mockT })
  })

  afterEach(() => {
    jest.clearAllMocks()
  })

  describe('rendering', () => {
    it('renders section with id="people"', () => {
      const { container } = render(<PeopleSection />)
      const section = container.querySelector('#people')
      expect(section).toBeInTheDocument()
    })

    it('renders section title and subtitle', () => {
      render(<PeopleSection />)
      expect(screen.getByText('Group & Network')).toBeInTheDocument()
      expect(
        screen.getByText('Meet the team behind BenGER.'),
      ).toBeInTheDocument()
    })

    it('fits its content instead of filling the viewport', () => {
      const { container } = render(<PeopleSection />)
      const section = container.querySelector('#people')
      expect(section).not.toHaveClass('min-h-screen')
      expect(section).toHaveClass('py-16', 'sm:py-24')
    })

    it('renders one block: no team/acknowledgement sub-headers', () => {
      render(<PeopleSection />)
      expect(screen.queryByText('Team — Platform')).not.toBeInTheDocument()
      expect(screen.queryByText('Acknowledgements')).not.toBeInTheDocument()
    })

    it('shows no partner cards: the institutions carousel replaces them', () => {
      render(<PeopleSection />)
      expect(screen.queryByText('Network & Partners')).not.toBeInTheDocument()
      expect(mockT).not.toHaveBeenCalledWith('landing.people.network')
      expect(mockT).not.toHaveBeenCalledWith('landing.people.networkTitle')
    })
  })

  describe('team cards', () => {
    it('renders correct number of cards', () => {
      render(<PeopleSection />)
      const cards = screen.getAllByTestId('card')
      // 5 people (all fit in the collapsed view) and 2 institution tiles = 7.
      expect(cards).toHaveLength(7)
    })

    it('renders team member names', () => {
      render(<PeopleSection />)
      expect(screen.getByText('Sebastian Nagl')).toBeInTheDocument()
      expect(screen.getByText('Matthias Grabmair')).toBeInTheDocument()
      expect(screen.getByText('Team Member')).toBeInTheDocument()
      expect(screen.getByText('Senior Author')).toBeInTheDocument()
      expect(screen.getByText('Acknowledged Person')).toBeInTheDocument()
    })

    it('renders team member roles', () => {
      render(<PeopleSection />)
      expect(screen.getAllByText('Project Lead').length).toBeGreaterThan(0)
      expect(screen.getByText('Project Supervisor')).toBeInTheDocument()
      expect(screen.getByText('Research Associate')).toBeInTheDocument()
    })

    it('links team members with URLs', () => {
      render(<PeopleSection />)
      const links = screen.getAllByRole('link', { name: 'Sebastian Nagl' })
      links.forEach((link) => {
        expect(link).toHaveAttribute('href', 'https://legalplusplus.net')
        expect(link).toHaveAttribute('target', '_blank')
        expect(link).toHaveAttribute('rel', 'noopener noreferrer')
      })
    })

    it('does not link team members without URLs', () => {
      render(<PeopleSection />)
      const teamMemberText = screen.getByText('Team Member')
      expect(teamMemberText.closest('a')).toBeNull()
    })

    it('renders avatar placeholders', () => {
      const { container } = render(<PeopleSection />)
      const avatars = container.querySelectorAll('.rounded-full')
      expect(avatars.length).toBeGreaterThan(0)
    })
  })

  describe('institutions carousel', () => {
    it('frames the list as use at institutions plus supporters, not university-wide adoption', () => {
      render(<PeopleSection />)
      expect(
        screen.getByRole('heading', {
          level: 3,
          name: 'Institutions and supporters',
        }),
      ).toBeInTheDocument()
      expect(
        screen.getByText(
          'Chairs, institutes and teaching staff at these universities work with BenGER, and the Daimler and Benz Foundation supports the project.',
        ),
      ).toBeInTheDocument()
    })

    it('shows a logo tile per institution and a text tile without a logo', () => {
      const { container } = render(<PeopleSection />)
      expect(screen.getByText('University of Hamburg')).toBeInTheDocument()
      expect(
        container.querySelector('img[src="/institutions/hamburg.svg"]'),
      ).toBeInTheDocument()
      // Plate text and caption, but the name is announced once.
      expect(screen.getAllByText('Text Only University')).toHaveLength(2)
      expect(
        screen
          .getAllByText('Text Only University')
          .filter((el) => el.getAttribute('aria-hidden') !== 'true'),
      ).toHaveLength(1)
    })

    it('leaves the carousel out when there are no institutions', () => {
      mockUseI18n.mockReturnValue({
        t: (key: string) =>
          key === 'landing.people.institutions' ? [] : mockT(key),
      })
      render(<PeopleSection />)
      expect(screen.queryByRole('region')).not.toBeInTheDocument()
    })
  })

  describe('accessibility', () => {
    it('uses proper heading hierarchy', () => {
      render(<PeopleSection />)
      const h2 = screen.getByRole('heading', { level: 2 })
      expect(h2).toHaveTextContent('Group & Network')

      // One block under the h2: every person name is an h3 (5 unique people
      // in the mocks) plus the institutions label - no skipped heading level.
      const h3s = screen.getAllByRole('heading', { level: 3 })
      expect(h3s).toHaveLength(6)
      expect(
        screen.getByRole('heading', { level: 3, name: 'Sebastian Nagl' }),
      ).toBeInTheDocument()
    })

    it('names the institutions carousel by its heading', () => {
      render(<PeopleSection />)
      expect(
        screen.getByRole('region', {
          name: 'Institutions and supporters',
        }),
      ).toBeInTheDocument()
    })

    it('opens external links in new tab safely', () => {
      render(<PeopleSection />)
      const externalLinks = screen.getAllByRole('link')
      externalLinks.forEach((link) => {
        expect(link).toHaveAttribute('target', '_blank')
        expect(link).toHaveAttribute('rel', 'noopener noreferrer')
      })
    })
  })

  describe('internationalization', () => {
    it('calls t() for section text', () => {
      render(<PeopleSection />)
      expect(mockT).toHaveBeenCalledWith('landing.people.title')
      expect(mockT).toHaveBeenCalledWith('landing.people.subtitle')
      expect(mockT).toHaveBeenCalledWith('landing.people.members')
      expect(mockT).toHaveBeenCalledWith('landing.people.institutions')
      expect(mockT).toHaveBeenCalledWith('landing.people.institutionsTitle')
    })
  })

  describe('collapse', () => {
    const people = Array.from({ length: 8 }, (_, i) => ({
      name: `Person ${i + 1}`,
      role: 'Role',
      institution: 'Uni',
      url: '',
    }))
    const renderWith = () => {
      const strings: Record<string, any> = {
        'landing.people.members': people,
        'landing.people.showAll': 'Show all',
        'landing.people.showLess': 'Show less',
      }
      mockUseI18n.mockReturnValue({ t: (key: string) => strings[key] ?? key })
      render(<PeopleSection />)
    }
    const names = () =>
      screen
        .getAllByRole('heading', { level: 3 })
        .map((h) => h.textContent)
        .filter((n) => n?.startsWith('Person'))

    it('shows the first six people in list order', () => {
      renderWith()
      expect(names()).toEqual(people.slice(0, 6).map((p) => p.name))
    })

    it('expands to everyone and collapses again', () => {
      renderWith()
      const button = screen.getByRole('button', { name: 'Show all (8)' })
      expect(button).toHaveAttribute('aria-expanded', 'false')
      fireEvent.click(button)
      expect(names()).toEqual(people.map((p) => p.name))
      fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
      expect(screen.queryByText('Person 7')).not.toBeInTheDocument()
    })

    it('shows no button when everyone fits', () => {
      render(<PeopleSection />)
      expect(
        screen.queryByRole('button', { name: /show all/i }),
      ).not.toBeInTheDocument()
    })
  })

  describe('empty state', () => {
    it('handles empty data gracefully', () => {
      const emptyT = jest.fn((key: string) => key)
      mockUseI18n.mockReturnValue({ t: emptyT })

      const { container } = render(<PeopleSection />)
      const cards = container.querySelectorAll('[data-testid="card"]')
      expect(cards).toHaveLength(0)
    })
  })
})
