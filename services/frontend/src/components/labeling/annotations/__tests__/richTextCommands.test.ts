/**
 * Rich-text Lösung commands (highlight, page break, table) on a test
 * schema with the node and mark names MilkdownEditor's commonmark + gfm
 * presets use. Runs the real ProseMirror transforms headless.
 */

import { Schema, type Node as ProseNode } from '@milkdown/prose/model'
import {
  EditorState,
  TextSelection,
  type Command,
} from '@milkdown/prose/state'

import {
  applyHighlight,
  insertPageBreak,
  insertTable,
} from '@/components/labeling/annotations/richTextCommands'

const schema = new Schema({
  nodes: {
    doc: { content: 'block+' },
    paragraph: { content: 'inline*', group: 'block' },
    hr: { group: 'block' },
    table: { content: 'table_header_row table_row*', group: 'block' },
    table_header_row: { content: 'table_header+' },
    table_row: { content: 'table_cell+' },
    table_header: { content: 'paragraph+' },
    table_cell: { content: 'paragraph+' },
    text: { group: 'inline' },
  },
  marks: {
    highlight: { attrs: { color: { default: 'yellow' } } },
  },
})

const p = (text = '') =>
  schema.nodes.paragraph.create(null, text ? schema.text(text) : null)
const doc = (...blocks: ProseNode[]) => schema.nodes.doc.create(null, blocks)

function stateAt(d: ProseNode, from: number, to = from) {
  return EditorState.create({
    doc: d,
    selection: TextSelection.create(d, from, to),
  })
}

function run(state: EditorState, command: Command): EditorState {
  let next = state
  const ok = command(state, (tr) => {
    next = state.apply(tr)
  })
  expect(ok).toBe(true)
  return next
}

/** Top-level block types with their text, e.g. ["paragraph:Ab", "hr"]. */
const outline = (d: ProseNode) => {
  const out: string[] = []
  d.forEach((n) =>
    out.push(n.textContent ? `${n.type.name}:${n.textContent}` : n.type.name),
  )
  return out
}

/** Text of the block the cursor is in, and the cursor's offset in it. */
const cursor = (s: EditorState) => ({
  block: s.selection.$from.parent.type.name,
  text: s.selection.$from.parent.textContent,
  offset: s.selection.$from.parentOffset,
})

describe('insertPageBreak', () => {
  it('at the end of the last paragraph adds a rule and a paragraph to write in', () => {
    // "Ende" spans 1..5; cursor at its end.
    const s = run(stateAt(doc(p('Ende')), 5), insertPageBreak)
    expect(outline(s.doc)).toEqual(['paragraph:Ende', 'hr', 'paragraph'])
    expect(cursor(s)).toEqual({ block: 'paragraph', text: '', offset: 0 })
  })

  it('splits a paragraph around the rule mid-text', () => {
    // "AbCd": cursor between "Ab" and "Cd".
    const s = run(stateAt(doc(p('AbCd')), 3), insertPageBreak)
    expect(outline(s.doc)).toEqual(['paragraph:Ab', 'hr', 'paragraph:Cd'])
    expect(cursor(s)).toEqual({ block: 'paragraph', text: 'Cd', offset: 0 })
  })

  it('puts the rule in front of a paragraph when the cursor is at its start', () => {
    const s = run(stateAt(doc(p('Ab')), 1), insertPageBreak)
    expect(outline(s.doc)).toEqual(['hr', 'paragraph:Ab'])
    expect(cursor(s)).toEqual({ block: 'paragraph', text: 'Ab', offset: 0 })
  })

  it('adds no empty paragraph when a paragraph follows anyway', () => {
    // Cursor at the end of the first of two paragraphs.
    const s = run(stateAt(doc(p('Eins'), p('Zwei')), 5), insertPageBreak)
    expect(outline(s.doc)).toEqual(['paragraph:Eins', 'hr', 'paragraph:Zwei'])
    expect(cursor(s).text).toBe('Zwei')
  })

  it('replaces a selection', () => {
    const s = run(stateAt(doc(p('AbXYCd')), 3, 5), insertPageBreak)
    expect(outline(s.doc)).toEqual(['paragraph:Ab', 'hr', 'paragraph:Cd'])
  })

  it('reports applicability without dispatching', () => {
    const state = stateAt(doc(p('x')), 1)
    expect(insertPageBreak(state)).toBe(true)
    const noHr = new Schema({
      nodes: {
        doc: { content: 'paragraph+' },
        paragraph: { content: 'text*' },
        text: {},
      },
    })
    const plain = EditorState.create({
      doc: noHr.nodes.doc.create(null, noHr.nodes.paragraph.create()),
    })
    expect(insertPageBreak(plain)).toBe(false)
  })
})

describe('insertTable', () => {
  it('inserts a header row plus body rows and moves into the first cell', () => {
    const s = run(stateAt(doc(p('Text')), 5), insertTable({ row: 3, col: 2 }))
    expect(outline(s.doc)).toEqual(['paragraph:Text', 'table', 'paragraph'])
    const table = s.doc.child(1)
    expect(table.childCount).toBe(3)
    expect(table.child(0).type.name).toBe('table_header_row')
    expect(table.child(1).type.name).toBe('table_row')
    expect(table.child(0).childCount).toBe(2)
    expect(s.selection.$from.node(-1).type.name).toBe('table_header')
  })

  it('defaults to 3 x 3 and never builds an empty table', () => {
    let s = run(stateAt(doc(p('x')), 2), insertTable())
    expect(s.doc.child(1).childCount).toBe(3)
    expect(s.doc.child(1).child(0).childCount).toBe(3)
    s = run(stateAt(doc(p('x')), 2), insertTable({ row: 0, col: 0 }))
    expect(s.doc.child(1).childCount).toBe(1)
    expect(s.doc.child(1).child(0).childCount).toBe(1)
  })

  it('needs the table nodes (gfm) in the schema', () => {
    const noTables = new Schema({
      nodes: {
        doc: { content: 'paragraph+' },
        paragraph: { content: 'text*' },
        text: {},
      },
    })
    const state = EditorState.create({
      doc: noTables.nodes.doc.create(null, noTables.nodes.paragraph.create()),
    })
    expect(insertTable()(state)).toBe(false)
    expect(insertTable()(stateAt(doc(p('x')), 1))).toBe(true)
  })
})

describe('applyHighlight', () => {
  const type = schema.marks.highlight
  const colorsOf = (s: EditorState) => {
    const out: Array<[string, string | null]> = []
    s.doc.descendants((n) => {
      if (n.isText) {
        const mark = type.isInSet(n.marks)
        out.push([n.text!, mark ? mark.attrs.color : null])
      }
    })
    return out
  }

  it('highlights the selection in the chosen colour', () => {
    // "Der Anspruch": select "Anspruch" (5..13).
    const s = run(
      stateAt(doc(p('Der Anspruch')), 5, 13),
      applyHighlight(type, 'green'),
    )
    expect(colorsOf(s)).toEqual([
      ['Der ', null],
      ['Anspruch', 'green'],
    ])
  })

  it('toggles off when the selection already has that colour, recolours otherwise', () => {
    let s = run(stateAt(doc(p('Wort')), 1, 5), applyHighlight(type, 'blue'))
    s = run(
      s.apply(s.tr.setSelection(TextSelection.create(s.doc, 1, 5))),
      applyHighlight(type, 'pink'),
    )
    expect(colorsOf(s)).toEqual([['Wort', 'pink']])
    s = run(
      s.apply(s.tr.setSelection(TextSelection.create(s.doc, 1, 5))),
      applyHighlight(type, 'pink'),
    )
    expect(colorsOf(s)).toEqual([['Wort', null]])
  })

  it('removes the highlight with no colour and ignores unknown colours', () => {
    let s = run(stateAt(doc(p('Wort')), 1, 5), applyHighlight(type, 'yellow'))
    s = run(
      s.apply(s.tr.setSelection(TextSelection.create(s.doc, 1, 5))),
      applyHighlight(type, null),
    )
    expect(colorsOf(s)).toEqual([['Wort', null]])
    s = run(stateAt(doc(p('Wort')), 1, 5), applyHighlight(type, 'red' as never))
    expect(colorsOf(s)).toEqual([['Wort', null]])
  })

  it('does nothing without a selection', () => {
    expect(applyHighlight(type, 'green')(stateAt(doc(p('x')), 1))).toBe(false)
  })
})
