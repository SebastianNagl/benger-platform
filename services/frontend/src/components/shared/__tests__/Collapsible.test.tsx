import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { Collapsible } from '../Collapsible'

describe('Collapsible', () => {
  it('starts closed and opens and closes from its title', () => {
    render(
      <Collapsible title="Beschreibung" data-testid="section">
        <p>Body</p>
      </Collapsible>,
    )
    const toggle = screen.getByTestId('section-toggle')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Body')).not.toBeInTheDocument()
    expect(screen.getByTestId('section')).toHaveAttribute('data-open', 'false')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Body')).toBeInTheDocument()
    const body = document.getElementById(
      toggle.getAttribute('aria-controls') as string,
    )
    expect(body).not.toBeNull()
    expect(body).not.toHaveAttribute('hidden')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Body')).not.toBeInTheDocument()
  })

  it('names the toggle by its title and shows the badge and description', () => {
    render(
      <Collapsible title="Zuweisungsmodus" badge="Offen" description="Hint">
        <p>Body</p>
      </Collapsible>,
    )
    expect(
      screen.getByRole('button', { name: /Zuweisungsmodus/ }),
    ).toBeInTheDocument()
    expect(screen.getByText('Offen')).toBeInTheDocument()
    expect(screen.getByText('Hint')).toBeInTheDocument()
  })

  it('has no frame of its own', () => {
    render(
      <Collapsible title="Title" data-testid="section">
        <p>Body</p>
      </Collapsible>,
    )
    expect(screen.getByTestId('section').className).not.toMatch(/border/)
  })

  it('opens when defaultOpen turns true later, and never closes from it', () => {
    function Harness() {
      const [restored, setRestored] = useState(false)
      return (
        <>
          <button type="button" onClick={() => setRestored((v) => !v)}>
            restore
          </button>
          <Collapsible title="Title" defaultOpen={restored} data-testid="s">
            <p>Body</p>
          </Collapsible>
        </>
      )
    }
    render(<Harness />)
    expect(screen.queryByText('Body')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('restore'))
    expect(screen.getByText('Body')).toBeInTheDocument()
    fireEvent.click(screen.getByText('restore'))
    expect(screen.getByText('Body')).toBeInTheDocument()
  })

  it('follows a controlled open state', () => {
    const onOpenChange = jest.fn()
    const { rerender } = render(
      <Collapsible title="Title" open={false} onOpenChange={onOpenChange}>
        <p>Body</p>
      </Collapsible>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Title' }))
    expect(onOpenChange).toHaveBeenCalledWith(true)
    // The parent did not change `open`, so the section stays closed.
    expect(screen.queryByText('Body')).not.toBeInTheDocument()

    rerender(
      <Collapsible title="Title" open onOpenChange={onOpenChange}>
        <p>Body</p>
      </Collapsible>,
    )
    expect(screen.getByText('Body')).toBeInTheDocument()
  })
})
