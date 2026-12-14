import { fireEvent, render, screen } from '@testing-library/react'
import { ExpandableText, isLongText } from '../ExpandableText'

describe('ExpandableText', () => {
  it('shows a short text in full without a toggle', () => {
    render(<ExpandableText text="Kurz." data-testid="answer" />)
    expect(screen.getByText('Kurz.')).toBeInTheDocument()
    expect(screen.getByTestId('answer')).toHaveAttribute(
      'data-clamped',
      'false',
    )
    expect(screen.queryByTestId('answer-toggle')).not.toBeInTheDocument()
  })

  it('starts a long text clamped and opens and closes it in place', () => {
    const long = 'Der Verweis war rechtmäßig. '.repeat(200)
    render(<ExpandableText text={long} data-testid="answer" />)
    const block = screen.getByTestId('answer')
    const toggle = screen.getByTestId('answer-toggle')
    // The whole text is in the page; only its height is clamped.
    expect(block).toHaveTextContent(long.trim())
    expect(block).toHaveAttribute('data-clamped', 'true')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveTextContent('common.showMore')

    fireEvent.click(toggle)
    expect(block).toHaveAttribute('data-clamped', 'false')
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(toggle).toHaveTextContent('common.showLess')

    fireEvent.click(toggle)
    expect(block).toHaveAttribute('data-clamped', 'true')
  })

  it('counts lines as well as characters', () => {
    expect(isLongText('a\n'.repeat(20))).toBe(true)
    expect(isLongText('a'.repeat(601))).toBe(true)
    expect(isLongText('a'.repeat(600))).toBe(false)
    expect(isLongText('kurz', 3)).toBe(true)
  })

  it('renders its children in place of the text', () => {
    render(
      <ExpandableText text="x">
        <pre>formatted</pre>
      </ExpandableText>,
    )
    expect(screen.getByText('formatted').tagName).toBe('PRE')
  })
})
