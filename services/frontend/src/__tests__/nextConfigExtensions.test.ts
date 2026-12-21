/**
 * @jest-environment node
 */

/**
 * next.config.js overlay resolution.
 *
 * NEXT_PUBLIC_BENGER_EXTENSIONS (with the legacy NEXT_PUBLIC_BENGER_EDITION
 * fallback) decides which `@benger/<name>` packages are transpiled and where
 * each alias points: the overlay tree when present, node_modules when the
 * overlay is enabled but not copied in, and the community stub when it is
 * disabled. The same rule lives in src/lib/extensions/enabled.ts for the
 * runtime; src/lib/extensions/__tests__/index.test.ts covers that side.
 */

import fs from 'fs'

type Config = {
  transpilePackages: string[]
  turbopack: { resolveAlias: Record<string, string> }
}

const STUB = './src/lib/extensions/community-stub.ts'
const KEYS = ['NEXT_PUBLIC_BENGER_EXTENSIONS', 'NEXT_PUBLIC_BENGER_EDITION']

function loadConfig(
  env: Record<string, string | undefined>,
  treesPresent: string[] = [],
): Config {
  const previous = KEYS.map((key) => process.env[key])
  for (const key of KEYS) {
    if (env[key] === undefined) delete process.env[key]
    else process.env[key] = env[key]
  }
  const log = jest.spyOn(console, 'log').mockImplementation(() => undefined)
  const exists = jest
    .spyOn(fs, 'existsSync')
    .mockImplementation((p) =>
      treesPresent.some((dir) => String(p) === `./${dir}/index.ts`),
    )
  try {
    let config: Config | undefined
    jest.isolateModules(() => {
      config = require('../../next.config.js')
    })
    return config as Config
  } finally {
    KEYS.forEach((key, i) => {
      if (previous[i] === undefined) delete process.env[key]
      else process.env[key] = previous[i]
    })
    log.mockRestore()
    exists.mockRestore()
  }
}

describe('next.config.js extension overlays', () => {
  test('community build: nothing transpiled, every overlay is the stub', () => {
    const config = loadConfig({})
    expect(config.transpilePackages).toEqual([])
    expect(config.turbopack.resolveAlias).toEqual({
      '@benger/rubric': STUB,
      '@benger/extended': STUB,
      '@benger/compliance': STUB,
    })
  })

  test('legacy edition flag enables the extended overlay from node_modules', () => {
    const config = loadConfig({ NEXT_PUBLIC_BENGER_EDITION: 'extended' })
    expect(config.transpilePackages).toEqual(['@benger/extended'])
    expect(config.turbopack.resolveAlias).toEqual({
      '@benger/rubric': STUB,
      '@benger/extended': './node_modules/@benger/extended',
      '@benger/compliance': STUB,
    })
  })

  test('an enabled overlay whose tree was copied in resolves to that tree', () => {
    const config = loadConfig({ NEXT_PUBLIC_BENGER_EDITION: 'extended' }, [
      'benger-extended-frontend',
    ])
    expect(config.turbopack.resolveAlias['@benger/extended']).toBe(
      './benger-extended-frontend',
    )
  })

  test('the overlay list enables several overlays in order', () => {
    const config = loadConfig(
      { NEXT_PUBLIC_BENGER_EXTENSIONS: ' extended , compliance ' },
      ['benger-extended-frontend', 'benger-compliance-frontend'],
    )
    expect(config.transpilePackages).toEqual([
      '@benger/extended',
      '@benger/compliance',
    ])
    expect(config.turbopack.resolveAlias).toEqual({
      '@benger/rubric': STUB,
      '@benger/extended': './benger-extended-frontend',
      '@benger/compliance': './benger-compliance-frontend',
    })
  })

  test('the rubric overlay loads first next to the other two', () => {
    const config = loadConfig(
      { NEXT_PUBLIC_BENGER_EXTENSIONS: 'rubric,extended,compliance' },
      [
        'benger-rubric-frontend',
        'benger-extended-frontend',
        'benger-compliance-frontend',
      ],
    )
    expect(config.transpilePackages).toEqual([
      '@benger/rubric',
      '@benger/extended',
      '@benger/compliance',
    ])
    expect(config.turbopack.resolveAlias).toEqual({
      '@benger/rubric': './benger-rubric-frontend',
      '@benger/extended': './benger-extended-frontend',
      '@benger/compliance': './benger-compliance-frontend',
    })
  })

  test('an explicit list wins over the legacy flag', () => {
    const config = loadConfig({
      NEXT_PUBLIC_BENGER_EDITION: 'extended',
      NEXT_PUBLIC_BENGER_EXTENSIONS: 'compliance',
    })
    expect(config.transpilePackages).toEqual(['@benger/compliance'])
    expect(config.turbopack.resolveAlias).toEqual({
      '@benger/rubric': STUB,
      '@benger/extended': STUB,
      '@benger/compliance': './node_modules/@benger/compliance',
    })
  })

  test('a blank list falls back to the legacy flag (unset Docker build arg)', () => {
    const config = loadConfig({
      NEXT_PUBLIC_BENGER_EDITION: 'extended',
      NEXT_PUBLIC_BENGER_EXTENSIONS: '',
    })
    expect(config.transpilePackages).toEqual(['@benger/extended'])
  })

  test('unknown names are ignored with a warning, repeats collapse', () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined)
    try {
      const config = loadConfig({
        NEXT_PUBLIC_BENGER_EXTENSIONS: 'bogus,compliance,,compliance',
      })
      expect(config.transpilePackages).toEqual(['@benger/compliance'])
      expect(Object.keys(config.turbopack.resolveAlias).sort()).toEqual([
        '@benger/compliance',
        '@benger/extended',
        '@benger/rubric',
      ])
      expect(warn).toHaveBeenCalledTimes(1)
      expect(warn).toHaveBeenCalledWith(
        '[extensions] unknown extension "bogus" in NEXT_PUBLIC_BENGER_EXTENSIONS ignored',
      )
    } finally {
      warn.mockRestore()
    }
  })
})

describe('next.config.js allowedDevOrigins', () => {
  function load(env: Record<string, string | undefined>) {
    const keys = ['NODE_ENV', 'NEXT_ALLOWED_DEV_ORIGINS']
    const previous = keys.map((key) => process.env[key])
    keys.forEach((key) => {
      if (env[key] === undefined) delete process.env[key]
      else (process.env as Record<string, string>)[key] = env[key] as string
    })
    const log = jest.spyOn(console, 'log').mockImplementation(() => undefined)
    try {
      let config: { allowedDevOrigins?: string[] } | undefined
      jest.isolateModules(() => {
        config = require('../../next.config.js')
      })
      return config as { allowedDevOrigins?: string[] }
    } finally {
      keys.forEach((key, i) => {
        if (previous[i] === undefined) delete process.env[key]
        else
          (process.env as Record<string, string>)[key] = previous[i] as string
      })
      log.mockRestore()
    }
  }

  it('parses a comma-separated list in development', () => {
    expect(
      load({
        NODE_ENV: 'development',
        NEXT_ALLOWED_DEV_ORIGINS: ' a.test, 192.0.2.10 ,,',
      }).allowedDevOrigins,
    ).toEqual(['a.test', '192.0.2.10'])
  })

  it('is unset when the variable is unset or blank', () => {
    expect(load({ NODE_ENV: 'development' }).allowedDevOrigins).toBeUndefined()
    expect(
      load({ NODE_ENV: 'development', NEXT_ALLOWED_DEV_ORIGINS: ' ' })
        .allowedDevOrigins,
    ).toBeUndefined()
  })

  it('never applies outside development', () => {
    expect(
      load({ NODE_ENV: 'production', NEXT_ALLOWED_DEV_ORIGINS: 'a.test' })
        .allowedDevOrigins,
    ).toBeUndefined()
  })
})
