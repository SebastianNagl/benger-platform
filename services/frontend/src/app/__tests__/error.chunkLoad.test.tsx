/**
 * @jest-environment jsdom
 *
 * A ChunkLoadError after a deploy (a chunk of the page's build is gone)
 * reaches the error boundaries. Instead of the error card they show a short
 * notice, save the pending drafts and reload once; when the reload guard
 * refuses (the chunk failed again right after a reload), the card shows.
 */
import '@/test-utils/locationMock'

import { GlobalErrorBoundary } from '@/components/shared/GlobalErrorBoundary'
import { RELOAD_MARK_KEY } from '@/lib/deploy/chunkLoadRecovery'
import { registerPendingDraftFlush } from '@/lib/labeling/pendingDraftFlush'
import { render, screen, waitFor } from '@testing-library/react'
import React from 'react'
import GlobalError from '../error'

jest.mock('@/contexts/I18nContext', () => ({
  useI18n: () => ({
    t: (key: string) =>
      (
        ({
          'errors.global.title': 'Something went wrong',
          'errors.global.updating': 'Loading the new version of the app…',
          'errors.global.applicationError': 'Application Error',
        }) as Record<string, string>
      )[key] || key,
    locale: 'en',
  }),
}))
jest.mock('@/lib/bugReport/recorder', () => ({ recordError: jest.fn() }))
jest.mock('@/lib/featureFlags', () => ({
  getFeatureFlag: () => false,
  useFeatureFlag: () => false,
}))
jest.mock('@/lib/utils/subdomain', () => ({
  isStudentLockedHost: () => false,
}))
const { recordError } = jest.requireMock('@/lib/bugReport/recorder')

const chunkError = () =>
  Object.assign(
    new Error('Failed to load chunk /_next/static/chunks/0a1b2c.js'),
    { name: 'ChunkLoadError' },
  )

describe('error boundaries and a chunk that no longer loads', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    global.fetch = jest.fn().mockResolvedValue({ ok: true, status: 200 })
    jest.spyOn(console, 'error').mockImplementation(() => {})
    jest.spyOn(window.location, 'reload').mockImplementation(() => {})
    recordError.mockClear()
  })

  afterEach(() => {
    jest.restoreAllMocks()
  })

  it('segment boundary: notice, draft flush, one reload, no crash report', async () => {
    const flush = jest.fn()
    const unregister = registerPendingDraftFlush(flush)
    try {
      render(<GlobalError error={chunkError()} reset={jest.fn()} />)

      expect(screen.getByTestId('chunk-reload-notice')).toHaveTextContent(
        'Loading the new version of the app…',
      )
      expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
      await waitFor(() =>
        expect(window.location.reload).toHaveBeenCalledTimes(1),
      )
      expect(flush).toHaveBeenCalled()
      expect(recordError).not.toHaveBeenCalled()
    } finally {
      unregister()
    }
  })

  it('segment boundary: shows the card when the guard refuses a second reload', async () => {
    window.sessionStorage.setItem(RELOAD_MARK_KEY, String(Date.now()))

    render(<GlobalError error={chunkError()} reset={jest.fn()} />)

    expect(await screen.findByText('Something went wrong')).toBeInTheDocument()
    expect(window.location.reload).not.toHaveBeenCalled()
    expect(recordError).toHaveBeenCalled()
  })

  it('segment boundary: an ordinary error shows the card at once', () => {
    render(<GlobalError error={new Error('boom')} reset={jest.fn()} />)

    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    expect(global.fetch).not.toHaveBeenCalled()
  })

  it('root boundary: reloads instead of the crash card', async () => {
    const Throw = () => {
      throw chunkError()
    }
    render(
      <GlobalErrorBoundary>
        <Throw />
      </GlobalErrorBoundary>,
    )

    expect(screen.getByTestId('chunk-reload-notice')).toBeInTheDocument()
    await waitFor(() => expect(window.location.reload).toHaveBeenCalledTimes(1))
    expect(recordError).not.toHaveBeenCalled()
  })
})
