/**
 * @jest-environment jsdom
 *
 * ReviewBar and ReviewBadge: the shared look of every review (sticky bar,
 * state pill), one tone per state.
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import { REVIEW_TONES, ReviewBadge } from '../ReviewBadge'
import { ReviewBar } from '../ReviewBar'

describe('ReviewBar', () => {
  it('sticks to the top below the app header with a neutral tone by default', () => {
    render(
      <ReviewBar underAppHeader>
        <span>actions</span>
      </ReviewBar>,
    )
    const bar = screen.getByTestId('review-bar')
    expect(bar).toHaveAttribute('data-position', 'top')
    expect(bar.className).toContain('sticky')
    expect(bar.className).toContain('top-14')
    expect(bar.className).toContain('bg-white/95')
    expect(screen.getByText('actions')).toBeInTheDocument()
  })

  it('sits at the bottom of its scroll area and takes the tone of its state', () => {
    render(
      <ReviewBar position="bottom" tone="refused" testId="sheet-bar">
        x
      </ReviewBar>,
    )
    const bar = screen.getByTestId('sheet-bar')
    expect(bar).toHaveAttribute('data-position', 'bottom')
    expect(bar.className).toContain('bottom-2')
    expect(bar.className).toContain('bg-red-50')
    expect(bar.className).toContain('dark:bg-red-950')
  })

  it('stops at the top of a dialog that scrolls on its own', () => {
    render(<ReviewBar tone="done">x</ReviewBar>)
    const bar = screen.getByTestId('review-bar')
    expect(bar.className).toContain('top-0')
    expect(bar.className).toContain('bg-emerald-50')
  })
})

describe('ReviewBadge', () => {
  it.each(REVIEW_TONES)('marks the %s tone', (tone) => {
    render(
      <ReviewBadge tone={tone} testId={`badge-${tone}`}>
        {tone}
      </ReviewBadge>,
    )
    expect(screen.getByTestId(`badge-${tone}`)).toHaveAttribute(
      'data-tone',
      tone,
    )
  })
})
