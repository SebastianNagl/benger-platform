/**
 * @jest-environment node
 */

/**
 * The overlay manifest (../overlays.js) is the one list of extension
 * overlays. next.config.js, tailwind.config.js and ../enabled.ts read it;
 * the import map in ../index.ts and the module declarations in
 * ../extended.d.ts need literal specifiers, so this test keeps them equal
 * to the manifest.
 */

import fs from 'fs'
import path from 'path'

import { EXTENSION_NAMES } from '../enabled'

// eslint-disable-next-line @typescript-eslint/no-require-imports
const { OVERLAYS } = require('../overlays.js') as {
  OVERLAYS: ReadonlyArray<{ name: string; dir: string; pkg: string }>
}

const DIR = path.resolve(__dirname, '..')
const FRONTEND = path.resolve(DIR, '../../..')

function read(file: string): string {
  return fs.readFileSync(path.join(DIR, file), 'utf8')
}

describe('overlay manifest', () => {
  test('names the rubric, extended and compliance overlays, rubric first', () => {
    expect(OVERLAYS.map((o) => o.name)).toEqual([
      'rubric',
      'extended',
      'compliance',
    ])
  })

  test('each entry follows the naming rule the build relies on', () => {
    for (const o of OVERLAYS) {
      expect(o.pkg).toBe(`@benger/${o.name}`)
      expect(o.dir).toBe(`benger-${o.name}-frontend`)
    }
  })

  test('enabled.ts knows exactly the manifest names', () => {
    expect([...EXTENSION_NAMES]).toEqual(OVERLAYS.map((o) => o.name))
  })

  test('the import map in index.ts has one static import per overlay', () => {
    const source = read('index.ts')
    const block = source.match(
      /const OVERLAYS: Record<ExtensionName,.*\{\n([\s\S]*?)\n\}/,
    )
    expect(block).not.toBeNull()
    const entries = [
      ...block![1].matchAll(/(\w+): \(\) => import\('([^']+)'\)/g),
    ].map((m) => [m[1], m[2]])
    expect(entries).toEqual(OVERLAYS.map((o) => [o.name, o.pkg]))
  })

  test('extended.d.ts declares every overlay module and nothing else', () => {
    const declared = [
      ...read('extended.d.ts').matchAll(/declare module '([^']+)'/g),
    ].map((m) => m[1])
    expect(declared).toEqual(OVERLAYS.map((o) => o.pkg))
  })

  test('the overlay trees are ignored by git and prettier', () => {
    const gitignore = fs.readFileSync(
      path.resolve(FRONTEND, '../../.gitignore'),
      'utf8',
    )
    const prettierignore = fs.readFileSync(
      path.join(FRONTEND, '.prettierignore'),
      'utf8',
    )
    for (const o of OVERLAYS) {
      expect(gitignore).toContain(`services/frontend/${o.dir}/`)
      expect(prettierignore).toContain(`${o.dir}/`)
    }
  })

  test('tailwind scans every overlay tree', () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const config = require('../../../../tailwind.config.js') as {
      content: string[]
    }
    for (const o of OVERLAYS) {
      expect(config.content).toContain(`./${o.dir}/**/*.{js,ts,jsx,tsx,mdx}`)
    }
  })
})
