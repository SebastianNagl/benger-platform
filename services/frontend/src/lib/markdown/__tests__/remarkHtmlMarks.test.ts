/**
 * Round-trip tests for remarkHtmlMarks (superscript and coloured highlight
 * written by the rich-text exam sheet), also next to remarkUnderline.
 */

import { strict as assert } from 'node:assert'

import remarkParse from 'remark-parse'
import remarkStringify from 'remark-stringify'
import { unified } from 'unified'
import { visit } from 'unist-util-visit'

import remarkHtmlMarks, {
  isHighlightColor,
} from '@/lib/markdown/remarkHtmlMarks'
import remarkUnderline from '@/lib/markdown/remarkUnderline'

const processor = () =>
  unified()
    .use(remarkParse)
    .use(remarkUnderline)
    .use(remarkHtmlMarks)
    .use(remarkStringify)

function roundTrip(md: string): string {
  return String(processor().processSync(md)).trimEnd()
}

function nodesOf(md: string, type: string) {
  const p = processor()
  const tree = p.runSync(p.parse(md))
  const found: any[] = []
  visit(tree, type, (node) => {
    found.push(node)
  })
  return found
}

describe('remarkHtmlMarks', () => {
  it('round-trips superscript', () => {
    assert.equal(
      roundTrip('§ 823 I<sup>1</sup> BGB'),
      '§ 823 I<sup>1</sup> BGB',
    )
    assert.equal(nodesOf('x<sup>2</sup>', 'superscript').length, 1)
  })

  it('round-trips a coloured highlight and keeps its colour', () => {
    const md = 'Der <mark data-color="green">Anspruch</mark> besteht.'
    assert.equal(roundTrip(md), md)
    const [node] = nodesOf(md, 'highlight')
    assert.equal(node.color, 'green')
  })

  it('reads a bare <mark> as yellow and writes the colour explicitly', () => {
    assert.equal(
      roundTrip('a <mark>b</mark> c'),
      'a <mark data-color="yellow">b</mark> c',
    )
  })

  it('leaves unknown colours and unmatched tags as inline html', () => {
    assert.equal(
      roundTrip('a <mark data-color="red">b</mark> c'),
      'a <mark data-color="red">b</mark> c',
    )
    assert.equal(
      nodesOf('a <mark data-color="red">b</mark>', 'highlight').length,
      0,
    )
    assert.equal(roundTrip('foo <sup> bar'), 'foo <sup> bar')
  })

  it('nests with bold and underline', () => {
    const md = '**<mark data-color="blue"><u>x</u></mark>** y<sup>*2*</sup>'
    assert.equal(roundTrip(md), md)
  })

  it('validates highlight colours', () => {
    assert.equal(isHighlightColor('pink'), true)
    assert.equal(isHighlightColor('red'), false)
    assert.equal(isHighlightColor(undefined), false)
  })
})
