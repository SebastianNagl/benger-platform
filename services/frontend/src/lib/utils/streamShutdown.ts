/**
 * Ending the proxied event streams when the frontend server shuts down.
 *
 * On SIGTERM the Next.js server stops listening and then waits for every
 * open response to finish (next/dist/server/lib/start-server.js). The
 * notification and evaluation streams it proxies never finish on their own,
 * so a frontend pod being replaced in a deploy stayed up for its whole
 * termination grace period (30 s) and was SIGKILLed, which cut the streams
 * off with a connection reset. Now every proxied stream registers here, and
 * SIGTERM ends each one cleanly with a `retry:` hint: the browser's
 * EventSource reconnects a second later, through a pod that stays.
 *
 * The streams answer with `Connection: close` (STREAM_CONNECTION_HEADER), so
 * the socket closes with the stream instead of idling in keep-alive until the
 * server's keep-alive timeout, which the shutdown would wait for as well.
 */

/** Reconnect delay the browser gets when the server ends its stream. */
export const SHUTDOWN_RETRY_MS = 1000

/** The event-stream frame that ends a stream on shutdown. */
export const SHUTDOWN_RETRY_FRAME = `retry: ${SHUTDOWN_RETRY_MS}\n\n`

/** Header for proxied event streams; see the module comment. */
export const STREAM_CONNECTION_HEADER = { Connection: 'close' } as const

const endings = new Set<() => void>()
let shuttingDown = false
let installed = false

function install(): void {
  if (installed || typeof process === 'undefined' || !process.on) return
  installed = true
  process.on('SIGTERM', endStreamsForShutdown)
  process.on('SIGINT', endStreamsForShutdown)
}

/**
 * Register `end`, which ends one open stream, to run when the server shuts
 * down. Returns the function that removes it once the stream ended by
 * itself. A stream registered while the server already shuts down is ended
 * right away.
 */
export function onServerShutdown(end: () => void): () => void {
  install()
  if (shuttingDown) {
    end()
    return () => {}
  }
  endings.add(end)
  return () => {
    endings.delete(end)
  }
}

/** End every registered stream (the SIGTERM and SIGINT handler). */
export function endStreamsForShutdown(): void {
  shuttingDown = true
  for (const end of [...endings]) {
    endings.delete(end)
    try {
      end()
    } catch {
      // One stream that cannot be ended must not keep the others open.
    }
  }
}

/** Forget the shutdown state between tests. */
export function resetStreamShutdownForTests(): void {
  shuttingDown = false
  endings.clear()
}

function cancelQuietly(reader: ReadableStreamDefaultReader<Uint8Array>): void {
  try {
    reader.cancel?.().catch(() => {})
  } catch {
    // Released or errored already.
  }
}

/**
 * A stream that forwards `upstream`, after `prefix` if given, and on server
 * shutdown sends SHUTDOWN_RETRY_FRAME, closes and calls `abort` (which
 * should cancel the upstream request). `isExpectedError` tells read errors
 * that are part of a stream's life (an aborted or timed-out upstream) from
 * faults worth logging.
 */
export function shutdownAwareStream(
  upstream: ReadableStream<Uint8Array>,
  options: {
    prefix?: Uint8Array
    abort: () => void
    isExpectedError?: (error: unknown) => boolean
    label: string
  },
): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  const reader = upstream.getReader()
  let closed = false
  let unregister: () => void = () => {}

  return new ReadableStream<Uint8Array>({
    async start(controller) {
      const close = () => {
        if (closed) return
        closed = true
        unregister()
        try {
          controller.close()
        } catch {
          // Already closed by a client disconnect.
        }
      }
      unregister = onServerShutdown(() => {
        if (closed) return
        try {
          controller.enqueue(encoder.encode(SHUTDOWN_RETRY_FRAME))
        } catch {
          // The client went away first.
        }
        close()
        options.abort()
        cancelQuietly(reader)
      })
      if (options.prefix) controller.enqueue(options.prefix)
      try {
        while (!closed) {
          const { done, value } = await reader.read()
          if (done || closed) break
          controller.enqueue(value)
        }
      } catch (error) {
        if (!closed && !options.isExpectedError?.(error)) {
          console.error(`${options.label} stream error:`, error)
        }
      } finally {
        close()
      }
    },
    cancel() {
      closed = true
      unregister()
      options.abort()
      cancelQuietly(reader)
    },
  })
}
