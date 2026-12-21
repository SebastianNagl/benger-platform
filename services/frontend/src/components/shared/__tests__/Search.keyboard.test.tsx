/**
 * @jest-environment jsdom
 *
 * Keyboard behaviour of the nav-bar search, with the real Headless UI Dialog
 * and the real autocomplete so their key handling meets ours as in the
 * browser:
 *
 *   - one Escape closes the search and drops the query and its results,
 *     even while results are showing;
 *   - Cmd+K / Ctrl+K toggles (opens when closed, closes when open);
 *   - focus returns to the element that had it before the search opened;
 *   - arrow keys still move through the results.
 */
import '@testing-library/jest-dom'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

// SearchDialog closes itself whenever pathname or searchParams change, so
// both must be stable references; a test changes mockPathname to simulate
// navigation.
let mockPathname = '/'
jest.mock('next/navigation', () => {
  const mockStableSearchParams = new URLSearchParams()
  return {
    useRouter: () => ({ push: jest.fn() }),
    usePathname: () => mockPathname,
    useSearchParams: () => mockStableSearchParams,
  }
})

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: '1', username: 'u', is_superadmin: true },
    organizations: [{ id: '1', role: 'ORG_ADMIN' }],
  }),
}))

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) => (key === 'search.placeholder' ? 'Search...' : key),
    locale: 'en',
    isReady: true,
  }),
}))

jest.mock('@/components/layout/MobileNavigation', () => ({
  useMobileNavigationStore: () => ({ close: jest.fn() }),
}))

const mockProjectsList = jest.fn()
jest.mock('@/lib/api/projects', () => ({
  projectsAPI: { list: (...args: unknown[]) => mockProjectsList(...args) },
}))

const RESULTS = [
  { url: '/projects', title: 'Projects', category: 'Data' },
  { url: '/projects/archived', title: 'Archived projects', category: 'Data' },
  { url: '/projects/create', title: 'Create project', category: 'Data' },
]
jest.mock('@/lib/search', () => ({
  buildSearchIndex: () => RESULTS,
  rankSearchResults: (items: typeof RESULTS, query: string) =>
    items.filter((item) =>
      item.title.toLowerCase().includes(query.toLowerCase()),
    ),
}))

import { Search } from '../Search'

// The search only opens when its trigger button is visible (non-zero size),
// which jsdom never reports on its own.
let rectSpy: jest.SpyInstance
beforeAll(() => {
  rectSpy = jest
    .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
    .mockReturnValue({
      width: 200,
      height: 32,
      top: 0,
      left: 0,
      right: 200,
      bottom: 32,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect)
})
afterAll(() => rectSpy.mockRestore())

// Autocomplete scrolls the active result into view on arrow keys; jsdom has
// no layout and so no scrollIntoView.
const originalScrollIntoView = Element.prototype.scrollIntoView
beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn()
})
afterAll(() => {
  Element.prototype.scrollIntoView = originalScrollIntoView
})

beforeEach(() => {
  mockPathname = '/'
  mockProjectsList.mockReset()
  mockProjectsList.mockResolvedValue({ items: [] })
})

function renderWithOutsideButton() {
  return render(
    <>
      <button type="button">Elsewhere</button>
      <Search />
    </>,
  )
}

async function openWithShortcut(
  user: ReturnType<typeof userEvent.setup>,
  modifier: 'Meta' | 'Control' = 'Meta',
) {
  await user.keyboard(`{${modifier}>}k{/${modifier}}`)
  return screen.findByRole('searchbox')
}

describe('Search keyboard handling', () => {
  it('closes on a single Escape while results are showing and drops the query', async () => {
    const user = userEvent.setup()
    renderWithOutsideButton()

    const input = await openWithShortcut(user)
    await user.type(input, 'proj')
    expect(await screen.findAllByRole('option')).toHaveLength(3)

    await user.keyboard('{Escape}')

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    // Reopening starts from an empty search.
    const reopened = await openWithShortcut(user)
    expect(reopened).toHaveValue('')
    expect(screen.queryAllByRole('option')).toHaveLength(0)
  })

  it.each(['Meta', 'Control'] as const)(
    '%s+K toggles the search open and closed',
    async (modifier) => {
      const user = userEvent.setup()
      renderWithOutsideButton()

      const input = await openWithShortcut(user, modifier)
      await user.type(input, 'proj')
      expect(await screen.findAllByRole('option')).toHaveLength(3)

      await user.keyboard(`{${modifier}>}k{/${modifier}}`)
      await waitFor(() => {
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      })

      const reopened = await openWithShortcut(user, modifier)
      expect(reopened).toHaveValue('')
    },
  )

  // No waitFor below: the search must be gone, with focus back, as soon as
  // the key is handled, not after a closing animation. Until then the
  // hidden dialog kept focus, so keys typed right after landed in it.
  it.each([
    ['Escape', '{Escape}'],
    ['Meta+K', '{Meta>}k{/Meta}'],
    ['Control+K', '{Control>}k{/Control}'],
  ])(
    'closes at once on %s pressed right after opening',
    async (_name, closeKeys) => {
      const user = userEvent.setup()
      renderWithOutsideButton()
      const elsewhere = screen.getByRole('button', { name: 'Elsewhere' })
      elsewhere.focus()

      await user.keyboard('{Meta>}k{/Meta}')
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      await user.keyboard(closeKeys)

      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(elsewhere).toHaveFocus()

      // The next key goes to the page, not to a hidden search input.
      await user.keyboard('x')
      expect(screen.queryByRole('searchbox')).not.toBeInTheDocument()
    },
  )

  it('returns focus to the element that had it before opening', async () => {
    const user = userEvent.setup()
    renderWithOutsideButton()

    const elsewhere = screen.getByRole('button', { name: 'Elsewhere' })
    elsewhere.focus()

    const input = await openWithShortcut(user)
    await waitFor(() => expect(input).toHaveFocus())
    await user.type(input, 'proj')
    await user.keyboard('{Escape}')

    await waitFor(() => expect(elsewhere).toHaveFocus())

    await openWithShortcut(user, 'Control')
    await user.keyboard('{Control>}k{/Control}')
    await waitFor(() => expect(elsewhere).toHaveFocus())
  })

  it('returns focus to the search button when it was opened by click', async () => {
    const user = userEvent.setup()
    renderWithOutsideButton()

    const trigger = screen.getByRole('button', { name: /Search\.\.\./ })
    await user.click(trigger)
    const input = await screen.findByRole('searchbox')
    await user.type(input, 'proj')
    await user.keyboard('{Escape}')

    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('keeps arrow-key navigation through the results', async () => {
    const user = userEvent.setup()
    renderWithOutsideButton()

    const input = await openWithShortcut(user)
    await user.type(input, 'proj')
    const options = await screen.findAllByRole('option')
    expect(options[0]).toHaveAttribute('aria-selected', 'true')

    await user.keyboard('{ArrowDown}')
    await waitFor(() => {
      expect(screen.getAllByRole('option')[1]).toHaveAttribute(
        'aria-selected',
        'true',
      )
    })
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('drops the query when a route change closes the search', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<Search />)

    const input = await openWithShortcut(user)
    await user.type(input, 'proj')
    expect(await screen.findAllByRole('option')).toHaveLength(3)

    mockPathname = '/elsewhere'
    rerender(<Search />)
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    const reopened = await openWithShortcut(user)
    expect(reopened).toHaveValue('')
    expect(screen.queryAllByRole('option')).toHaveLength(0)
  })

  it('ignores keydown events without a key, such as from autofill', async () => {
    const user = userEvent.setup()
    renderWithOutsideButton()
    const errors: unknown[] = []
    const onError = (event: ErrorEvent) => errors.push(event.error)
    window.addEventListener('error', onError)
    try {
      act(() => {
        window.dispatchEvent(new Event('keydown'))
      })
      expect(errors).toEqual([])
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

      await openWithShortcut(user)
      act(() => {
        window.dispatchEvent(new Event('keydown'))
      })
      expect(errors).toEqual([])
      expect(screen.getByRole('dialog')).toBeInTheDocument()
    } finally {
      window.removeEventListener('error', onError)
    }
  })

  it('leaves a project out that has not opened yet', async () => {
    mockProjectsList.mockResolvedValue({
      items: [
        { id: 'p1', title: 'Zq open project', description: '' },
        {
          id: 'p2',
          title: 'Zq locked project',
          description: null,
          locked: true,
          opens_at: '2027-01-10T09:00:00Z',
        },
      ],
    })
    const user = userEvent.setup()
    renderWithOutsideButton()

    const input = await openWithShortcut(user)
    await user.type(input, 'zq')
    // Result titles are split by the query highlight: read the options.
    await waitFor(() =>
      expect(
        screen.getAllByRole('option').map((option) => option.textContent),
      ).toEqual(
        expect.arrayContaining([expect.stringContaining('open project')]),
      ),
    )
    const texts = screen
      .getAllByRole('option')
      .map((option) => option.textContent ?? '')
    expect(texts.some((text) => text.includes('locked project'))).toBe(false)
  })

  it('drops a project-search response that arrives after the search closed', async () => {
    jest.useFakeTimers()
    try {
      const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime })
      let resolveList: (value: unknown) => void = () => {}
      mockProjectsList.mockReturnValue(
        new Promise((resolve) => {
          resolveList = resolve
        }),
      )
      renderWithOutsideButton()

      const input = await openWithShortcut(user)
      await user.type(input, 'zz')
      await act(async () => {
        jest.advanceTimersByTime(300)
      })
      expect(mockProjectsList).toHaveBeenCalledWith(1, 10, 'zz', false)

      await user.keyboard('{Escape}')
      await act(async () => {
        resolveList({
          items: [{ id: 'p9', title: 'Zz stale project', description: '' }],
        })
      })

      const reopened = await openWithShortcut(user)
      await user.type(reopened, 'zz')
      expect(screen.queryByText('Zz stale project')).not.toBeInTheDocument()
    } finally {
      jest.useRealTimers()
    }
  })
})
