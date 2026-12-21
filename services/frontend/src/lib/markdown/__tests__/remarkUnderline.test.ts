/**
 * Pure-logic round-trip tests for the remarkUnderline plugin.
 *
 * Runs under the extended Jest suite (frontend/jest.config.js).
 */

import { strict as assert } from 'node:assert'

import remarkParse from 'remark-parse'
import remarkStringify from 'remark-stringify'
import { unified } from 'unified'

import remarkUnderline from '@/lib/markdown/remarkUnderline'

function roundTrip(md: string): string {
  return String(
    unified()
      .use(remarkParse)
      .use(remarkUnderline)
      .use(remarkStringify)
      .processSync(md),
  ).trimEnd()
}

describe('remarkUnderline', () => {
  it('round-trips a simple underlined word', () => {
    assert.equal(roundTrip('Hello <u>world</u> foo'), 'Hello <u>world</u> foo')
  })

  it('round-trips underline at the start of a paragraph', () => {
    assert.equal(
      roundTrip('<u>Definition:</u> ein Schuldverhältnis'),
      '<u>Definition:</u> ein Schuldverhältnis',
    )
  })

  it('round-trips underline combined with bold (bold outside underline)', () => {
    assert.equal(roundTrip('**<u>x</u>**'), '**<u>x</u>**')
  })

  it('round-trips underline combined with bold (underline outside bold)', () => {
    assert.equal(roundTrip('<u>**x**</u>'), '<u>**x**</u>')
  })

  it('leaves an unmatched opening tag as inline html', () => {
    assert.equal(roundTrip('foo <u> bar'), 'foo <u> bar')
  })

  it('leaves an unmatched closing tag as inline html', () => {
    assert.equal(roundTrip('foo </u> bar'), 'foo </u> bar')
  })

  it('survives content with no underline at all', () => {
    assert.equal(
      roundTrip('plain **bold** and *italic*'),
      'plain **bold** and *italic*',
    )
  })

  it('handles two underlined spans in the same paragraph', () => {
    assert.equal(roundTrip('<u>a</u> and <u>b</u>'), '<u>a</u> and <u>b</u>')
  })
})
