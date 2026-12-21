import type { Root } from 'mdast'
import { strict as assert } from 'node:assert'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ReactMarkdown from 'react-markdown'
import remarkParse from 'remark-parse'
import remarkStringify from 'remark-stringify'
import { unified } from 'unified'

import {
  markdownRehypePlugins,
  markdownRemarkPlugins,
} from '@/lib/markdown/reactMarkdownPlugins'
import remarkDoubleAngles from '@/lib/markdown/remarkDoubleAngles'

function render(markdown: string): string {
  return renderToStaticMarkup(
    React.createElement(
      ReactMarkdown,
      {
        remarkPlugins: markdownRemarkPlugins,
        rehypePlugins: markdownRehypePlugins,
      },
      markdown,
    ),
  )
}

function roundTrip(markdown: string): string {
  return String(
    unified()
      .use(remarkParse)
      .use(remarkDoubleAngles)
      .use(remarkStringify)
      .processSync(markdown),
  ).trimEnd()
}

// Oracle: literal French quotations from the reported input must appear
// intact, including their words. The previous HTML parse rendered <>.
describe('French quotation character fidelity', () => {
  it.each([
    ['<<bonjour>>', '&lt;&lt;bonjour&gt;&gt;'],
    ['<<bonjour le monde>>', '&lt;&lt;bonjour le monde&gt;&gt;'],
    ['<< bonjour >>', '&lt;&lt; bonjour &gt;&gt;'],
    ['« bonjour »', '« bonjour »'],
    ['<<bonjour>> et « salut »', '&lt;&lt;bonjour&gt;&gt; et « salut »'],
    ['<<bonjour\nle monde>>', '&lt;&lt;bonjour\nle monde&gt;&gt;'],
  ])('renders and saves %s without losing characters', (source, html) => {
    assert.equal(render(source), `<p>${html}</p>`)
    assert.equal(roundTrip(source), source)
    assert.equal(render(roundTrip(source)), `<p>${html}</p>`)
  })

  it('keeps emphasis, underline and HTML sanitization', () => {
    assert.equal(
      render('**<<bonjour>>** <u>« salut »</u>'),
      '<p><strong>&lt;&lt;bonjour&gt;&gt;</strong> <u>« salut »</u></p>',
    )
    assert.equal(
      render('safe <script>alert(1)</script> tail'),
      '<p>safe  tail</p>',
    )
    const image = render('<<bonjour>> <img src="x" onerror="alert(1)">')
    assert.ok(image.endsWith('<p>&lt;&lt;bonjour&gt;&gt; <img src="x"/></p>'))
    assert.ok(!image.includes('onerror'))
  })

  it('leaves code, links, comparisons and literal backslashes intact', () => {
    for (const source of [
      '`<<bonjour>>`',
      '[bonjour](https://example.com)',
      '2 < 3',
      String.raw`<\\\<bonjour>>`,
    ]) {
      assert.equal(render(roundTrip(source)), render(source))
    }
  })

  // Oracle: the typed text itself, HTML-escaped. A third angle bracket
  // before a letter opens an HTML tag, so saving must keep it escaped or
  // reloading turns part of the text into markup.
  it.each(['<<<b>', '<<<bonjour>>>', '<<<<b>', 'a<<b'])(
    'keeps typed %s as text after save and reload',
    (text) => {
      const typed: Root = {
        type: 'root',
        children: [
          { type: 'paragraph', children: [{ type: 'text', value: text }] },
        ],
      }
      const saved = unified()
        .use(remarkDoubleAngles)
        .use(remarkStringify)
        .stringify(typed)
      const escaped = text.replace(/</g, '&lt;').replace(/>/g, '&gt;')
      assert.equal(render(saved), `<p>${escaped}</p>`)
    },
  )
})
