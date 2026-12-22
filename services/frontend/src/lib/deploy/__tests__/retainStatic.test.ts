/**
 * @jest-environment node
 *
 * scripts/retain-static.js, the frontend pods' init step that keeps the
 * /_next/static files of recent builds in their shared volume, so a tab
 * still on the previous build loads its chunks after a deploy.
 */
import {
  mkdir,
  mkdtemp,
  readdir,
  readFile,
  rm,
  stat,
  utimes,
  writeFile,
} from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'

const {
  retainStatic,
  MANIFEST_DIR,
} = require('../../../../scripts/retain-static.js')

let root: string

beforeEach(async () => {
  root = await mkdtemp(path.join(tmpdir(), 'retain-static-'))
})

afterEach(async () => {
  await rm(root, { recursive: true, force: true })
})

/** A build's .next/static with `files` (relative path -> content). */
async function build(name: string, files: Record<string, string>) {
  const dir = path.join(root, 'builds', name)
  for (const [rel, content] of Object.entries(files)) {
    await mkdir(path.dirname(path.join(dir, rel)), { recursive: true })
    await writeFile(path.join(dir, rel), content)
  }
  return dir
}

const shared = () => path.join(root, 'shared')
const served = async (rel: string) =>
  readFile(path.join(shared(), rel), 'utf8').catch(() => null)

async function listShared(dir = shared(), prefix = ''): Promise<string[]> {
  const out: string[] = []
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name
    if (entry.isDirectory())
      out.push(...(await listShared(path.join(dir, entry.name), rel)))
    else out.push(rel)
  }
  return out.sort()
}

const T0 = Date.parse('2026-12-22T10:00:00Z')

describe('retain-static', () => {
  it('keeps the previous build next to the new one', async () => {
    const old = await build('old', {
      'chunks/app-aaa.js': 'old app',
      'chunks/shared-sss.js': 'shared',
      'oldBuild/_buildManifest.js': 'old manifest',
    })
    const fresh = await build('new', {
      'chunks/app-bbb.js': 'new app',
      'chunks/shared-sss.js': 'shared',
      'newBuild/_buildManifest.js': 'new manifest',
    })

    await retainStatic({
      source: old,
      target: shared(),
      buildId: 'oldBuild',
      now: T0,
    })
    const result = await retainStatic({
      source: fresh,
      target: shared(),
      buildId: 'newBuild',
      now: T0 + 60_000,
    })

    // A tab on the old build still gets its chunk after the deploy.
    expect(await served('chunks/app-aaa.js')).toBe('old app')
    expect(await served('oldBuild/_buildManifest.js')).toBe('old manifest')
    expect(await served('chunks/app-bbb.js')).toBe('new app')
    // An unchanged chunk is not copied again.
    expect(result).toEqual({
      files: 3,
      copied: 2,
      removed: 0,
      builds: ['newBuild', 'oldBuild'],
    })
  })

  it('drops the files only builds beyond the newest `keep` need', async () => {
    const builds = ['b1', 'b2', 'b3']
    for (const [i, id] of builds.entries()) {
      const dir = await build(id, {
        [`chunks/${id}.js`]: id,
        'chunks/shared.js': 'shared',
      })
      await retainStatic({
        source: dir,
        target: shared(),
        buildId: id,
        keep: 2,
        now: T0 + i * 1000,
      })
    }

    expect(await listShared()).toEqual([
      `${MANIFEST_DIR}/b2.json`,
      `${MANIFEST_DIR}/b3.json`,
      'chunks/b2.js',
      'chunks/b3.js',
      'chunks/shared.js',
    ])
  })

  it('ranks builds by their latest start: a rollback keeps the newer build', async () => {
    const one = await build('b1', { 'chunks/b1.js': 'b1' })
    const two = await build('b2', { 'chunks/b2.js': 'b2' })
    const three = await build('b3', { 'chunks/b3.js': 'b3' })
    await retainStatic({
      source: one,
      target: shared(),
      buildId: 'b1',
      keep: 2,
      now: T0,
    })
    await retainStatic({
      source: two,
      target: shared(),
      buildId: 'b2',
      keep: 2,
      now: T0 + 1000,
    })
    // Rolled back to b1, then forward to b3: b1 started last before b3.
    await retainStatic({
      source: one,
      target: shared(),
      buildId: 'b1',
      keep: 2,
      now: T0 + 2000,
    })
    const result = await retainStatic({
      source: three,
      target: shared(),
      buildId: 'b3',
      keep: 2,
      now: T0 + 3000,
    })

    expect(result.builds).toEqual(['b3', 'b1'])
    expect(await served('chunks/b1.js')).toBe('b1')
    expect(await served('chunks/b2.js')).toBeNull()
  })

  it('replaces a changed file atomically and clears stale temporary files', async () => {
    const first = await build('first', { 'chunks/x.js': 'one' })
    await retainStatic({
      source: first,
      target: shared(),
      buildId: 'b1',
      now: T0,
    })
    const stale = path.join(shared(), 'chunks', 'y.js.retain-tmp-1-dead')
    const fresh = path.join(shared(), 'chunks', 'z.js.retain-tmp-2-beef')
    await writeFile(stale, 'partial')
    await writeFile(fresh, 'in progress')
    const hourAgo = new Date(T0 - 2 * 60 * 60 * 1000)
    await utimes(stale, hourAgo, hourAgo)
    const fiveSecondsAgo = new Date(T0 + 55_000)
    await utimes(fresh, fiveSecondsAgo, fiveSecondsAgo)

    const second = await build('second', { 'chunks/x.js': 'two' })
    await retainStatic({
      source: second,
      target: shared(),
      buildId: 'b2',
      now: T0 + 60_000,
    })

    expect(await served('chunks/x.js')).toBe('two')
    await expect(stat(stale)).rejects.toMatchObject({ code: 'ENOENT' })
    // Another pod's copy in progress is left alone.
    expect(await readFile(fresh, 'utf8')).toBe('in progress')
  })

  it('refuses an empty build and an unexpected build id', async () => {
    const empty = await build('empty', {})
    await mkdir(empty, { recursive: true })
    await expect(
      retainStatic({ source: empty, target: shared(), buildId: 'b1' }),
    ).rejects.toThrow('no static files')

    const dir = await build('ok', { 'chunks/a.js': 'a' })
    await expect(
      retainStatic({ source: dir, target: shared(), buildId: '../escape' }),
    ).rejects.toThrow('unexpected build id')
    await expect(
      retainStatic({ source: dir, target: shared(), buildId: 'b1', keep: 0 }),
    ).rejects.toThrow('keep must be')
  })
})
