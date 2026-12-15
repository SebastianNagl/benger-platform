import { fireEvent, render, screen } from '@testing-library/react'
import { ShowAllToggle } from '../ShowAllToggle'

describe('ShowAllToggle', () => {
  const props = {
    total: 7,
    controls: 'some-list',
    showAllLabel: 'Alle anzeigen',
    showLessLabel: 'Weniger anzeigen',
  }

  it('offers to show all entries with their count while collapsed', () => {
    render(<ShowAllToggle {...props} expanded={false} onToggle={() => {}} />)
    const button = screen.getByRole('button', { name: 'Alle anzeigen (7)' })
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(button).toHaveAttribute('aria-controls', 'some-list')
  })

  it('offers to show fewer entries while expanded', () => {
    render(<ShowAllToggle {...props} expanded onToggle={() => {}} />)
    const button = screen.getByRole('button', { name: 'Weniger anzeigen' })
    expect(button).toHaveAttribute('aria-expanded', 'true')
  })

  it('calls onToggle when clicked', () => {
    const onToggle = jest.fn()
    render(<ShowAllToggle {...props} expanded={false} onToggle={onToggle} />)
    fireEvent.click(screen.getByRole('button'))
    expect(onToggle).toHaveBeenCalledTimes(1)
  })
})
