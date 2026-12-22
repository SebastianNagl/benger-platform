/**
 * @jest-environment node
 */
import {
  endStreamsForShutdown,
  onServerShutdown,
  resetStreamShutdownForTests,
} from '../streamShutdown'

describe('streamShutdown', () => {
  afterEach(() => resetStreamShutdownForTests())

  it('ends every registered stream once, and none that ended by itself', () => {
    const open = jest.fn()
    const finished = jest.fn()
    onServerShutdown(open)
    onServerShutdown(finished)()

    endStreamsForShutdown()
    endStreamsForShutdown()

    expect(open).toHaveBeenCalledTimes(1)
    expect(finished).not.toHaveBeenCalled()
  })

  it('ends a stream opened during the shutdown right away', () => {
    endStreamsForShutdown()
    const late = jest.fn()

    onServerShutdown(late)

    expect(late).toHaveBeenCalledTimes(1)
  })

  it('goes on past a stream that cannot be ended', () => {
    const next = jest.fn()
    onServerShutdown(() => {
      throw new Error('already gone')
    })
    onServerShutdown(next)

    endStreamsForShutdown()

    expect(next).toHaveBeenCalled()
  })
})
