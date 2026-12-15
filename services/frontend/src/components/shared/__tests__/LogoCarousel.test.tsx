/**
 * @jest-environment jsdom
 */

import { act, fireEvent, render, screen } from '@testing-library/react'
import { LogoCarousel } from '../LogoCarousel'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) =>
      ({
        'common.carousel.roleDescription': 'carousel',
        'common.carousel.previous': 'Previous logos',
        'common.carousel.next': 'Next logos',
        'common.carousel.pause': 'Pause automatic scrolling',
        'common.carousel.play': 'Start automatic scrolling',
      })[key] ?? key,
  }),
}))

jest.mock('next/image', () => {
  function MockImage({ alt, ...props }: any) {
    return <img alt={alt} {...props} />
  }
  return MockImage
})

const items = [
  { name: 'Universität Hamburg', logo: '/institutions/hamburg.svg' },
  { name: 'Universität Potsdam', logo: '/institutions/potsdam.svg' },
  { name: 'Text Only University' },
]

function setReducedMotion(matches: boolean) {
  window.matchMedia = jest.fn().mockImplementation((query: string) => ({
    matches: query.includes('reduce') ? matches : false,
    media: query,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
  })) as any
}

// jsdom has no layout: give the track a size so the wrap logic has numbers.
function setupTrack(scrollLeft: number) {
  const track = screen.getByRole('list')
  Object.defineProperty(track, 'scrollWidth', {
    value: 1000,
    configurable: true,
  })
  Object.defineProperty(track, 'clientWidth', {
    value: 400,
    configurable: true,
  })
  track.scrollLeft = scrollLeft
  const scrollBy = jest.fn()
  const scrollTo = jest.fn()
  track.scrollBy = scrollBy as any
  track.scrollTo = scrollTo as any
  return { track, scrollBy, scrollTo }
}

function renderCarousel(interval = 1000) {
  return render(
    <>
      <h3 id="title">In use at</h3>
      <LogoCarousel items={items} labelledBy="title" interval={interval} />
    </>,
  )
}

describe('LogoCarousel', () => {
  beforeEach(() => {
    jest.useFakeTimers()
    setReducedMotion(false)
  })

  afterEach(() => {
    jest.useRealTimers()
  })

  it('renders a labelled carousel region with every item', () => {
    renderCarousel()
    const region = screen.getByRole('region', { name: 'In use at' })
    expect(region).toHaveAttribute('aria-roledescription', 'carousel')
    expect(screen.getAllByRole('listitem')).toHaveLength(3)
    expect(screen.getByText('Universität Hamburg')).toBeInTheDocument()
  })

  it('shows the logo for items that have one and the name as text otherwise', () => {
    const { container } = renderCarousel()
    const images = container.querySelectorAll('img')
    expect(images).toHaveLength(2)
    expect(images[0]).toHaveAttribute('src', '/institutions/hamburg.svg')
    // The visible name labels the tile, so the image itself is decorative.
    expect(images[0]).toHaveAttribute('alt', '')
    expect(screen.getAllByTestId('logo-plate')).toHaveLength(3)
  })

  it('gives a tile without a logo the same plate and caption as the others', () => {
    renderCarousel()
    const [logoTile, , textTile] = screen.getAllByRole('listitem')
    const structure = (tile: HTMLElement) =>
      Array.from(tile.firstElementChild!.children).map((el) => el.tagName)
    expect(structure(textTile)).toEqual(structure(logoTile))
    const names = screen.getAllByText('Text Only University')
    expect(names).toHaveLength(2)
    // The plate text repeats the caption, so screen readers hear the name once.
    expect(names[0]).toHaveAttribute('aria-hidden', 'true')
    expect(names[1]).not.toHaveAttribute('aria-hidden')
  })

  it('makes the track reachable by keyboard', () => {
    renderCarousel()
    expect(screen.getByRole('list')).toHaveAttribute('tabIndex', '0')
  })

  it('advances one step per interval', () => {
    renderCarousel()
    const { scrollBy } = setupTrack(0)
    act(() => {
      jest.advanceTimersByTime(1000)
    })
    expect(scrollBy).toHaveBeenCalledWith(
      expect.objectContaining({ behavior: 'smooth' }),
    )
  })

  it('wraps to the start after the last tile', () => {
    renderCarousel()
    const { scrollTo, scrollBy } = setupTrack(600)
    fireEvent.click(screen.getByRole('button', { name: 'Next logos' }))
    expect(scrollTo).toHaveBeenCalledWith({ left: 0, behavior: 'smooth' })
    expect(scrollBy).not.toHaveBeenCalled()
  })

  it('wraps to the end when going back from the first tile', () => {
    renderCarousel()
    const { scrollTo } = setupTrack(0)
    fireEvent.click(screen.getByRole('button', { name: 'Previous logos' }))
    expect(scrollTo).toHaveBeenCalledWith({ left: 600, behavior: 'smooth' })
  })

  it('pauses while hovered and resumes when the pointer leaves', () => {
    renderCarousel()
    const region = screen.getByTestId('logo-carousel')
    const { scrollBy } = setupTrack(0)
    fireEvent.mouseEnter(region)
    expect(region).toHaveAttribute('data-moving', 'false')
    act(() => {
      jest.advanceTimersByTime(3000)
    })
    expect(scrollBy).not.toHaveBeenCalled()
    fireEvent.mouseLeave(region)
    act(() => {
      jest.advanceTimersByTime(1000)
    })
    expect(scrollBy).toHaveBeenCalledTimes(1)
  })

  it('pauses while keyboard focus is inside', () => {
    renderCarousel()
    const region = screen.getByTestId('logo-carousel')
    const { scrollBy } = setupTrack(0)
    fireEvent.focus(screen.getByRole('list'))
    act(() => {
      jest.advanceTimersByTime(3000)
    })
    expect(scrollBy).not.toHaveBeenCalled()
    fireEvent.blur(screen.getByRole('list'), { relatedTarget: null })
    expect(region).toHaveAttribute('data-moving', 'true')
  })

  it('stops and restarts with the pause/play button', () => {
    renderCarousel()
    const { scrollBy } = setupTrack(0)
    fireEvent.click(
      screen.getByRole('button', { name: 'Pause automatic scrolling' }),
    )
    // Clicking moved focus into the carousel; leave it so only the button decides.
    fireEvent.blur(screen.getByTestId('logo-carousel'), { relatedTarget: null })
    act(() => {
      jest.advanceTimersByTime(3000)
    })
    expect(scrollBy).not.toHaveBeenCalled()
    fireEvent.click(
      screen.getByRole('button', { name: 'Start automatic scrolling' }),
    )
    fireEvent.blur(screen.getByTestId('logo-carousel'), { relatedTarget: null })
    act(() => {
      jest.advanceTimersByTime(1000)
    })
    expect(scrollBy).toHaveBeenCalledTimes(1)
  })

  it('does not move on its own when reduced motion is preferred', () => {
    setReducedMotion(true)
    renderCarousel()
    const { scrollBy } = setupTrack(0)
    expect(screen.getByTestId('logo-carousel')).toHaveAttribute(
      'data-moving',
      'false',
    )
    act(() => {
      jest.advanceTimersByTime(5000)
    })
    expect(scrollBy).not.toHaveBeenCalled()
    expect(
      screen.getByRole('button', { name: 'Start automatic scrolling' }),
    ).toBeInTheDocument()
    // Manual steps jump instead of animating.
    fireEvent.click(screen.getByRole('button', { name: 'Next logos' }))
    expect(scrollBy).toHaveBeenCalledWith(
      expect.objectContaining({ behavior: 'auto' }),
    )
  })

  it('does not step while the browser tab is hidden', () => {
    renderCarousel()
    const { scrollBy } = setupTrack(0)
    Object.defineProperty(document, 'hidden', {
      value: true,
      configurable: true,
    })
    try {
      act(() => {
        jest.advanceTimersByTime(3000)
      })
      expect(scrollBy).not.toHaveBeenCalled()
    } finally {
      Object.defineProperty(document, 'hidden', {
        value: false,
        configurable: true,
      })
    }
  })

  it('renders nothing without items', () => {
    const { container } = render(<LogoCarousel items={[]} labelledBy="x" />)
    expect(container).toBeEmptyDOMElement()
  })
})
