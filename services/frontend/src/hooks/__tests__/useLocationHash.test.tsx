/**
 * @jest-environment jsdom
 */

import '@testing-library/jest-dom'
import { act, render, screen } from '@testing-library/react'

import { useLocationHash } from '../useLocationHash'

function Probe() {
  return <span data-testid="hash">{useLocationHash()}</span>
}

describe('useLocationHash', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it('reads the hash after mount, without the "#"', () => {
    window.history.replaceState(null, '', '/projects/p1#access-window')
    render(<Probe />)
    expect(screen.getByTestId('hash')).toHaveTextContent('access-window')
  })

  it('is empty without a hash', () => {
    render(<Probe />)
    expect(screen.getByTestId('hash').textContent).toBe('')
  })

  it('follows a later hash change', () => {
    render(<Probe />)
    act(() => {
      window.history.replaceState(null, '', '/projects/p1#task-schedule-t1')
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    expect(screen.getByTestId('hash')).toHaveTextContent('task-schedule-t1')
  })

  it('decodes percent-escapes and keeps an invalid one raw', () => {
    window.history.replaceState(null, '', '/x#h%C3%B6he')
    const { unmount } = render(<Probe />)
    expect(screen.getByTestId('hash')).toHaveTextContent('höhe')
    unmount()
    window.history.replaceState(null, '', '/x#%E0')
    render(<Probe />)
    expect(screen.getByTestId('hash')).toHaveTextContent('%E0')
  })
})
