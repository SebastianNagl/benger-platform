/**
 * @jest-environment jsdom
 *
 * A chunk of an older build that no longer loads after a deploy saves the
 * pending drafts and reloads the page once; a second failure within the
 * guard period, a missing sessionStorage or an unreachable server leave the
 * page as it is, so the reload can never loop.
 */
import '@/test-utils/locationMock'

type Recovery = typeof import('../chunkLoadRecovery')
type Flush = typeof import('@/lib/labeling/pendingDraftFlush')

function load(): { recovery: Recovery; flush: Flush } {
  let recovery!: Recovery
  let flush!: Flush
  jest.isolateModules(() => {
    flush = require('@/lib/labeling/pendingDraftFlush')
    recovery = require('../chunkLoadRecovery')
  })
  return { recovery, flush }
}

const turbopackChunkError = () =>
  Object.assign(
    new Error(
      'Failed to load chunk /_next/static/chunks/0a1b2c.js from module 1234',
    ),
    { name: 'ChunkLoadError' },
  )

describe('chunkLoadRecovery', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    global.fetch = jest.fn().mockResolvedValue({ ok: true, status: 200 })
    jest.spyOn(window.location, 'reload').mockImplementation(() => {})
  })

  afterEach(() => {
    jest.restoreAllMocks()
  })

  describe('isChunkLoadError', () => {
    it.each([
      ['Turbopack', turbopackChunkError()],
      [
        'webpack',
        Object.assign(new Error('Loading chunk 42 failed.'), {
          name: 'ChunkLoadError',
        }),
      ],
      [
        'webpack CSS',
        new Error('Loading CSS chunk app-layout failed. (/_next/x.css)'),
      ],
      [
        'Chromium import()',
        new TypeError(
          'Failed to fetch dynamically imported module: https://x/_next/a.js',
        ),
      ],
      [
        'Firefox import()',
        new TypeError('error loading dynamically imported module'),
      ],
      ['Safari import()', new TypeError('Importing a module script failed.')],
    ])('recognises a %s chunk failure', (_label, error) => {
      const { recovery } = load()
      expect(recovery.isChunkLoadError(error)).toBe(true)
    })

    it.each([
      ['an ordinary error', new Error('Cannot read properties of undefined')],
      ['a network error of a request', new TypeError('Failed to fetch')],
      ['a string', 'Failed to load chunk'],
      ['nothing', undefined],
    ])('does not take %s for one', (_label, error) => {
      const { recovery } = load()
      expect(recovery.isChunkLoadError(error)).toBe(false)
    })
  })

  it('flushes pending drafts first, then reloads once', async () => {
    const { recovery, flush } = load()
    const order: string[] = []
    flush.registerPendingDraftFlush(() => {
      order.push('flush')
    })
    ;(window.location.reload as jest.Mock).mockImplementation(() =>
      order.push('reload'),
    )

    await expect(recovery.recoverFromChunkLoadError()).resolves.toBe(true)

    expect(order).toEqual(['flush', 'reload'])
    expect(window.sessionStorage.getItem(recovery.RELOAD_MARK_KEY)).toEqual(
      expect.stringMatching(/^\d+$/),
    )
    expect(global.fetch).toHaveBeenCalledWith(
      '/api/health',
      expect.objectContaining({ cache: 'no-store' }),
    )
  })

  it('does not reload again after a reload (no loop)', async () => {
    // The page as it comes back from the reload: a fresh module instance,
    // the same tab's sessionStorage.
    const first = load()
    await first.recovery.recoverFromChunkLoadError()
    expect(window.location.reload).toHaveBeenCalledTimes(1)

    const afterReload = load()
    const flushed = jest.fn()
    afterReload.flush.registerPendingDraftFlush(flushed)

    await expect(
      afterReload.recovery.recoverFromChunkLoadError(),
    ).resolves.toBe(false)

    expect(window.location.reload).toHaveBeenCalledTimes(1)
    // The text is saved even when the page stays.
    expect(flushed).toHaveBeenCalled()
  })

  it('allows the next reload once the guard period is over', async () => {
    const { recovery } = load()
    window.sessionStorage.setItem(
      recovery.RELOAD_MARK_KEY,
      String(Date.now() - recovery.RELOAD_GUARD_MS - 1),
    )

    await expect(recovery.recoverFromChunkLoadError()).resolves.toBe(true)
    expect(window.location.reload).toHaveBeenCalledTimes(1)
  })

  it('shares one attempt between concurrent failures', async () => {
    const { recovery } = load()

    await Promise.all([
      recovery.recoverFromChunkLoadError(),
      recovery.recoverFromChunkLoadError(),
    ])

    expect(window.location.reload).toHaveBeenCalledTimes(1)
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('stays on the page while the server does not answer', async () => {
    const { recovery } = load()
    ;(global.fetch as jest.Mock).mockRejectedValue(new TypeError('offline'))

    await expect(recovery.recoverFromChunkLoadError()).resolves.toBe(false)

    expect(window.location.reload).not.toHaveBeenCalled()
    // No mark, so the reload happens once the server is back.
    expect(window.sessionStorage.getItem(recovery.RELOAD_MARK_KEY)).toBeNull()
  })

  it('never reloads without sessionStorage (no guard, no reload)', async () => {
    const { recovery } = load()
    jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })

    await expect(recovery.recoverFromChunkLoadError()).resolves.toBe(false)
    expect(window.location.reload).not.toHaveBeenCalled()
  })

  it('recovers an unhandled rejection of a failed dynamic import', async () => {
    const { recovery } = load()
    const uninstall = recovery.installChunkLoadRecovery()
    try {
      const event = new Event('unhandledrejection') as PromiseRejectionEvent
      Object.defineProperty(event, 'reason', { value: turbopackChunkError() })
      window.dispatchEvent(event)
      // Let the flush, the health check and the reload run.
      await new Promise((resolve) => setTimeout(resolve, 0))
      await new Promise((resolve) => setTimeout(resolve, 0))

      expect(window.location.reload).toHaveBeenCalledTimes(1)
    } finally {
      uninstall()
    }
  })

  it('ignores other unhandled rejections', async () => {
    const { recovery } = load()
    const uninstall = recovery.installChunkLoadRecovery()
    try {
      const event = new Event('unhandledrejection') as PromiseRejectionEvent
      Object.defineProperty(event, 'reason', { value: new Error('boom') })
      window.dispatchEvent(event)
      await new Promise((resolve) => setTimeout(resolve, 0))

      expect(window.location.reload).not.toHaveBeenCalled()
      expect(global.fetch).not.toHaveBeenCalled()
    } finally {
      uninstall()
    }
  })
})
