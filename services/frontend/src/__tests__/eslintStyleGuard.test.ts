/**
 * @jest-environment node
 *
 * The style guard (eslint-style-guard.cjs, docs/development/ui-style.md) on
 * examples: what it reports and what it leaves alone.
 */

import { Linter } from 'eslint'

// eslint-disable-next-line @typescript-eslint/no-require-imports
const { styleGuardRule } = require('../../eslint-style-guard.cjs')

const linter = new Linter({ configType: 'flat' })

const messages = (jsx: string): string[] =>
  linter
    .verify(`const C = () => (${jsx})`, [
      {
        languageOptions: {
          parserOptions: { ecmaFeatures: { jsx: true } },
        },
        rules: { 'no-restricted-syntax': styleGuardRule },
      },
    ])
    .map((m) => m.message)

const box = /hand-made box/
const rawField = /raw field/

describe('style guard: hand-made boxes', () => {
  it.each([
    '<div className="rounded-md border border-amber-300 bg-amber-50 p-3" />',
    '<li className="space-y-2 rounded-lg border p-3" />',
    '<button className="rounded-full border px-2 text-xs" />',
    '<div className={`rounded border ${active ? "x" : "y"}`} />',
    '<div className={cn("p-4 rounded-xl border", extra)} />',
  ])('reports %s', (jsx) => {
    expect(messages(jsx)).toEqual([expect.stringMatching(box)])
  })

  it.each([
    // separators and frames that are not boxes
    '<div className="border-b border-zinc-200 pb-2" />',
    '<div className="rounded-lg border-2 border-dashed p-6" />',
    '<div className="rounded-full bg-zinc-100 px-2" />',
    '<div className="border p-2" />',
    // classes split over strings are not seen
    '<div className={cn("rounded-md", on && "border")} />',
  ])('leaves %s alone', (jsx) => {
    expect(messages(jsx)).toEqual([])
  })
})

describe('style guard: raw text fields', () => {
  it('reports a raw input with its own frame', () => {
    expect(
      messages('<input className="rounded-md border px-2" />'),
    ).toContainEqual(expect.stringMatching(rawField))
  })

  it('leaves a checkbox alone', () => {
    expect(
      messages('<input type="checkbox" className="h-4 w-4 rounded" />'),
    ).toEqual([])
  })
})
