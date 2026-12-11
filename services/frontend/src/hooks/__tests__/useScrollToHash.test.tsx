/**
 * @jest-environment jsdom
 */

import { render } from '@testing-library/react'

import { useScrollToHash } from '../useScrollToHash'

function Page({ ids, contentKey }: { ids: string[]; contentKey?: unknown }) {
  useScrollToHash(contentKey)
  return (
    <>
      {ids.map((id) => (
        <h2 key={id} id={id}>
          {id}
        </h2>
      ))}
    </>
  )
}

describe('useScrollToHash', () => {
  const scrollIntoView = jest.fn()

  beforeEach(() => {
    scrollIntoView.mockClear()
    Element.prototype.scrollIntoView = scrollIntoView
  })

  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it('scrolls to the element named by the hash once it is rendered', () => {
    window.history.replaceState(null, '', '/architecture#workers')
    render(<Page ids={['overview', 'workers']} />)
    expect(scrollIntoView).toHaveBeenCalledTimes(1)
    expect(scrollIntoView.mock.contexts[0]).toHaveProperty('id', 'workers')
  })

  it('waits for content that renders later, then scrolls only once', () => {
    window.history.replaceState(null, '', '/how-to#late-guide')
    const { rerender } = render(<Page ids={[]} contentKey={0} />)
    expect(scrollIntoView).not.toHaveBeenCalled()
    rerender(<Page ids={['late-guide']} contentKey={1} />)
    expect(scrollIntoView).toHaveBeenCalledTimes(1)
    rerender(<Page ids={['late-guide']} contentKey={2} />)
    expect(scrollIntoView).toHaveBeenCalledTimes(1)
  })

  it('does nothing without a hash', () => {
    render(<Page ids={['overview']} />)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })
})
