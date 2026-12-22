import { registerPendingDraftFlush } from '@/lib/labeling/pendingDraftFlush'
import type { Node } from '@milkdown/prose/model'
import { Plugin } from '@milkdown/prose/state'
import { flushSync } from 'react-dom'

/** Typing is published at most this often; serializing a long answer per keystroke lags. */
export const MARKDOWN_PUBLISH_DELAY_MS = 200

const unpublished = new Set<() => void>()

/** Publish every mounted editor's unpublished changes now and render them. */
function flushMarkdownChanges(): void {
  if (unpublished.size === 0) return
  flushSync(() => {
    for (const publish of [...unpublished]) publish()
  })
}

// A reload the app starts itself (after a deploy) publishes the debounced
// typing first, into the editors' localStorage drafts.
registerPendingDraftFlush(flushMarkdownChanges)

/** Keys that can trigger a save, submit, close or navigation from inside the editor. */
function isCommandKey(event: KeyboardEvent): boolean {
  return (
    event.ctrlKey || event.metaKey || event.altKey || event.key === 'Escape'
  )
}

/**
 * Publish document changes debounced while typing, and immediately when the
 * editor loses focus, anything is pressed with the mouse (toolbar buttons keep
 * the focus), a command key is pressed, the page is hidden or the editor is
 * destroyed.
 */
export function markdownChangePlugin(
  serialize: (doc: Node) => string,
  onChange: (markdown: string) => void,
  delayMs = MARKDOWN_PUBLISH_DELAY_MS,
): Plugin {
  return new Plugin({
    view: (view) => {
      let timer: ReturnType<typeof setTimeout> | undefined
      const publish = () => {
        clearTimeout(timer)
        timer = undefined
        if (!unpublished.delete(publish)) return
        onChange(serialize(view.state.doc))
      }
      const onKeyDown = (event: KeyboardEvent) => {
        if (unpublished.has(publish) && isCommandKey(event)) {
          flushMarkdownChanges()
        }
      }
      const onVisibilityChange = () => {
        if (document.visibilityState === 'hidden') publish()
      }
      view.dom.addEventListener('focusout', publish)
      window.addEventListener('mousedown', publish, true)
      window.addEventListener('keydown', onKeyDown, true)
      window.addEventListener('pagehide', publish)
      document.addEventListener('visibilitychange', onVisibilityChange)
      return {
        update(view, previous) {
          if (view.state.doc.eq(previous.doc)) return
          unpublished.add(publish)
          clearTimeout(timer)
          timer = setTimeout(publish, delayMs)
        },
        destroy() {
          view.dom.removeEventListener('focusout', publish)
          window.removeEventListener('mousedown', publish, true)
          window.removeEventListener('keydown', onKeyDown, true)
          window.removeEventListener('pagehide', publish)
          document.removeEventListener('visibilitychange', onVisibilityChange)
          publish()
        },
      }
    },
  })
}
