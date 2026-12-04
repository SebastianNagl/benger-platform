/**
 * @jest-environment jsdom
 */
import { render, screen } from '@testing-library/react'
import { createRef } from 'react'

import { FloatingPanel } from '../FloatingPanel'

describe('FloatingPanel', () => {
  it('has the select list look and takes position classes and props', () => {
    const ref = createRef<HTMLDivElement>()
    render(
      <FloatingPanel
        ref={ref}
        className="absolute right-0 w-60"
        data-testid="panel"
        role="menu"
      >
        <span>Item</span>
      </FloatingPanel>,
    )
    const panel = screen.getByTestId('panel')
    expect(panel).toBe(ref.current)
    expect(panel).toHaveAttribute('role', 'menu')
    expect(panel).toHaveTextContent('Item')
    for (const cls of [
      'rounded-lg',
      'bg-white',
      'shadow-lg',
      'ring-1',
      'ring-black/5',
      'dark:bg-zinc-800',
      'absolute',
      'w-60',
    ]) {
      expect(panel).toHaveClass(cls)
    }
    expect(panel.className).not.toMatch(/(^|\s)border(\s|$)/)
  })
})
