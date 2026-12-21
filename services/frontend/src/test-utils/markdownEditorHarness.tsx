import { Schema, type Node } from '@milkdown/prose/model'
import { EditorState } from '@milkdown/prose/state'
import { EditorView } from '@milkdown/prose/view'
import { act } from '@testing-library/react'
import { useEffect, useRef } from 'react'

import { markdownChangePlugin } from '@/components/labeling/annotations/markdownChangePlugin'

const schema = new Schema({
  nodes: {
    doc: { content: 'paragraph+' },
    paragraph: { content: 'text*', toDOM: () => ['p', 0] },
    text: {},
  },
})

/**
 * A real ProseMirror view with the editor's change plugin, as MilkdownEditor
 * wires it; the document's text stands in for its Markdown.
 */
export function PlainTextEditor({
  initialText = '',
  onChange,
  onView,
  serialize = (doc) => doc.textContent,
}: {
  initialText?: string
  onChange: (markdown: string) => void
  onView: (view: EditorView) => void
  serialize?: (doc: Node) => string
}) {
  const rootRef = useRef<HTMLDivElement>(null)
  const onChangeRef = useRef(onChange)
  onChangeRef.current = onChange

  useEffect(() => {
    const paragraph = schema.node(
      'paragraph',
      null,
      initialText ? schema.text(initialText) : [],
    )
    const view = new EditorView(rootRef.current!, {
      state: EditorState.create({
        doc: schema.node('doc', null, [paragraph]),
        plugins: [
          markdownChangePlugin(serialize, (markdown) =>
            onChangeRef.current(markdown),
          ),
        ],
      }),
    })
    onView(view)
    return () => view.destroy()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return <div ref={rootRef} />
}

/** Type at the end of the document, as one keystroke transaction. */
export function typeText(view: EditorView, text: string) {
  act(() => {
    view.dispatch(
      view.state.tr.insertText(text, view.state.doc.content.size - 1),
    )
  })
}
