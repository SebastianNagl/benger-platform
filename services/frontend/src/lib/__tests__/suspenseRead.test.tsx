/**
 * @jest-environment jsdom
 *
 * useSuspenseRead: a component that reads its data this way renders once,
 * with the data, instead of first without it; a later visit is served from
 * the cache and read again after mount; a dropped read is read anew.
 */
import '@testing-library/jest-dom'
import { act, render, screen, type RenderResult } from '@testing-library/react'
import { Suspense } from 'react'

import {
  dropSuspenseReads,
  preloadSuspenseRead,
  useSuspenseRead,
} from '@/lib/suspenseRead'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

/** Renders inside an awaited act: React retries a render that suspended on
 *  a read only then (a plain render's act is not awaited). */
async function renderNow(ui: React.ReactElement): Promise<RenderResult> {
  let result!: RenderResult
  await act(async () => {
    result = render(ui)
  })
  return result
}

const frames: string[] = []

function Count({ read }: { read: () => Promise<number> }) {
  const value = useSuspenseRead('test:count', read)
  frames.push(`count ${value}`)
  return <p data-testid="count">{value}</p>
}

function Fallback() {
  frames.push('fallback')
  return <p data-testid="fallback" />
}

function renderCount(read: () => Promise<number>) {
  return renderNow(
    <Suspense fallback={<Fallback />}>
      <Count read={read} />
    </Suspense>,
  )
}

beforeEach(() => {
  dropSuspenseReads()
  frames.length = 0
  jest.useRealTimers()
})

it('renders only once the read answered, with its value', async () => {
  const answer = deferred<number>()
  const read = jest.fn(() => answer.promise)
  await renderCount(read)
  expect(screen.getByTestId('fallback')).toBeInTheDocument()
  expect(frames).not.toContain('count undefined')
  await act(async () => answer.resolve(3))
  expect(screen.getByTestId('count')).toHaveTextContent('3')
  // The wait, then the value: no frame of the component without it.
  expect(frames.filter((f) => f !== 'fallback')).toEqual(
    frames.filter((f) => f.startsWith('count')).map(() => 'count 3'),
  )
  expect(read).toHaveBeenCalledTimes(1)
})

it('serves the next visit from the cache at once', async () => {
  const read = jest.fn(() => Promise.resolve(5))
  const first = await renderCount(read)
  expect(await screen.findByTestId('count')).toHaveTextContent('5')
  first.unmount()
  frames.length = 0

  await renderCount(read)
  // At once, without a fallback frame.
  expect(screen.getByTestId('count')).toHaveTextContent('5')
  expect(frames).not.toContain('fallback')
  // Read moments ago: not read again.
  expect(read).toHaveBeenCalledTimes(1)
})

it('reads an older cached value again after mount and shows a changed answer', async () => {
  const now = jest.spyOn(Date, 'now')
  now.mockReturnValue(1_000_000)
  const read = jest.fn(() => Promise.resolve(5))
  const first = await renderCount(read)
  expect(await screen.findByTestId('count')).toHaveTextContent('5')
  first.unmount()

  // A later visit: the cached 5 shows first, the new answer replaces it.
  now.mockReturnValue(1_000_000 + 60_000)
  read.mockImplementation(() => Promise.resolve(2))
  frames.length = 0
  await renderCount(read)
  expect(screen.getByTestId('count')).toHaveTextContent('2')
  expect(frames).toEqual(['count 5', 'count 2'])
  expect(read).toHaveBeenCalledTimes(2)
  now.mockRestore()
})

it('keeps the frame when the answer read again is the same', async () => {
  const now = jest.spyOn(Date, 'now')
  now.mockReturnValue(1_000_000)
  const read = jest.fn(() => Promise.resolve(5))
  const first = await renderCount(read)
  await screen.findByTestId('count')
  first.unmount()

  now.mockReturnValue(1_000_000 + 60_000)
  frames.length = 0
  await renderCount(read)
  await act(async () => {})
  expect(read).toHaveBeenCalledTimes(2)
  // One render for the mount, none for the unchanged answer.
  expect(frames).toEqual(['count 5'])
  now.mockRestore()
})

it('waits for a new answer after the read was dropped', async () => {
  const read = jest.fn(() => Promise.resolve(5))
  const first = await renderCount(read)
  await screen.findByTestId('count')
  first.unmount()

  dropSuspenseReads('test:')
  const answer = deferred<number>()
  read.mockImplementation(() => answer.promise)
  await renderCount(read)
  // No old value first: the fallback until the new answer.
  expect(screen.getByTestId('fallback')).toBeInTheDocument()
  await act(async () => answer.resolve(0))
  expect(screen.getByTestId('count')).toHaveTextContent('0')
})

it('drops only the reads under the given prefix', async () => {
  const other = jest.fn(() => Promise.resolve(1))
  preloadSuspenseRead('other:count', other)
  const read = jest.fn(() => Promise.resolve(5))
  preloadSuspenseRead('test:count', read)
  dropSuspenseReads('test:')
  preloadSuspenseRead('other:count', other)
  preloadSuspenseRead('test:count', read)
  expect(other).toHaveBeenCalledTimes(1)
  expect(read).toHaveBeenCalledTimes(2)
})

it('a preload starts the read the component then uses', async () => {
  const read = jest.fn(() => Promise.resolve(7))
  preloadSuspenseRead('test:count', read)
  expect(read).toHaveBeenCalledTimes(1)
  await renderCount(read)
  expect(await screen.findByTestId('count')).toHaveTextContent('7')
  expect(read).toHaveBeenCalledTimes(1)
})
