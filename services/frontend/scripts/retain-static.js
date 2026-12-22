#!/usr/bin/env node
/**
 * Keep the static files of recent builds next to the current one.
 *
 * Usage: node retain-static.js <build static dir> <shared dir> <build id file> [keep]
 *
 * A browser tab keeps the build it was loaded with and asks for that build's
 * content-hashed /_next/static files long after a deploy replaced the pods
 * that had them. Before, every one of those requests was a 404 and the tab
 * crashed with a ChunkLoadError. The frontend pods therefore serve
 * /_next/static from one volume they share (the Helm chart's
 * frontend.staticRetention): before the server starts, this script copies the
 * pod's own build into it and drops the builds beyond the newest `keep`
 * (default 3), so the current build, the one before it (still open in many
 * tabs during and after a deploy) and one more are always there.
 *
 * Each build records its file list in <shared dir>/.builds/<build id>.json
 * before its files are copied, and builds are ranked by when a pod of theirs
 * last started (the list's mtime). A file is deleted only when no kept build
 * lists it. Files are written to a temporary name and renamed, so a pod
 * serving the volume never sends a half-written file.
 */

'use strict'

const crypto = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')

const MANIFEST_DIR = '.builds'
const DEFAULT_KEEP = 3
/** A temporary file older than this was left by an interrupted copy. */
const STALE_TEMP_MS = 60 * 60 * 1000
const TEMP_MARKER = '.retain-tmp-'

/** Every file below `root`, as relative POSIX paths (sorted). */
async function listFiles(root, skipTopLevel = new Set()) {
  const files = []
  async function walk(dir, prefix) {
    let entries
    try {
      entries = await fs.readdir(dir, { withFileTypes: true })
    } catch (error) {
      if (error.code === 'ENOENT') return
      throw error
    }
    for (const entry of entries) {
      if (!prefix && skipTopLevel.has(entry.name)) continue
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) await walk(full, rel)
      else if (entry.isFile()) files.push(rel)
    }
  }
  await walk(root, '')
  return files.sort()
}

/** Write `data` to `dest` through a temporary file and an atomic rename. */
async function writeAtomic(dest, data) {
  await fs.mkdir(path.dirname(dest), { recursive: true })
  const temp = `${dest}${TEMP_MARKER}${process.pid}-${crypto.randomBytes(4).toString('hex')}`
  await fs.writeFile(temp, data)
  await fs.rename(temp, dest)
}

async function sameContent(dest, data) {
  try {
    const stat = await fs.stat(dest)
    if (stat.size !== data.length) return false
    return (await fs.readFile(dest)).equals(data)
  } catch (error) {
    if (error.code === 'ENOENT') return false
    throw error
  }
}

/** The builds' manifests in `target`, newest first. */
async function listManifests(target) {
  const dir = path.join(target, MANIFEST_DIR)
  const names = (await fs.readdir(dir)).filter((name) => name.endsWith('.json'))
  const manifests = await Promise.all(
    names.map(async (name) => {
      const file = path.join(dir, name)
      const stat = await fs.stat(file)
      return { name, file, mtimeMs: stat.mtimeMs }
    }),
  )
  return manifests.sort(
    (a, b) => b.mtimeMs - a.mtimeMs || a.name.localeCompare(b.name),
  )
}

async function removeEmptyDirs(dir, isRoot = true) {
  const entries = await fs.readdir(dir, { withFileTypes: true })
  for (const entry of entries) {
    if (entry.isDirectory() && !(isRoot && entry.name === MANIFEST_DIR)) {
      await removeEmptyDirs(path.join(dir, entry.name), false)
    }
  }
  if (!isRoot && (await fs.readdir(dir)).length === 0) await fs.rmdir(dir)
}

/**
 * Copy the build in `source` (its id `buildId`) into `target` and remove
 * what only builds older than the newest `keep` need. Returns counts.
 */
async function retainStatic({
  source,
  target,
  buildId,
  keep = DEFAULT_KEEP,
  now = Date.now(),
}) {
  if (!/^[A-Za-z0-9_-]+$/.test(buildId)) {
    throw new Error(`unexpected build id ${JSON.stringify(buildId)}`)
  }
  if (!Number.isInteger(keep) || keep < 1) {
    throw new Error(`keep must be a whole number of at least 1, got ${keep}`)
  }
  const files = await listFiles(source)
  if (files.length === 0) throw new Error(`no static files in ${source}`)

  // The manifest first: a pod pruning at the same moment keeps these files.
  const manifest = path.join(target, MANIFEST_DIR, `${buildId}.json`)
  await writeAtomic(manifest, JSON.stringify(files))
  const stamp = new Date(now)
  await fs.utimes(manifest, stamp, stamp)

  let copied = 0
  for (const rel of files) {
    const data = await fs.readFile(path.join(source, rel))
    const dest = path.join(target, rel)
    if (await sameContent(dest, data)) continue
    await writeAtomic(dest, data)
    copied += 1
  }

  const manifests = await listManifests(target)
  const kept = manifests.slice(0, keep)
  const keepFiles = new Set()
  for (const { file } of kept) {
    for (const rel of JSON.parse(await fs.readFile(file, 'utf8')))
      keepFiles.add(rel)
  }
  let removed = 0
  for (const rel of await listFiles(target, new Set([MANIFEST_DIR]))) {
    const full = path.join(target, rel)
    if (rel.includes(TEMP_MARKER)) {
      const stat = await fs.stat(full)
      if (now - stat.mtimeMs < STALE_TEMP_MS) continue
    } else if (keepFiles.has(rel)) {
      continue
    }
    await fs.rm(full, { force: true })
    removed += 1
  }
  for (const { file } of manifests.slice(keep))
    await fs.rm(file, { force: true })
  await removeEmptyDirs(target)

  return {
    files: files.length,
    copied,
    removed,
    builds: kept.map(({ name }) => name.replace(/\.json$/, '')),
  }
}

async function main(argv) {
  const [source, target, buildIdFile, keepArg] = argv
  if (!source || !target || !buildIdFile) {
    console.error(
      'usage: retain-static.js <build static dir> <shared dir> <build id file> [keep]',
    )
    return 2
  }
  const buildId = (await fs.readFile(buildIdFile, 'utf8')).trim()
  const keep = keepArg === undefined ? DEFAULT_KEEP : Number(keepArg)
  const result = await retainStatic({ source, target, buildId, keep })
  console.log(
    `retain-static: build ${buildId}: ${result.files} files, ${result.copied} copied, ` +
      `${result.removed} removed; kept builds ${result.builds.join(', ')}`,
  )
  return 0
}

if (require.main === module) {
  main(process.argv.slice(2)).then(
    (code) => process.exit(code),
    (error) => {
      console.error(`retain-static: ${error.stack || error}`)
      process.exit(1)
    },
  )
}

module.exports = { retainStatic, MANIFEST_DIR, DEFAULT_KEEP }
