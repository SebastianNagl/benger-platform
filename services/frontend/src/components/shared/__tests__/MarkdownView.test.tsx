/**
 * @jest-environment jsdom
 *
 * MarkdownView: GFM Markdown with the inline marks of the rich-text editors,
 * sanitized.
 */
import '@testing-library/jest-dom'
import { render, screen } from '@testing-library/react'

import { MarkdownView } from '../MarkdownView'

describe('MarkdownView', () => {
  it('renders GFM tables and emphasis', () => {
    render(
      <MarkdownView
        markdown={'**Fehler**\n\n| a | b |\n|---|---|\n| 1 | 2 |'}
      />,
    )
    const view = screen.getByTestId('markdown-view')
    expect(view.querySelector('strong')).toHaveTextContent('Fehler')
    expect(view.querySelector('table td')).toHaveTextContent('1')
  })

  it('keeps underline and known highlight marks, drops scripts and handlers', () => {
    render(
      <MarkdownView
        data-testid="md"
        markdown={
          'A <u>line</u> and <mark data-color="green">mark</mark> <img src="x" onerror="alert(1)"> <script>alert(1)</script>'
        }
      />,
    )
    const view = screen.getByTestId('md')
    expect(view.querySelector('u')).toHaveTextContent('line')
    expect(view.querySelector('mark')).toHaveAttribute('data-color', 'green')
    expect(view.querySelector('script')).toBeNull()
    expect(view.innerHTML).not.toContain('onerror')
  })

  it('reads French quotation marks typed as << >> as text', () => {
    render(<MarkdownView markdown={'<<citation>>'} />)
    expect(screen.getByTestId('markdown-view')).toHaveTextContent(
      '<<citation>>',
    )
  })
})
