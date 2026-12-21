/**
 * @jest-environment node
 */

/**
 * The overlay manifest (../overlays.js) is the one list of extension
 * overlays. next.config.js, tailwind.config.js and ../enabled.ts read it;
 * the import map in ../index.ts needs literal specifiers, so this test runs
 * the loader to check that each overlay name imports its own package.
 */

import { execFileSync } from 'child_process'
import path from 'path'

import { EXTENSION_NAMES } from '../enabled'

// eslint-disable-next-line @typescript-eslint/no-require-imports
const { OVERLAYS } = require('../overlays.js') as {
  OVERLAYS: ReadonlyArray<{ name: string; dir: string; pkg: string }>
}

const FRONTEND = path.resolve(__dirname, '../../../..')
const EXT = 'NEXT_PUBLIC_BENGER_EXTENSIONS'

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

  test.each([...OVERLAYS])(
    'the loader imports $name from its own package when it is enabled',
    async (overlay) => {
      const registered: string[] = []
      jest.resetModules()
      for (const o of OVERLAYS) {
        jest.doMock(
          o.pkg,
          () => ({ registerAll: () => registered.push(o.pkg) }),
          { virtual: true },
        )
      }
      const saved = process.env[EXT]
      process.env[EXT] = overlay.name
      try {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const loader = require('../index') as typeof import('../index')
        await expect(loader.loadExtensions()).resolves.toEqual([overlay.name])
      } finally {
        if (saved === undefined) delete process.env[EXT]
        else process.env[EXT] = saved
      }
      expect(registered).toEqual([overlay.pkg])
    },
  )

  test('git ignores every overlay tree', () => {
    for (const o of OVERLAYS) {
      const file = `${o.dir}/src/index.tsx`
      expect(() =>
        execFileSync('git', ['check-ignore', '-q', file], {
          cwd: FRONTEND,
        }),
      ).not.toThrow()
    }
  })

  test('prettier ignores every overlay tree', () => {
    const prettier = path.join(FRONTEND, 'node_modules/.bin/prettier')
    for (const o of OVERLAYS) {
      const info = JSON.parse(
        execFileSync(
          prettier,
          [
            '--file-info',
            `${o.dir}/src/index.tsx`,
            '--ignore-path',
            '.prettierignore',
          ],
          { cwd: FRONTEND, encoding: 'utf8' },
        ),
      ) as { ignored: boolean }
      expect(info.ignored).toBe(true)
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
