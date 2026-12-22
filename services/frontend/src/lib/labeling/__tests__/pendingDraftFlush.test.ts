/**
 * @jest-environment jsdom
 */
import {
  flushPendingDrafts,
  registerPendingDraftFlush,
} from '../pendingDraftFlush'

describe('pendingDraftFlush', () => {
  const unregister: Array<() => void> = []
  afterEach(() => {
    unregister.splice(0).forEach((fn) => fn())
    jest.useRealTimers()
  })

  it('runs the flushes one after the other, in registration order', async () => {
    const order: string[] = []
    unregister.push(
      registerPendingDraftFlush(() => {
        order.push('editor')
      }),
      registerPendingDraftFlush(async () => {
        await Promise.resolve()
        order.push('server')
      }),
    )

    await flushPendingDrafts()

    expect(order).toEqual(['editor', 'server'])
  })

  it('goes on past a failing flush and never rejects', async () => {
    const after = jest.fn()
    unregister.push(
      registerPendingDraftFlush(() => {
        throw new Error('storage full')
      }),
      registerPendingDraftFlush(after),
    )

    await expect(flushPendingDrafts()).resolves.toBeUndefined()
    expect(after).toHaveBeenCalled()
  })

  it('gives up waiting after the timeout', async () => {
    jest.useFakeTimers()
    unregister.push(registerPendingDraftFlush(() => new Promise(() => {})))

    const done = jest.fn()
    flushPendingDrafts(3000).then(done)
    await jest.advanceTimersByTimeAsync(2999)
    expect(done).not.toHaveBeenCalled()
    await jest.advanceTimersByTimeAsync(1)
    expect(done).toHaveBeenCalled()
  })

  it('no longer runs a flush once it is unregistered', async () => {
    const flush = jest.fn()
    registerPendingDraftFlush(flush)()

    await flushPendingDrafts()

    expect(flush).not.toHaveBeenCalled()
  })
})
